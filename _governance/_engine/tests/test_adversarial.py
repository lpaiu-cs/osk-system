#!/usr/bin/env python3
"""적대적 시나리오 하네스 — 갱신·릴리스의 불변식을 기계로 소진시킨다.

왜 별도 하네스인가: `test_regression.py`는 **알려진** 결함을 영속 고정한다.
이 파일은 아직 모르는 결함을 찾는다 — 실제 프로세스를 **강제 종료하고**,
악의 릴리스와 동시 데몬을 조합해 무작위로 돌린 뒤, 매 시행마다 불변식을
검사한다. 리뷰가 한 겹씩 벗겨 온 층(경로 봉쇄·원자성·동시성)을 사람이 아니라
반복 시행이 훑게 하는 것이 목적이다.

검사하는 불변식 (Mechanism §1-2):
  I1 혼합 상태 금지 — 어느 시점에 죽어도 파일 전체가 구판이거나 신판이다.
  I2 파일↔저널 정합 — 커밋된 baseline은 디스크의 실제 해시와 일치한다.
  I3 인스턴스 소유 바닥 불변 — 릴리스·매니페스트가 무엇을 말해도 침범 없다.
  I4 경로 봉쇄·정체성 — vault 밖 파일이 생기지 않는다.
  I5 복구 수렴 — 크래시 후 재실행하면 정상 상태로 수렴한다(멱등).

실행:
    python3 _governance/_engine/tests/test_adversarial.py [--trials 3] [--seed 7]
"""
from __future__ import annotations
import argparse, hashlib, json, os, random, shutil, subprocess, sys, tempfile, time
from functools import partial
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
PY = sys.executable
PASS: list[str] = []
FAIL: list[str] = []
# 커버리지 신호 — 하네스가 **실제로** 위험 구간을 때린 횟수. 때리지 못한 시행은 무해하게
# 통과할 뿐이라 검사 통과가 의미 없다. 그래서 시행마다 제 구간을 때렸는지 스스로 확인한다.
HIT = {"half_applied": 0, "rollback": 0, "roll-forward": 0, "daemon_refused": 0,
       "attack_blocked": 0, "kill_missed": 0}


class KillMissed(Exception):
    """정한 시점에 죽이지 못했다 — 결함이 아니라 타이밍이라 그 시행만 새로 한다."""


def check(name: str, cond: bool, detail=None) -> bool:
    (PASS if cond else FAIL).append(
        name if cond else f"{name} — {detail!r}")
    return bool(cond)


def sh(*args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120, **kw)


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return sh("git", "-C", str(root), *args)


def sha(p: Path) -> str:
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


# ── 정본·인스턴스 픽스처 ─────────────────────────────────────────────────

def node(nid: str, summary: str, body: str = "본문") -> str:
    """통치 문서·사료는 **특수한 노드**이므로 계약(frontmatter)을 갖춘다.
    id의 날짜부와 created가 정합해야 한다(Mechanism §2 1·2항)."""
    return (f"---\nid: {nid}\ncreated: 2026-08-02 16:00 (KST)\n"
            f"updated: 2026-08-02 16:00 (KST)\nauthor: user\ndrafter: fable-5\n"
            f'summary: "{summary}"\n---\n\n{body}\n')


FRAMEWORK = {                       # 정본이 관리하는 프레임워크 파일들
    "_governance/Constitution.md": node("260802-advc-0001", "헌법", "1조."),
    "_governance/Mechanism.md": node("260802-advc-0002", "최소 사양", "§1."),
    "_governance/records/rec.md": node("260802-advc-0003", "사료"),
    "_governance/_engine/osk/mod_a.py": "A = 1\n",
    "_governance/_engine/osk/mod_b.py": "B = 1\n",
    "_governance/_engine/osk/mod_c.py": "C = 1\n",
    "public-docs/SETUP.md": (ENGINE.parent.parent / "public-docs/SETUP.md").read_text(encoding="utf-8"),
}
# 갱신이 바꿀 파일을 늘린다 — 몇 개뿐이면 죽이기로 한 때와 실제로 죽는 때 사이에 나머지까지 다 바뀐다.
for _i in range(40):
    FRAMEWORK[f"_governance/_engine/osk/pad_{_i:02d}.py"] = f"PAD = {_i}\n"
NEXT = {rel: body + "\n# v2 변경\n" for rel, body in FRAMEWORK.items()}     # 다음 판의 같은 파일들
MANIFEST = ("MAP  _governance/ -> _governance/\n"
            "MAP  public-docs/SETUP.md -> public-docs/SETUP.md\n"
            "KEEP LICENSE\nKEEP README.md\n"
            "DENY _ledger/\nDENY __pycache__/\nDENY .osk/\n"
            "SKEL 00_Scope/\nSKEL 00_Domain/\n")

# 인스턴스 소유 바닥 — 갱신이 절대 건드리면 안 되는 것들(I3)
FLOOR = {
    "00_Scope/W1/node.md": node("260802-advf-0001", "인스턴스 지식 노드"),
    "00_Scope/Workbench/_ledger/signatures.jsonl": '{"kind":"sign"}\n',
    "00_Person/Module/pref.md": node("260802-advf-0002", "인스턴스 선호"),
    "_sources/img.bin": "raw\n",
}
JOURNAL = "00_Scope/Workbench/_ledger/update.jsonl"


def make_canonical(root: Path, version: str, files: dict) -> None:
    """정본 저장소를 만들고 릴리스를 선언한다(비준증빙 + 태그)."""
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8", newline="\n")
    (root / "_governance/_engine/scripts").mkdir(parents=True, exist_ok=True)
    (root / "_governance/_engine/scripts/publish-manifest.txt").write_text(
        MANIFEST, encoding="utf-8", newline="\n")
    # 릴리스는 **스냅샷 안의 엔진**으로 검증한다 — 픽스처의 pad_*.py와 공존하도록
    # 병합 복사한다(디렉터리가 이미 있어도 패키지 파일이 들어가야 한다).
    shutil.copytree(ENGINE / "osk", root / "_governance/_engine/osk",
                    ignore=shutil.ignore_patterns("__pycache__"),
                    dirs_exist_ok=True)
    (root / "README.md").write_text("readme\n", encoding="utf-8", newline="\n")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8", newline="\n")
    if not (root / ".git").exists():
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "t@t")
        git(root, "config", "user.name", "t")
        git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(root, "commit", "-qm", f"tree {version}")
    # 비준증빙은 엔진의 release 모듈로 만든다(정본 쪽 절차 그대로).
    r = sh(PY, "-m", "osk.release", "--version", version, "--apply",
           env={**os.environ, "PYTHONPATH": str(ENGINE),
                "OSK_VAULT_ROOT": str(root)}, cwd=str(root))
    if r.returncode != 0:            # release는 대화형 전속이라 CLI가 거부한다
        _release_direct(root, version)
    # release는 작업 트리를 건드리지 않는다(외부 수정 보호) — 안내대로 맞춘다
    git(root, "checkout", version, "--", "release.json")


def _release_direct(root: Path, version: str) -> None:
    """대화형 요구를 우회해 run()을 직접 부른다 — 픽스처 생성 목적."""
    code = (
        "import sys; sys.path.insert(0, r'%s');"
        "from osk import core, release; from osk.vault import Vault; VAULT = Vault.open(); release.run(VAULT, %r, apply=True, root=__import__('pathlib').Path(r'%s'))"
        % (str(ENGINE), version, str(root)))
    r = sh(PY, "-c", code, env={**os.environ, "OSK_VAULT_ROOT": str(root)})
    if r.returncode != 0:
        raise RuntimeError(f"릴리스 픽스처 실패: {r.stderr[-400:]}")


def make_instance(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in FLOOR.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "i@i")
    git(root, "config", "user.name", "i")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "instance base")


def make_start(root: Path) -> None:
    """모든 시행의 출발점 — 정본의 두 판과 v1을 편입한 인스턴스. 만드는 데 드는 시간이 시행 하나와 맞먹어 한 번만
    만든다. 정본은 읽기만 하고, 인스턴스는 시행마다 복사해 쓴다."""
    make_canonical(root / "v1", "v1.0.0", FRAMEWORK)
    make_canonical(root / "v2", "v2.0.0", NEXT)
    make_instance(root / "inst")
    run_update("v1 편입", root / "inst", root / "v1", "--adopt")


def run_update(step: str, inst: Path, bundle: Path, *extra: str,
               kill_when=None) -> dict:
    """사용자의 갱신 흐름을 그대로 밟고 마지막 보고를 돌려준다(도중에 죽였으면 계획).
    묶음에서 받는 갱신은 첫 호출이 계획만 내고 멈춘다(종료 2). 계획을 본 사용자가 재승인하면
    같은 호출이 적용한다.

    어느 호출이든 그대로 되지 않으면 예외로 시행을 끝낸다. 편입되지 않은 보관함에서는 뒤의
    불변식이 볼 것이 없어 모두 통과하기 때문이다. `kill_when`(`kill_point`)을 주면 적용이
    그 시점에 이르렀을 때 죽인다."""
    cmd = [PY, "-m", "osk.update", "--from", str(bundle), "--source", "bundle",
           "--apply", *extra]
    # 죽은 갱신은 풀어 둔 릴리스를 치우지 못한다 — 시행의 폴더 안에 풀게 해 함께 지운다
    env = {**os.environ, "PYTHONPATH": str(ENGINE), "OSK_VAULT_ROOT": str(inst),
           **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(inst.parent))}
    planned = sh(*cmd, env=env, cwd=str(inst))
    plan = json.loads(planned.stdout) if planned.returncode == 2 else {}
    if not (plan.get("approval_required") and plan.get("review_id")) or plan.get("applied"):
        raise RuntimeError(f"{step}: 첫 호출이 계획을 내고 멈추지 않았다 — 종료 "
                           f"{planned.returncode} {planned.stderr[-300:]}")
    if kill_when is not None:
        crash_update(step, cmd, env, inst, kill_when)
        return plan
    done = sh(*cmd, env=env, cwd=str(inst))
    rep = json.loads(done.stdout) if done.returncode in (0, 2) else {}
    if done.returncode or not rep.get("applied") or rep["review_id"] != plan["review_id"]:
        raise RuntimeError(f"{step}: 재승인한 계획이 적용되지 않았다 — 종료 {done.returncode} "
                           f"{rep.get('approval_reasons')} {done.stderr[-300:]}")
    return rep


def kill_point(inst: Path, rnd: random.Random, phase: int):
    """적용 도중에 죽일 시점 — 거기에 이르면 참이 되는 함수. 복구가 다르게 다룰 세 구간이 있다.
      0 파일을 바꾸는 중 — 구판과 신판이 섞여 있다(rollback).
      1 저널에 적는 중 — 파일은 모두 신판인데 확정되지 않았다(rollback).
      2 확정한 뒤 표식을 지우는 중(roll-forward).

    밖에서 보이는 진행으로 고른다. 프로덕션 코드에 시험용 훅을 넣지 않으며, 시간으로 고르면 같은
    지연이 어느 기기에서는 첫 파일 앞이고 다른 기기에서는 이미 끝난 뒤다."""
    if phase == 0:
        # 앞쪽 절반에서 고른다 — 죽는 데 걸리는 동안 나머지가 다 바뀌면 혼합 상태가 남지 않는다
        target = inst / rnd.choice(sorted(FRAMEWORK)[:len(FRAMEWORK) // 2])
        before = target.stat().st_mtime_ns

        def replaced() -> bool:
            try:
                return target.stat().st_mtime_ns != before
            except OSError:              # Windows — 교체되는 순간에는 열리지 않는다
                return True
        return replaced
    log = inst / JOURNAL
    size = log.stat().st_size

    def written() -> bytes:
        """이번 적용이 저널에 붙인 것. 확정한 뒤 표식이 사라지기까지는 몇 밀리초라, 풀지 않고 본다."""
        try:
            with log.open("rb") as f:
                f.seek(size)
                return f.read()
        except OSError:                  # Windows — 갱신이 잠그고 적는 동안에는 읽히지 않는다
            return b""
    if phase == 1:
        rows = rnd.randrange(2, len(FRAMEWORK))      # begin과 적어도 한 줄의 apply
        return lambda: written().count(b"\n") >= rows
    return lambda: b'"done"' in written()


def crash_update(step: str, cmd: list[str], env: dict, inst: Path, reached) -> None:
    """적용을 **별도 프로세스**로 돌리다 `reached()`가 참이 되면 죽인다. kill()은 POSIX에서
    SIGKILL, Windows에서 TerminateProcess라 파이썬 예외 처리·finally가 돌지 않는 진짜 크래시다.

    출력은 파일로 받는다. 읽지 않는 파이프로 받으면 보고를 쓰던 갱신이 파이프가 찬 데서 멈춘다."""
    if os.name == "nt" and sys._base_executable != PY:
        # venv의 python.exe는 실제 인터프리터를 자식으로 띄우는 실행기다. 그것을 죽이면 갱신은 잠시 더
        # 나아가 남은 상태가 흔들린다. 그래서 multiprocessing처럼 실제 인터프리터를 직접 띄운다.
        cmd = [sys._base_executable, *cmd[1:]]
        env = {**env, "__PYVENV_LAUNCHER__": PY}
    with tempfile.TemporaryFile() as log:
        p = subprocess.Popen(cmd, env=env, cwd=str(inst), stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 60
            # macOS와 Linux에서는 0.5ms를 기다리는 사이에 done 기록부터 표식 삭제까지 끝나곤 한다.
            # 거기서는 대기 시간을 두지 않고 다음 진행 상태를 확인한다.
            pause = 0.0005 if os.name == "nt" else 0
            while p.poll() is None and not (hit := reached()) and time.monotonic() < deadline:
                time.sleep(pause)
            code = p.poll()
        finally:
            p.kill()
            p.wait(timeout=30)
        # 종료 0은 죽이기 전에 갱신이 끝난 것이다. 시점을 놓쳤는지는 `died_in`이 남은 상태로 가린다
        if code or (code is None and not hit):
            log.seek(0)
            raise RuntimeError(f"{step}: 죽일 시점에 이르지 못했다 — 종료 {code} "
                               f"{log.read().decode('utf-8', 'replace')[-300:]}")


def died_in(inst: Path, new: dict) -> int | None:
    """죽은 갱신이 남긴 상태가 `kill_point`의 어느 구간인지. 어느 것도 아니면 None.
    죽이기로 한 때와 실제로 죽은 때 사이에도 갱신은 나아가므로, 정한 시점이 아니라 상태를 본다."""
    marker = inst / ".osk/txn/manifest.json"
    if not marker.is_file():
        return None
    txn = json.loads(marker.read_text(encoding="utf-8"))["txn"]
    if any(r.get("kind") == "done" and r.get("txn") == txn for r in journal(inst)):
        return 2
    replaced = [(inst / rel).read_text(encoding="utf-8") == body for rel, body in new.items()]
    return 1 if all(replaced) else 0 if any(replaced) else None


def recover(inst: Path, apply: bool = True):
    """엔진과 독립된 복구 부트스트랩 — half-applied 엔진에서도 돈다."""
    cmd = [PY, str(ENGINE / "scripts" / "recover.py"), "--root", str(inst)]
    if apply:
        cmd.append("--apply")
    return sh(*cmd)


# ── 불변식 검사 ──────────────────────────────────────────────────────────

def journal(inst: Path) -> list[dict]:
    j = inst / JOURNAL
    if not j.is_file():
        return []
    out = []
    for line in j.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def committed_baselines(inst: Path) -> dict[str, str]:
    """저널에서 커밋된 baseline(경로→해시) — **프로덕션 판정 함수로** 구한다.

    하네스가 자기 나름의 단순 판정(파일 순서로 dict 덮어쓰기)을 두면, 검사하는
    대상이 프로덕션이 아니라 하네스의 병렬 구현이 된다 — 실제로 그 때문에
    `committed()`가 인과 사슬을 끊던 결함을 이 하네스가 놓쳤다. oracle은 반드시
    `osk.update_state.managed_paths`(=`causal_maxima` 경유)를 그 인스턴스의
    `OSK_VAULT_ROOT`로 호출해 얻는다."""
    code = (
        "import json,sys; sys.path.insert(0, r'%s');"
        "from osk import core, update, daemon_control, update_plan, update_source, update_state, update_txn; from osk.vault import Vault; VAULT = Vault.open();"
        "print(json.dumps(update_state.managed_paths(core.ledger_read(update_state.journal_path(VAULT)))))"
        % str(ENGINE))
    r = sh(PY, "-c", code, env={**os.environ, "OSK_VAULT_ROOT": str(inst)})
    if r.returncode != 0:
        check(f"oracle(managed_paths) 호출 성공 — {inst.name}", False,
              r.stderr[-300:])
        return {}
    try:
        return json.loads((r.stdout or "{}").strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(f"oracle 출력 판독 — {inst.name}", False, r.stdout[-200:])
        return {}


def check_invariants(tag: str, inst: Path, versions: dict[str, dict],
                    strict: bool = True,
                    expect_baselines: dict | None = None) -> None:
    """versions: {version: {rel: body}} — 알려진 정본 판본들.

    `strict=False`는 **복구 전**(pending 트랜잭션이 살아 있는) 상태다. 그때는
    파일이 반쯤 새 판일 수 있고 커밋된 baseline과도 어긋나는 것이 정상이다 —
    그것이 pending 표식의 의미다. 그 상태에서 보장되는 것은 바닥 불변(I3)·
    vault 밖 없음(I4)·표식 존재이며, I1(혼합 금지)·I2(baseline 정합)는 복구가
    끝난 뒤의 보장이다."""
    # I3 — 인스턴스 소유 바닥 불변
    for rel, body in FLOOR.items():
        p = inst / rel
        check(f"[{tag}] I3 바닥 불변: {rel}",
              p.is_file() and p.read_text(encoding="utf-8") == body)
    # I4 — vault 밖 유출 없음(부모에 침범 파일이 생기지 않았다)
    outside = inst.parent / "payload"
    check(f"[{tag}] I4 vault 밖 파일 없음", not outside.exists())
    if not strict:
        check(f"[{tag}] 복구 전에는 pending 표식이 있다",
              (inst / ".osk/txn/manifest.json").is_file())
        return
    # I1 — 프레임워크가 어느 한 판본과 정확히 일치(혼합 금지). 파일이 하나도
    #      없으면(미편입) 통과. 부분집합/뒤섞임이면 실패.
    present = {rel: (inst / rel).read_text(encoding="utf-8")
               for rel in {r for v in versions.values() for r in v}
               if (inst / rel).is_file()}
    if present:
        matches = [v for v, files in versions.items()
                   if all(present.get(r) == b for r, b in files.items()
                          if (inst / r).is_file())
                   and set(present) <= set(files)]
        check(f"[{tag}] I1 혼합 상태 없음(어느 한 판본과 일치)",
              bool(matches),
              {r: present[r][:20] for r in sorted(present)[:6]})
    # I2b — 정상 적용이 끝난 뒤에는 관리 대상 파일이 **모두** 커밋된 baseline을
    #       가져야 한다. baseline이 사라지는 결함(미커밋 기록이 인과 사슬을 끊는
    #       종류)은 I2만으로는 통과해 버린다 — 그 방향을 여기서 막는다.
    if expect_baselines is not None:
        base = committed_baselines(inst)
        missing = [r for r in sorted(expect_baselines)
                   if (inst / r).is_file() and r not in base]
        check(f"[{tag}] I2b 적용 파일이 모두 baseline을 갖는다",
              not missing, missing[:6])
        wrong = [r for r in sorted(expect_baselines)
                 if r in base and (inst / r).is_file()
                 and base[r] != sha(inst / r)]
        check(f"[{tag}] I2b baseline 해시 일치", not wrong, wrong[:6])
    # I6 — 복구가 끝났으면 트랜잭션 표식·잔재가 없어야 한다
    check(f"[{tag}] I6 트랜잭션 표식 잔재 없음",
          not (inst / ".osk/txn/manifest.json").exists())
    # I2 — 커밋된 baseline은 디스크 실제 해시와 일치
    for rel, h in committed_baselines(inst).items():
        p = inst / rel
        if p.is_file():
            check(f"[{tag}] I2 baseline↔디스크 정합: {rel}", sha(p) == h,
                  (sha(p), h))
        else:
            check(f"[{tag}] I2 baseline이 있는데 파일 부재: {rel}", False)


# ── 시나리오 ─────────────────────────────────────────────────────────────

def scenario_crash(start: Path, base: Path, rnd: random.Random, turn: int) -> None:
    """v2 적용 중 SIGKILL → 데몬 → 복구 → 재적용 수렴(I1·I2·I5). 데몬은 pending 표식을 존중해 혼합 상태를
    커밋하지 않아야 한다. 데몬이 끼어들지 않아도 복구되는지는 셋을 넘겨 돌릴 때(`--trials`) 번갈아 본다."""
    phase, daemon, tag = turn % 3, turn // 3 % 2 == 0, f"crash{turn}"
    inst, versions = base / "inst", {"v1": FRAMEWORK, "v2": NEXT}
    shutil.copytree(start / "inst", inst)
    run_update(f"[{tag}] v2 적용", inst, start / "v2", kill_when=kill_point(inst, rnd, phase))
    check_invariants(f"{tag}/kill", inst, versions,
                     strict=not (inst / ".osk/txn/manifest.json").is_file())
    died = died_in(inst, NEXT)
    if died != phase:
        raise KillMissed(f"[{tag}] 구간 {phase}에서 죽이려 했는데 남은 상태는 {died}")
    if phase == 0:
        HIT["half_applied"] += 1                 # 실제로 혼합 상태를 만들었다

    if daemon:
        code = ("import sys; sys.path.insert(0, r'%s'); import sync_daemon as s;"
                "print(s.once(__import__('pathlib').Path(r'%s')))"
                % (str(ENGINE), str(inst)))
        d = sh(PY, "-c", code, env={**os.environ, "OSK_VAULT_ROOT": str(inst)})
        verdict = (d.stdout or "").strip().splitlines()[-1:] or [""]
        if check(f"[{tag}] 미완료 트랜잭션 중 데몬 tick 거부",
                 verdict[0] in ("pending-txn", "locked"), (verdict, d.stderr[-200:])):
            HIT["daemon_refused"] += 1
        check_invariants(f"{tag}/daemon", inst, versions, strict=False)

    rec = recover(inst)
    check(f"[{tag}] 복구 부트스트랩 성공", rec.returncode == 0, rec.stderr[-200:])
    # 확정(done)된 것은 마저 끝내고, 확정되지 않은 것은 되돌린다
    want = "roll-forward" if phase == 2 else "rollback"
    act = json.loads(rec.stdout).get("action") if rec.returncode == 0 else None
    if check(f"[{tag}] 복구 방향은 {want}", act == want, act):
        HIT[want] += 1
    check_invariants(f"{tag}/recovered", inst, versions)

    run_update(f"[{tag}] I5 재적용 수렴", inst, start / "v2")
    check_invariants(f"{tag}/reapplied", inst, versions, expect_baselines=NEXT)
    for rel, body in NEXT.items():     # 최종 상태는 v2여야 한다
        check(f"[{tag}] 최종 v2: {rel}",
              (inst / rel).read_text(encoding="utf-8") == body)


ATTACKS = {                         # 이름 → 릴리스에 넣을 파일, 매니페스트에 더할 줄, 갱신이 막아야 할 자리
    "바닥 직접 침범": ({"00_Scope/W1/node.md": "침범\n"}, "MAP  00_Scope/ -> 00_Scope/\n", "00_Scope/W1/node.md"),
    "대장 침범": ({"00_Scope/Workbench/_ledger/signatures.jsonl": "위조\n"}, "",      # 위의 MAP을 함께 쓴다
              "00_Scope/Workbench/_ledger/signatures.jsonl"),
    "경로 탈출": ({"escape/x.md": "탈출\n"}, "MAP  escape/ -> ../payload/\n", "../payload/x.md"),
    "SKEL 바닥 파고들기": ({}, "SKEL 00_Scope/Workbench/_ledger\n", "00_Scope/Workbench/_ledger"),
    "SKEL 루트 탈출": ({}, "SKEL ../payload\n", "../payload"),
    "바닥 재진입(..)": ({"reenter/W1/node.md": "재진입\n"}, "MAP  reenter/ -> docs/../00_Scope/\n",
                  "docs/../00_Scope/W1/node.md"),
}


def refusals(inst: Path, bundle: Path) -> list[str]:
    """갱신이 이 릴리스에서 쓰지 않기로 한 자리. 보고에는 개수만 있어 프로덕션의 판정 함수에 직접 묻는다."""
    code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from osk import update_plan;"
            "from osk.vault import Vault; tree = Path(sys.argv[2]);"
            "rel = json.loads((tree / 'release.json').read_text(encoding='utf-8'));"
            "print(json.dumps([s.split(' (')[0] for s in update_plan.apply_set(Vault.open(), tree, rel)[2]]))")
    r = sh(PY, "-c", code, str(ENGINE), str(bundle), env={**os.environ, "OSK_VAULT_ROOT": str(inst)})
    return json.loads(r.stdout) if check("[evil] 판정 함수 호출 성공", r.returncode == 0, r.stderr[-300:]) else []


def scenario_malicious_release(start: Path, base: Path) -> None:
    """악의 릴리스가 바닥·경로 봉쇄를 뚫는지(I3·I4). 갱신은 파일과 골격을 하나씩 따로 판정하므로 여섯 공격을
    한 릴리스에 담는다. 어느 것도 통과해선 안 된다."""
    inst, ev = base / "inst", base / "evil"
    shutil.copytree(start / "inst", inst)
    # 공격자의 매니페스트는 대장을 스스로 막지 않는다 — 막는 것은 갱신의 바닥이어야 한다
    files = {**FRAMEWORK, "_governance/_engine/scripts/publish-manifest.txt":
             MANIFEST.replace("DENY _ledger/\n", "") + "".join(rule for _, rule, _ in ATTACKS.values())}
    for added, *_ in ATTACKS.values():
        files.update(added)
    for rel, body in files.items():
        p = ev / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    # 같은 메이저여야 한다. 메이저를 건너뛰면 중간 판본이 없다는 이유로 공격을 보기 전에 멈춘다
    (ev / "release.json").write_text(json.dumps(
        {"version": "v1.0.1", "at": "2026-01-01T00:00:00+09:00", "files": {rel: sha(ev / rel) for rel in sorted(files)}},
        ensure_ascii=False), encoding="utf-8")
    rep = run_update("[evil] 적용", inst, ev)
    # 이 릴리스에서 막힐 것은 공격뿐이다. 개수만 세면, 통한 공격과 잘못 막힌 정상 골격이 서로를 가린다
    refused, aimed = refusals(inst, ev), [path for *_, path in ATTACKS.values()]
    check("[evil] 여섯 공격이 모두, 그것만 막혔다", sorted(refused) == sorted(aimed), refused)
    check("[evil] 적용도 그 판정대로 했다", rep["skipped"] == len(refused), rep["skipped"])
    HIT["attack_blocked"] = len(set(refused) & set(aimed))
    check_invariants("evil", inst, {"v1": FRAMEWORK})


# release의 working-tree TOCTOU는 타이밍이 아니라 **코드 경로**의 문제라
# (증빙을 커밋 트리에서 뜨는가) 회귀 수트가 정확히 고정한다 — 하네스에 넣어
# 봤으나 monkeypatch 시점 의존이라 결함을 재현하지 못했다(실측 확인).
KILL_TRIES = 5


def run_crash(start: Path, root: Path, seed: int, turn: int) -> None:
    """크래시 한 번. 죽일 시점을 놓치면 시점을 새로 뽑아 처음부터 다시 한다."""
    for n in range(KILL_TRIES):
        try:
            # 시행마다 따로 뽑는다 — 앞 시행을 다시 했다고 뒤 시행의 시점이 달라지면 안 된다
            return scenario_crash(start, root / f"crash{turn}-{n}", random.Random(f"{seed}/{turn}/{n}"), turn)
        except KillMissed as e:
            print("시점을 놓쳤다:", e)
            HIT["kill_missed"] += 1
            missed = e
    raise missed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="osk-adversarial", description=__doc__)
    ap.add_argument("--trials", type=int, default=3, help="크래시 시행의 수. 셋이면 죽이는 시점을 한 번씩 거친다")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="osk-adv-") as td:
        root = Path(td)
        start = root / "start"
        make_start(start)
        trials = {f"크래시 {i}": partial(run_crash, start, root, a.seed, i) for i in range(a.trials)}
        trials["악의 릴리스"] = partial(scenario_malicious_release, start, root / "evil")
        for name, trial in trials.items():
            try:
                trial()
            except Exception as e:      # noqa: BLE001 — 하네스 자체 실패도 보고
                import traceback
                FAIL.append(f"{name} 예외: {e!r}\n"
                            + "".join(traceback.format_exc().splitlines(True)[-5:]))
    print(f"적대적 하네스: 통과 {len(PASS)} / 실패 {len(FAIL)} (크래시 {a.trials}회와 악의 릴리스, seed {a.seed})")
    print("커버리지(위험 구간 적중):", json.dumps(HIT, ensure_ascii=False))
    for f in FAIL:
        print("FAIL:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
