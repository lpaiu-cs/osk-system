"""osk.update_health — 갱신 앞뒤의 vault 점검을 견준다.

구현 근거: Mechanism §1-2(정본과 갱신), 시행령 §11(검증은 보고한다).

갱신은 노트를 바꾸지 않는다(인스턴스 소유 바닥, Mechanism §1-2 5항). 그런데 갱신 뒤의 검증이 FAIL이면
그것이 새 판의 검사가 새로 잡은 것인지 전부터 있던 것인지 받는 쪽은 가를 수 없다 — 2026-12-06 실
인스턴스에서 갱신 뒤 FAIL 33건이 모두 갱신 전부터 있던 것이었는데, 그것을 알려면 사본에 갱신을 따로
돌려 앞뒤를 손으로 견줘야 했다.

그래서 적용 직전과 직후에 `osk doctor --health`를 **그때 디스크에 놓인 판의 엔진으로** 따로 띄워 받는다.
앞의 것은 옛 판의 검사가 본 상태이고, 뒤의 것은 새 판의 검사가 본 같은 노트다. 뒤에만 있는 위반은 새 판이
새로 잡은 것(`introduced`), 양쪽에 다 있는 것은 전부터 있던 것(`preexisting`)이다. 남은 이행은 새 판의
것을 싣는다 — 판이 오르며 생긴 이행을 받는 쪽이 릴리스 노트를 읽지 않아도 알게 된다. 관측 절에서 기계로
고칠 것(`repairs`)도 새 판이 센 것을 싣는다(`osk doctor --repair`).

갱신을 막지 않는다. 점검을 받지 못해도 적용은 그대로이고, 받지 못했다는 것만 보고에 남는다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .vault import Vault

# 노드 2천6백 개인 vault에서 검증이 8초, 남은 이행을 세는 데 17초다(2026-12-06 실측). 훨씬 큰 vault도
# 기다리되, 갱신을 부른 에이전트의 명령 시한을 넘기지는 않게 끊는다 — 끊기면 못 쟀다고 보고한다.
TIMEOUT = 180
EXAMPLES = 3
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

UNCHECKED = ("갱신은 적용됐다. 앞뒤 점검은 받지 못했다 — `osk doctor --vault`를 직접 돌려 실패 항목을 본다. "
             "거기 나온 것이 이번 갱신 때문인지는 이 보고로 가를 수 없다.")
UNSPLIT = ("갱신 전 상태를 재지 못해 위반을 갱신 전후로 가르지 못했다(unsplit) — `osk doctor --vault`로 "
           "지금 상태를 본다.")


def measure(vault: Vault, migrations: bool = True) -> dict:
    """이 vault를 `doctor --health`로 잰다 — `{verdict, failures, migrations}`, 받지 못하면 `{error}`.
    `migrations=False`는 남은 이행을 세지 않는다 — 적용 앞에는 뒤와 견줄 위반만 있으면 된다.

    새 프로세스여야 한다. 적용 뒤에는 디스크의 엔진이 새 판인데 이 프로세스에는 옛 판의 모듈이 올라 있다 —
    여기서 import해 재면 옛 검사로 두 번 재거나 옛 모듈과 새 모듈이 섞인다."""
    engine = Path(__file__).resolve().parents[1]
    env = {**os.environ, "OSK_VAULT_ROOT": str(vault.root), "PYTHONPATH": str(engine)}
    try:
        r = subprocess.run([sys.executable, "-m", "osk.cli", "doctor", "--health", "full" if migrations else "checks"],
                           capture_output=True, env=env, cwd=engine, timeout=TIMEOUT, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}
    try:
        rep = json.loads(r.stdout.decode("utf-8"))
    except (ValueError, RecursionError):      # 옛 판에는 `--health`가 없다 — 사용법 오류가 stderr로 온다
        return {"error": (r.stderr.decode("utf-8", "replace").strip() or "점검 출력을 읽지 못했다")[-300:]}
    if not (isinstance(rep, dict) and isinstance(rep.get("failures"), dict)
            and isinstance(rep.get("migrations"), dict)):
        return {"error": "점검 출력의 꼴이 다르다"}
    return rep


def _violations(health: dict) -> Counter:
    """(검사, 위반 문구)의 수 — 같은 문구가 두 번 나오는 위반(한 노드의 같은 줄 둘)도 따로 센다."""
    return Counter((check, str(e)) for check, errs in health["failures"].items() for e in errs)


def _by_check(found: Counter) -> dict[str, int]:
    out: dict[str, int] = {}
    for (check, _), n in found.items():
        out[check] = out.get(check, 0) + n
    return dict(sorted(out.items()))


def _instruction(introduced: int, preexisting: int, migrations: dict, repairs: dict | None = None) -> str:
    said = []
    if introduced:
        said.append(f"새 판의 검사가 새로 잡은 위반이 {introduced}건이다(introduced) — 갱신은 노트를 바꾸지 "
                    "않으므로 검사가 달라진 것이다. 이 판의 UPGRADING 절에서 그 검사의 이행을 찾아 따르고, "
                    "사용자에게 갱신 뒤 새로 생긴 일이라고 알린다.")
    if migrations:
        said.append(f"남은 이행이 {len(migrations)}종 {sum(migrations.values())}건이다(migrations) — "
                    "`osk doctor --migrate`가 계획을 보이고, 사용자 확인 뒤의 같은 실행이 적용한다.")
    if preexisting:
        said.append(f"갱신 전부터 있던 위반이 {preexisting}건이다(preexisting) — 이번 갱신 때문이 아니다. "
                    "`osk doctor --vault`가 항목마다 고칠 자리를 알린다. 사용자에게 갱신과 무관하다고 알린다.")
    if (repairs or {}).get("mechanical"):
        said.append(f"관측 절에 기계로 고칠 것이 {repairs['mechanical']}건이다(repairs) — `osk doctor --repair`가 "
                    "계획을 보이고, 사용자 확인 뒤의 같은 실행이 고친다.")
    return " ".join(said) or "갱신 앞뒤 점검에 걸린 것이 없다."


def compare(before: dict, after: dict) -> dict:
    """적용 앞(`before`)과 뒤(`after`)의 `measure`를 견준 보고 — 갱신 보고의 `health`다."""
    if "error" in after:
        return {"error": after["error"], "instruction": UNCHECKED}
    now = _violations(after)
    repairs = after.get("repairs") if isinstance(after.get("repairs"), dict) else {}
    out = {"after": {"verdict": after["verdict"], "failures": sum(now.values())},
           "migrations": after["migrations"], "repairs": repairs}
    if "error" in before:
        # 앞을 못 쟀으면 가르지 않는다 — 전부를 새로 생긴 것으로도, 전부터 있던 것으로도 말하지 않는다
        rest = _instruction(0, 0, after["migrations"], repairs) if after["migrations"] or repairs or not now else ""
        return {**out, "before": {"error": before["error"]}, "unsplit": _by_check(now),
                "instruction": " ".join(filter(None, [UNSPLIT if now else "", rest]))}
    was = _violations(before)
    introduced, resolved, kept = now - was, was - now, now & was
    examples: dict[str, list[str]] = {}
    for check, e in introduced:
        if len(examples.setdefault(check, [])) < EXAMPLES:
            examples[check].append(e)
    return {"before": {"verdict": before["verdict"], "failures": sum(was.values())}, **out,
            "introduced": {check: {"count": n, "examples": examples[check]}
                           for check, n in _by_check(introduced).items()},
            "preexisting": _by_check(kept),
            "resolved": sum(resolved.values()),
            "instruction": _instruction(sum(introduced.values()), sum(kept.values()), after["migrations"],
                                        repairs)}
