"""osk.update_health — 갱신 앞뒤의 vault 점검을 견준다.

구현 근거: Mechanism §1-2(정본과 갱신), 시행령 §11(검증은 보고한다).

갱신은 노트를 바꾸지 않는다(인스턴스 소유 바닥, Mechanism §1-2 5항). 그런데 갱신 뒤의 검증이 FAIL이면
그것이 새 판의 검사가 새로 잡은 것인지 전부터 있던 것인지 받는 쪽은 가를 수 없다 — 2026-12-06 실
인스턴스에서 갱신 뒤 FAIL 33건이 모두 갱신 전부터 있던 것이었는데, 그것을 알려면 사본에 갱신을 따로
돌려 앞뒤를 손으로 견줘야 했다.

그래서 적용 직전과 직후에 `osk doctor --health`를 **그때 이 vault에 설치된 판의 엔진으로** 따로 띄워 받는다.
앞의 것은 옛 판의 검사가 본 상태이고, 뒤의 것은 새 판의 검사가 본 같은 노트다. 뒤에만 있는 위반은 새 판이
새로 잡은 것(`introduced`), 양쪽에 다 있는 것은 전부터 있던 것(`preexisting`)이다. 남은 이행은 새 판의
것을 싣는다 — 판이 오르며 생긴 이행을 받는 쪽이 릴리스 노트를 읽지 않아도 알게 된다. 관측 절에서 기계로
고칠 것(`repairs`)과 백그라운드 검토 차단의 재판정(`containment`)도 새 판이 본 것을 싣는다.
점검과 대조는 읽기 전용이다. 실제로 해제한 차단은 적용을 마친 호출자가 따로 알린다.

"같은 노트"는 재서 확인한다(`stamp`). 두 점검 사이에 다른 세션이나 동기화가 노트·인용 기록·검증기 활성화
기록을 바꿨으면 앞뒤의 차이가 새 판 때문인지 그 변경 때문인지 알 수 없다 — 그때는 가르지 않는다. 한쪽을
재지 못했을 때도 같다.

갱신을 막지 않는다. 점검을 받지 못해도 적용은 그대로이고, 받지 못했다는 것만 보고에 남는다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections import Counter

from . import contract, core, evidence, health_keys, placement, roots, update_env
from .vault import Vault

# 노드 2천6백 개인 vault에서 검증이 8초, 남은 이행을 세는 데 17초다(2026-12-06 실측). 훨씬 큰 vault도
# 기다리되, 갱신을 부른 에이전트의 명령 시한을 넘기지는 않게 끊는다 — 끊기면 못 쟀다고 보고한다.
TIMEOUT = 180
EXAMPLES = 3
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

UNCHECKED = ("The update was applied, but the before-and-after checks are unavailable. This report cannot "
             "determine whether the update caused any failures. With the user's consent, run "
             "`osk doctor --vault` to see current failures.")
UNSPLIT = ("Could not separate violations by whether they predate the update (unsplit). See `before.error` "
           "for the reason. With the user's consent, run `osk doctor --vault` to check the current state.")
AFTER_ONLY = ("The post-update check reported no validation failures. A comparison is unavailable. "
              "See `before.error` for the reason.")
CLEAR = "The checks found no issues before or after the update."
MOVED = ("Notes, citation records or validator activation records changed between checks. The checks examined "
         "different states")


def _judgment(row) -> bool:
    """해제 근거로 쓸 clean에는 원본 실행과 기록 시각, 해시가 모두 있어야 한다."""
    if not isinstance(row, dict) or not isinstance(row.get("harness"), str) or not row["harness"].strip():
        return False
    at, output, evidence = row.get("at"), row.get("output"), row.get("evidence")
    if at is not None and (type(at) not in (int, float) or not 0 <= at < float("inf")):
        return False
    if not all(x is None or isinstance(x, str) for x in (output, evidence)):
        return False
    if row.get("basis") == "clean":
        return bool(at is not None and output and output.strip() and re.fullmatch(r"sha256:[0-9a-f]{64}", evidence or ""))
    return row.get("basis") in ("legacy", "breach", "missing", "changed")


def _containment_list(rows) -> bool:
    """한 호스트에 두 판정이 있으면 어느 쪽도 해제 근거로 믿지 않는다."""
    return (isinstance(rows, list) and all(_judgment(r) for r in rows)
            and len(rows) == len({r["harness"] for r in rows}))


def _well_formed(rep) -> bool:
    """`doctor --health`의 꼴 — 다른 판의 엔진이 낸 것이므로 믿지 않고 본다. 꼴이 틀린 것을 견주다 죽으면
    이미 적용된 갱신의 보고까지 잃는다."""
    return (isinstance(rep, dict) and isinstance(rep.get("verdict"), str)
            and isinstance(rep.get("failures"), dict)
            and all(isinstance(errs, list) for errs in rep["failures"].values())
            and isinstance(rep.get("migrations"), dict)
            and all(isinstance(n, int) for n in rep["migrations"].values())
            and isinstance(rep.get("migrations_unread", {}), dict)
            and _containment_list(rep.get("containment", [])))


def measure(vault: Vault, migrations: bool = True) -> dict:
    """이 vault를 `doctor --health`로 잰다 — `{verdict, failures, migrations, migrations_unread}`, 받지
    못하면 `{error}`. `migrations=False`는 남은 이행을 세지 않는다 — 적용 앞에는 뒤와 견줄 위반만 있으면 된다.

    재는 엔진은 **이 vault에 설치된 것**이다. 갱신이 바꾸는 것이 그 엔진이기 때문이다 — 갱신을 돌리는
    엔진은 다른 자리(검토한 체크아웃)에 있을 수 있고, 그것으로 재면 앞뒤를 같은 검사로 두 번 잰다.
    새 프로세스여야 한다. 적용 뒤에는 디스크의 엔진이 새 판인데 이 프로세스에는 옛 판의 모듈이 올라 있다."""
    engine = vault.root / "_governance" / "_engine"
    if not (engine / "osk").is_dir():
        return {"error": f"No engine is installed in this vault: {engine}"}
    env = {**os.environ, "OSK_VAULT_ROOT": str(vault.root), "PYTHONPATH": str(engine)}
    try:
        r = subprocess.run([str(update_env.python(vault)), "-m", "osk.cli", "doctor", "--health", "full" if migrations else "checks"],
                           capture_output=True, env=env, cwd=engine, timeout=TIMEOUT, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}
    try:
        rep = json.loads(r.stdout.decode("utf-8"))
    except (ValueError, RecursionError):      # 옛 판에는 `--health`가 없다 — 사용법 뒤 마지막 줄이 그 오류다
        said = r.stderr.decode("utf-8", "replace").strip().splitlines()
        return {"error": (said[-1] if said else "Could not read the check output")[:300]}
    if r.returncode:
        return {"error": f"The check command failed (exit code {r.returncode})"}
    if _well_formed(rep):
        if "failures_en" not in rep:
            return rep
        rep["failures"] = rep.pop("failures_en")
        if _well_formed(rep):
            return rep
    return {"error": "Unexpected check output format"}


def _watched(vault: Vault):
    """갱신이 쓰지 않으면서 검증의 결과를 정하는 것 — 세 공간의 노트(`.md`), 인용 기록(루트와 옛 자리의
    `_cited`·`_raw` 아래 전부), 검증기 활성화 기록, 외부 루트의 선언과 이 기기의 위치. 다른 대장은 넣지
    않는다: 승인 대장과 갱신 저널은 갱신 자신이 쓰고, 성장 대장은 훅이 턴마다 써서 넣으면 거의 언제나 바뀐
    것으로 나온다. 노트의 좌표가 가리키는 파일은 `_targets`가 따로 낸다."""
    for name in sorted({*vault.space_roots.values(), *placement.RECORD_DIRS}):
        for p in (vault.root / name).rglob("*"):
            inside = p.relative_to(vault.root).parts[:-1]
            if placement.is_md(p.name) or any(d in inside for d in placement.RECORD_DIRS):
                yield p
    for p in (vault.validators, vault.roots, roots.config_path(vault)):
        if p.is_file():
            yield p


def _targets(vault: Vault, external: roots.Roots, note: Path) -> list[tuple]:
    """노트의 관측 좌표가 가리키는 파일 — vault의 비노드 파일과 외부 루트의 파일. 좌표의 해석
    (`evidence.check`)은 그 파일이 있는지와 제목 범위를 읽으므로, 점검 사이에 그 파일이 바뀌면 노트가 그대로여도
    결과가 달라진다. 없는 파일은 줄이 없다 — 생기면 줄이 생겨 값이 달라진다. 읽히지 않는 노트는 좌표가 없다."""
    try:
        data = note.read_bytes()
        body = data[contract.body_offset(data):].decode("utf-8")
    except ValueError:      # UnicodeDecodeError는 ValueError다
        return []
    rows = []
    for coord in evidence.coordinates(body):
        kind, where = evidence.kind(coord), None
        if kind == "path":
            where = core.resolve_in_root(vault, coord.split("#", 1)[0].strip())
        elif kind == "external":
            alias, rest = roots.split(coord)
            try:
                where = external.file(alias, rest.partition("#")[0].strip())
            except (OSError, ValueError):      # 끊긴 별칭, 루트에 없는 파일
                where = None
        else:
            continue
        try:
            st = where.stat() if where is not None else None
        except OSError:
            st = None
        if st is not None:
            rows.append((coord, st.st_size, st.st_mtime_ns))
    return rows


def stamp(vault: Vault) -> str:
    """두 점검이 같은 것을 봤는지 가릴 값 — `_watched`의 자리·크기·수정 시각과, 노트의 좌표가 가리키는 파일의
    그것(`_targets`). 갱신은 여기에 쓰지 않으므로(Mechanism §1-2 5항) 두 점검의 앞뒤에서 이 값이 같으면 둘은
    같은 노트와 기록과 원자료를 봤다. 읽지 못하면 매번 다른 값을 낸다 — 같다고 말할 수 없기 때문이다. 외부
    루트의 선언이나 이 기기의 위치 파일이 깨져 있어도 그렇다: 점검은 갱신을 막지 않는다."""
    rows = []
    try:
        external = roots.Roots(vault)
        for p in _watched(vault):
            st = p.stat()
            rel = p.relative_to(vault.root)
            rows.append((rel.as_posix(), st.st_size, st.st_mtime_ns))
            if placement.is_md(p.name) and not any(d in rel.parts for d in placement.RECORD_DIRS):
                rows += _targets(vault, external, p)
    except (OSError, ValueError):      # 읽히지 않는 파일, 깨진 `.osk/roots.json`이나 루트 선언 대장
        return os.urandom(8).hex()
    return hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest()


def _violations(health: dict, display: dict) -> Counter:
    """Count duplicates by stable rule and subject, retaining the current wording for the report."""
    counts = Counter()
    for check, errors in health["failures"].items():
        for error in errors:
            key = health_keys.identity(check, str(error))
            counts[key] += 1
            display[key] = (check, str(error))
    return counts


def _by_check(found: Counter, display: dict) -> dict[str, int]:
    out = Counter()
    for key, n in found.items():
        out[display[key][0]] += n
    return dict(sorted(out.items()))


def _instruction(introduced: int, preexisting: int, migrations: dict, unread: dict,
                 repairs: dict | None = None) -> str:
    said = []
    if introduced:
        said.append(f"Violations newly detected by this version: {introduced} (introduced). The update "
                    "leaves notes unchanged, so the difference comes from the checks. Follow the migration "
                    "instructions for the affected check in this version’s UPGRADING section. Tell the user "
                    "that these findings first appeared after the update.")
    if migrations:
        said.append(f"Pending migrations by type: {len(migrations)}. Total items: {sum(migrations.values())} "
                    "(migrations). Preview with `osk doctor --migrate --plan`. If requested, apply once with "
                    "`osk doctor --migrate`.")
    if unread:
        said.append(f"Migration types with unknown target counts: {len(unread)} (migrations_unread). Show "
                    "the user why.")
    if preexisting:
        said.append(f"Violations present before the update: {preexisting} (preexisting). The update did not "
                    "cause them. With the user's consent, run `osk doctor --vault` to locate each issue.")
    if (repairs or {}).get("mechanical"):
        said.append(f"Observation section issues that can be repaired automatically: {repairs['mechanical']} "
                    "(repairs). Preview with `osk doctor --repair --plan`. If requested, apply once with "
                    "`osk doctor --repair`. This can also lift reverified false containment alerts.")
    return " ".join(said)


def _repairs(after: dict) -> dict:
    """뒤의 점검이 센 수리할 것 — 없거나 꼴이 다르거나(그 수를 세지 않는 판) 모두 0이면 빈 것이다."""
    found = after.get("repairs")
    if not (isinstance(found, dict) and all(isinstance(n, int) for n in found.values()) and any(found.values())):
        return {}
    return found


def _checks(before: dict, after: dict) -> dict:
    """노트 검증과 남은 이행·수리만 견준다. 노트가 바뀌어도 기기별 차단의 재판정은 따로 보인다."""
    if "error" in after:
        return {"error": after["error"], "instruction": UNCHECKED}
    display = {}
    now = _violations(after, display)
    due, unread, repairs = after["migrations"], after.get("migrations_unread") or {}, _repairs(after)
    out = {"after": {"verdict": after["verdict"], "failures": sum(now.values())},
           "migrations": due, **({"migrations_unread": unread} if unread else {}),
           **({"repairs": repairs} if repairs else {})}
    if "error" in before:
        # 앞을 못 쟀으면 가르지 않는다 — 전부를 새로 생긴 것으로도, 전부터 있던 것으로도 말하지 않는다
        said = [UNSPLIT if now else AFTER_ONLY, _instruction(0, 0, due, unread, repairs)]
        return {**out, "before": {"error": before["error"]}, "unsplit": _by_check(now, display),
                "instruction": " ".join(filter(None, said))}
    was = _violations(before, {})
    introduced, resolved, kept = now - was, was - now, now & was
    examples: dict[str, list[str]] = {}
    for key in introduced:
        check, e = display[key]
        if len(examples.setdefault(check, [])) < EXAMPLES:
            examples[check].append(e)
    instruction = _instruction(sum(introduced.values()), sum(kept.values()), due, unread, repairs)
    if resolved and not instruction:
        instruction = "The post-update check no longer reports the previous validation failures."
    return {"before": {"verdict": before["verdict"], "failures": sum(was.values())}, **out,
            "introduced": {check: {"count": n, "examples": examples[check]}
                           for check, n in _by_check(introduced, display).items()},
            "preexisting": _by_check(kept, display),
            "resolved": sum(resolved.values()),
            "instruction": instruction or CLEAR}


def compare(before: dict, after: dict, *, cleared: list[str] | None = None) -> dict:
    """갱신 보고의 `health` — 새 엔진의 재판정과 그 뒤 실제로 해제한 호스트를 구별한다."""
    out = _checks(before, after)
    codex = after.get("codex_setup")
    if ("error" not in out and isinstance(codex, list) and codex
            and all(isinstance(s, str) for s in codex)):
        out["codex_setup"] = codex
        action = ("Check the Codex entries in codex_setup with `setup.py doctor --harness codex`. "
                  "Review the setup plan for missing registrations. The update left app settings unchanged.")
        out["instruction"] = action if out["instruction"] == CLEAR else out["instruction"] + " " + action
    if "error" in out or not (rows := after.get("containment")):
        return out
    out["containment"] = rows
    said = [] if out["instruction"] == CLEAR else [out["instruction"]]
    if cleared is not None:
        out["containment_cleared"] = cleared
    if cleared:
        said.append(f"Background review unblocked for {', '.join(cleared)}. The same run record passed the "
                    "new version’s checks.")
    clean = [r["harness"] for r in rows if r["basis"] == "clean" and r["harness"] not in (cleared or [])]
    if clean:
        said.append(f"Runs for {', '.join(clean)} passed this version’s checks, but the block remains. "
                    "Recheck with `osk doctor --vault`. If the block can be lifted, view the plan with `osk "
                    "doctor --repair --plan`.")
    blocked = [f"{r['harness']}({r['basis']})" for r in rows if r["basis"] != "clean"]
    if blocked:
        said.append(f"The update did not unblock background review for {', '.join(blocked)}. Check the "
                    "reason with `osk doctor --vault` and tell the user.")
    out["instruction"] = " ".join(said)
    return out
