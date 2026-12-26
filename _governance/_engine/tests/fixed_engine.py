"""시험이 도는 동안 엔진은 바뀌지 않는다 — 쓸 때마다 엔진 전체를 다시 해시하지 않고, 뜰 때 잰 판을 디스크의 판으로 쓴다.

엔진은 쓰기 잠금을 잡을 때마다 제 `.py`를 모두 읽어 낡았는지 본다(`osk.epoch`). 노드를 많이 쓰는 수트에서는 그것이
시간의 20~40%였다(2026-12-26). 관문은 그대로 선다: 적재판을 위조하거나 다른 엔진을 가리키는 시험은 전처럼 판정받는다.

엔진의 자리를 `sys.path`에 넣은 뒤에 들인다. `python -c`로 도는 시험은 그 머리말(`BOOT`)이 같은 일을 한다."""
from osk import epoch

_engine, _revision, _measure = epoch.ENGINE_ROOT, epoch.loaded(), epoch._measure
epoch._measure = lambda: _revision if epoch.ENGINE_ROOT == _engine else _measure()
