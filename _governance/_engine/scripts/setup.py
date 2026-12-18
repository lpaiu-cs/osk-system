"""osk 설치 명령 — 에이전트 프롬프트·마법사·수동 문서가 모두 이것을 부른다.

시스템 Python(3.11 이상)으로 vault의 `.venv`와 의존성을 갖춘 뒤 venv의 엔진
(`osk.setup`)에 넘긴다. 엔진은 의존성 없이는 import되지 않는다(Windows의 시간대 데이터
등). venv를 만들고 의존성을 설치하는 것은 `--apply`·`--interactive`일 때뿐이다 — 계획만
보는 호출은 아무것도 바꾸지 않는다. 고정 진입점인 .venv가 있으면 별도 환경에서 검증한다.
표준 출력은 엔진이 내는 JSON 하나다.

vault 루트에서:
    python _governance/_engine/scripts/setup.py                 계획을 본다
    python _governance/_engine/scripts/setup.py --apply         설치 계획을 바로 적용한다
    python _governance/_engine/scripts/setup.py --edition developer --apply   이 기기에서 새 대화의 검토 평가를 켠다
    python _governance/_engine/scripts/setup.py --harness HOST --hooks-only --apply   누락된 훅만 바로 더한다
    python _governance/_engine/scripts/setup.py --interactive   단말에서 확인받아 적용한다
    python _governance/_engine/scripts/setup.py --uninstall --apply   해제 계획을 확인한 뒤 한 번 더
    python _governance/_engine/scripts/setup.py doctor          연결을 점검한다(읽기만)
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from osk import env_boot, update_env, update_state
from osk.vault import Vault


def vault_root() -> Path:
    """엔진(`osk.vault.default_root`)과 같은 규칙 — 환경이 vault를 가리키면 그것, 아니면 이 파일의 자리.
    엔진은 의존성 없이는 import되지 않으므로 여기서 따로 정한다."""
    return Path(os.environ.get("OSK_VAULT_ROOT") or ENGINE.parents[1])


def venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main() -> int:
    if sys.version_info < (3, 11):
        sys.exit("osk requires Python 3.11 or later — rerun this script with a compatible interpreter")
    args = sys.argv[1:]
    root = vault_root()
    py = venv_python(root)
    vault = Vault.open(root)
    local = ENGINE == vault.root / update_env.ENGINE
    hooks_only = "--hooks-only" in args
    doctor = args[:1] == ["doctor"]
    allow_legacy = hooks_only or doctor or "--uninstall" in args
    usable = update_env.compatible(vault, allow_legacy=allow_legacy) if local else update_env.ready(py)
    if not py.is_file() or not usable:
        if hooks_only or doctor or not {"--apply", "--interactive"} & set(args):
            state = "incomplete" if py.is_file() else "missing"
            out = {"ok": False, "venv": str(root / ".venv"), "state": state,
                   "next": ("Repair the vault's .venv before adding hooks. Run regular setup separately."
                            if hooks_only else "Run with --apply to prepare .venv and install immediately, "
                            "or --interactive to review the setup plan in a terminal before applying it.")}
            sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            return 1 if hooks_only else 0
        print("osk: preparing and checking a fresh environment", file=sys.stderr)
        try:
            if not py.is_file():
                py = update_env.initialize(vault, ENGINE)
            elif local:
                py = update_env.repair(vault)
            else:
                sys.exit("Run setup from the installed vault to repair its environment.")
        except (OSError, ValueError, update_state.UpdateError) as exc:
            sys.exit(f"OSK could not prepare a fresh environment: {exc}")
    elif local:
        py = env_boot.selected(vault.root)
    env = {**os.environ, "OSK_VAULT_ROOT": str(root), "PYTHONPATH": str(ENGINE), "PYTHONUTF8": "1"}
    module = ["osk.cli", "doctor", *args[1:]] if doctor else ["osk.setup", *args]
    return subprocess.run([str(py), "-m", *module], env=env, cwd=str(root)).returncode


if __name__ == "__main__":
    sys.exit(main())
