"""이 시험과 그 자식의 임시 자리를 빈 폴더 하나로 옮기고 끝날 때 지운다 — 시험 파일의 맨 앞에서 들인다.

git이 아닌 시험 저장소의 잠금과 기록은 임시 폴더에 놓인다(`core.local_lock_path`). 그대로 두면 실행마다 쌓이고, 증류
기록은 그 폴더를 통째로 훑어 찾으므로 시험이 갈수록 느려진다. 정식 회귀는 `regression/support.py`가 같은 일을 한다."""
import atexit
import os
import shutil
import tempfile

if "OSK_TEST_TMP" not in os.environ:        # 자식은 부모의 자리를 함께 쓴다 — 다른 자리를 보면 상태를 못 나눈다
    _dir = tempfile.mkdtemp(prefix="osk-test-tmp-")
    os.environ["OSK_TEST_TMP"] = _dir
    for _name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[_name] = _dir
    tempfile.tempdir = _dir
    atexit.register(shutil.rmtree, _dir, ignore_errors=True)
