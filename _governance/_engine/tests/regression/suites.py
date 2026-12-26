"""회귀 수트의 한 갈래: 따로 도는 수트 — 격리 시험 모듈을 자식 프로세스로 돌린다.

러너(`tests/test_regression.py`)가 정해진 순서로 돌린다. 따로 돌리는 파일이 아니다.

샤드: `OSK_REGRESSION_SHARD=k/n`이면 러너는 전체를 서로 겹치지 않는 n몫으로 나눠 k번째만 돈다 —
CI가 한 기기의 수트를 러너 여럿에 나눠 돌린다. 나누는 단위는 프로세스 안 시험(`IN_PROCESS`)과 거기서 뗀
갈래(`LANES`), 그리고 격리 수트 하나하나다. 전 셀(`OSK_MATRIX=full`) 업그레이드 행렬만은 한 단위가
아니라 몫(`matrix_split`)이 저마다 단위이고, 샤드는 받은 몫의 칸을 `OSK_MATRIX_SHARD`로 한 번에 돈다.
값이 없으면 지금처럼 전부 돈다.

범위: `OSK_REGRESSION_SCOPE=system`이면 OS에 따라 달라질 수 있는 것만 돈다 — `PORTABLE`을 건너뛰고, 업그레이드 행렬은
출발판과 폴더 형식을 한 번씩만 거친다. CI의 Windows와 macOS가 쓴다. Ubuntu와 개발 기기는 전부 돈다."""
from __future__ import annotations
import contextlib, hashlib, math, os, subprocess, sys, tempfile, time
from pathlib import Path
from unittest import mock

from regression.support import check, ENGINE, FAIL, PASS, RUN_TMP, SKIP, skip


SUITE_SKIP = 77     # 격리 수트가 "환경 때문에 돌지 못했다"를 알리는 종료 코드
IN_PROCESS = "프로세스 안 시험"
MATRIX = "test_upgrade_matrix.py"
ADVERSARIAL = "test_adversarial.py"
# 전 셀 행렬의 몫 하나에 드는 칸의 수. 행렬은 이만큼을 한꺼번에 돌고(`OSK_MATRIX_JOBS`의 기본값), 칸 하나를 혼자 돌 때나
# 여럿을 함께 돌 때나 걸리는 시간이 비슷하다. 더 잘게 나누면 러너만 더 쓰고 빨라지지 않는다.
MATRIX_CELLS_AT_ONCE = 4

# 프로세스 안 시험에서 떼어 따로 배분하는 갈래(시험 모듈 → 단위 이름). 프로세스 안 시험은 mini-vault 하나를
# 차례로 쓰므로 아무 갈래나 뗄 수는 없다. 여기 셋은 무겁고(합쳐 프로세스 안 시험의 70%), 새 mini-vault에서
# 혼자 돌아도 같은 검사를 같은 결과로 낸다: `sync`는 mini-vault를 쓰지 않고, 나머지 둘과 남은 시험은 일곱
# 조합을 모두 돌려 검사 이름과 결과가 전체 실행과 같음을 봤다(2026-12-03). 한 샤드에 함께 놓인 갈래는
# 러너의 원래 순서로 돌고, 샤드가 없으면 전부 제자리에서 돈다.
LANES = {
    "regression.sync": IN_PROCESS + ": 동기화",
    "regression.release_update": IN_PROCESS + ": 릴리스와 갱신",
    "regression.publish": IN_PROCESS + ": 발행",
}


# OS가 달라도 결과가 같은 수트. 노드·대장·대기열의 판정만 보거나, 소스만 읽거나, ubuntu-latest에서만 도는 발행 단계를
# 본다. 프로세스를 띄우고 멈추거나 잠금·경로·git을 다루는 시험은 넣지 않는다 — 그런 경우가 섞이면 그것만 다른 파일로
# 뗀다(`test_growth_workers.py`).
PORTABLE = ("test_growth.py", "test_organization.py", "test_distillation.py", "test_person_synthesis.py",
            "test_review_cadence.py", "test_architecture.py", "test_release_workflow.py")


def system_only():
    """OS에 따라 달라질 수 있는 것만 도는 실행인가."""
    return os.environ.get("OSK_REGRESSION_SCOPE") == "system"


def lane(fn):
    """프로세스 안 시험 함수가 속한 배분 단위."""
    return LANES.get(fn.__module__, IN_PROCESS)


# 샤드 배분의 무게 — 단위마다 (Windows, macOS, Linux)에서 걸린 초다. GitHub 러너(Python 3.11)에서 전체를 두 번 돈
# 평균이고(2026-12-26), 러너가 끝에 적는 "단위별 소요(초)" 줄로 다시 잰다. CI가 Ubuntu에서만 도는 수트의 Windows·macOS
# 값은 그 전의 실측에서 어림한 것으로, 로컬에서 나눠 돌릴 때만 쓴다. 기기마다 따로 두는 까닭: 같은 단위가 기기에
# 따라 몇 배씩 다르다(`test_sync_network.py`는 Linux 10초·Windows 122초). 어림이어도 된다 — 표에 없는 수트는 이름의
# 해시로 샤드를 정하므로 모든 수트는 어느 무게에서든 정확히 한 샤드에서 돈다. 틀린 무게는 샤드의 균형만
# 흐트러뜨린다. 같은 러너도 실행마다 ±30%쯤 흔들린다.
SECONDS = {
    "test_growth.py": (200, 120, 62), "test_sync_network.py": (122, 54, 10), MATRIX: (90, 55, 85),
    "test_harness.py": (82, 48, 42), IN_PROCESS: (81, 42, 38), "test_integration.py": (65, 31, 20),
    "test_setup.py": (65, 27, 22), LANES["regression.publish"]: (64, 39, 28),
    LANES["regression.release_update"]: (62, 28, 22), ADVERSARIAL: (58, 26, 15),
    "test_release_workflow.py": (57, 33, 18), "test_sync_hub.py": (54, 20, 4), "test_mcp_proxy.py": (40, 44, 42),
    "test_growth_workers.py": (39, 18, 21), "test_response_growth.py": (38, 22, 26),
    LANES["regression.sync"]: (38, 19, 4), "test_update_notice.py": (31, 56, 13), "test_cp949.py": (30, 1, 1),
    "test_organization.py": (26, 11, 10), "test_distillation.py": (23, 10, 10), "test_growth_daily.py": (20, 12, 8),
    "test_opencode.py": (20, 10, 14), "test_update_review.py": (18, 9, 7), "test_growth_status.py": (12, 8, 6),
    "test_hub_and_cluster_moves.py": (11, 4, 4), "test_update_env.py": (10, 7, 4), "test_node_rename.py": (9, 6, 4),
    "test_sync_reload.py": (8, 6, 5), "test_migration_ledger.py": (8, 4, 5), "test_person_synthesis.py": (8, 4, 2),
    "test_codex_forks.py": (8, 2, 2), "test_services.py": (8, 2, 2), "test_search_lexical.py": (7, 4, 3),
    "test_retrieval.py": (6, 4, 4), "test_integration_recovery.py": (6, 3, 2), "test_review_cadence.py": (6, 1, 1),
    "test_architecture.py": (5, 6, 4), "test_space_layout.py": (4, 4, 2), "test_surface_ergonomics.py": (4, 2, 2),
    "test_node_delete.py": (3, 2, 1), "test_mcp_process.py": (2, 2, 1), "test_raw_view.py": (2, 2, 2),
    "test_hidden_raw.py": (2, 1, 1), "test_recall_shadow.py": (1, 1, 1), "test_surface_snapshot.py": (1, 1, 1),
    "test_task_baseline.py": (1, 1, 1), "test_transcript_fixtures.py": (1, 1, 1), "test_turn_replay.py": (1, 1, 1),
    "test_vault.py": (1, 1, 1),
}
# 전 셀 행렬의 몫 하나 — 마이너·패치의 칸(Ubuntu 넷, 나머지 둘)을 한꺼번에 돈 시간이다
MATRIX_PART_SECONDS = (90.0, 55.0, 85.0)
COLUMN = {"win32": 0, "darwin": 1}.get(sys.platform, 2)


def parse_shard(spec):
    """`k/n` → (k, n). 빈 값은 None(나누지 않는다). 잘못된 값은 엉뚱한 몫을 돌지 않게 거기서 멈춘다."""
    if not spec:
        return None
    k, _, n = spec.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise SystemExit(f"OSK_REGRESSION_SHARD는 1 <= k <= n인 k/n이어야 한다: {spec!r}")
    return int(k), int(n)


SHARD = parse_shard(os.environ.get("OSK_REGRESSION_SHARD"))


def matrix_split():
    """전 셀 행렬을 나누는 몫의 수와 몫 하나의 무게. 몫마다 한꺼번에 돌 칸을 채우므로 빈 몫이 없고, 몫을 받은
    샤드는 반드시 칸을 돈다. 마이너·패치는 몫이 하나고, 칸이 많은 메이저 첫 판만 여러 샤드로 나뉜다."""
    import test_upgrade_matrix      # 칸의 표와 칸을 고르는 규칙 — 엔진을 읽지 않는 모듈이다
    try:
        cells = len(test_upgrade_matrix.selected_cells())
    except SystemExit:
        cells = 0       # 잘못 고른 칸은 수트가 스스로 거부한다 — 한 샤드가 통째로 받아 그 실패를 남긴다
    return max(1, math.ceil(cells / MATRIX_CELLS_AT_ONCE)), MATRIX_PART_SECONDS[COLUMN]


def matrix_part(j, parts):
    """전 셀 행렬을 `parts`몫으로 나눈 것의 j번째 몫을 가리키는 단위 이름."""
    return f"{MATRIX} {j}/{parts}"


def weights():
    """배분할 단위와 이 기기에서의 무게. 전 셀 행렬은 한 단위 대신 몫 하나하나가 단위다."""
    table = {unit: seconds[COLUMN] for unit, seconds in SECONDS.items()
             if not (unit in PORTABLE and system_only())}
    if not os.environ.get("OSK_ADVERSARIAL_SEED"):
        del table[ADVERSARIAL]
    if os.environ.get("OSK_MATRIX") == "full":
        del table[MATRIX]
        parts, seconds = matrix_split()
        table.update({matrix_part(j, parts): seconds for j in range(1, parts + 1)})
    return table


def shard_of(unit, n):
    """단위가 도는 샤드(1..n). 무게표의 단위는 무거운 것부터 가장 가벼운 샤드에 놓고(LPT),
    표에 없는 단위는 이름의 해시로 놓는다. 어느 쪽이든 샤드 번호와 무관한 결정적 배정이다."""
    table = weights()
    if unit not in table:
        return int(hashlib.sha256(unit.encode("utf-8")).hexdigest(), 16) % n + 1
    load = [0.0] * n
    for u in sorted(table, key=lambda u: (-table[u], u)):
        i = min(range(n), key=lambda i: (load[i], i))
        if u == unit:
            return i + 1
        load[i] += table[u]


def runs_here(unit, shard=None):
    """이 실행이 그 단위를 도는가 — 샤드도 범위도 없으면 늘 돈다."""
    if unit in PORTABLE and system_only():
        return False
    shard = shard or SHARD
    return shard is None or shard_of(unit, shard[1]) == shard[0]


def matrix_parts(shard=None):
    """이 샤드가 도는 전 셀 행렬의 몫 — `OSK_MATRIX_SHARD`에 넘길 `j,…/m`. 받은 몫이 없으면 None이고,
    그 샤드는 행렬을 돌지 않는다."""
    parts, _ = matrix_split()
    mine = [str(j) for j in range(1, parts + 1) if runs_here(matrix_part(j, parts), shard)]
    return ",".join(mine) + f"/{parts}" if mine else None


TOOK = {}   # 이 실행에서 실제로 돈 단위와 걸린 초 — 러너의 끝 점검과 요약이 읽는다
CAPTURE_TMP = RUN_TMP / "capture"


def took(unit, seconds):
    TOOK[unit] = TOOK.get(unit, 0.0) + seconds


def _suite(label, name, timeout=180, *, required=False, parts=None, args=()):
    """격리 수트 하나를 돌려 한 줄로 판정하고 그 출력을 돌려준다. 시간 초과·기동 실패도 그 수트의
    FAIL로 남긴다 — 예외가 러너로 새면 뒤의 수트가 조용히 실행되지 않는다.
    종료 코드 77은 SKIP이다. 필수 수트면 실행되지 않은 것도 FAIL이다.
    샤드에서는 제 몫의 수트만 돈다. `parts`는 몫으로 나눠 도는 수트가 받은 몫이다(환경 변수 이름과 값) —
    부르는 쪽이 이 샤드의 몫을 이미 골랐다."""
    env = None
    if parts:
        env = {**os.environ, parts[0]: parts[1]}
    elif not runs_here(name):
        return
    began = time.monotonic()
    try:
        if name == "test_integration.py":
            # 포착 기록은 부모가 끝 점검에서 확인한 뒤 지운다. private_tmp가 자식 종료 때
            # 먼저 지우지 않도록 이 수트만 쓸 빈 폴더를 부모가 맡는다.
            CAPTURE_TMP.mkdir(exist_ok=True)
            env = {**os.environ, **dict.fromkeys(("TMPDIR", "TEMP", "TMP", "OSK_TEST_TMP"), str(CAPTURE_TMP))}
        proc = subprocess.run([sys.executable, "-B", str(ENGINE / "tests" / name), *args],
                              capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, env=env)
    except Exception as e:
        out = (getattr(e, "stdout", None) or b"") + (getattr(e, "stderr", None) or b"")
        check(label, False, f"{e!r}\n" + out.decode("utf-8", errors="replace")[-6000:])
        return
    finally:
        took(name, time.monotonic() - began)
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    if proc.returncode == SUITE_SKIP and not required:
        skip(label, (out.strip().splitlines() or [""])[-1])
    else:
        check(label, proc.returncode == 0, out[-6000:])
    return out


def test_sync_network_subprocess():
    # Windows 개발 기기에서 혼자 돌아도 175초가 걸린다 — 180초 제한에서는 다른 일이 함께 돌면 넘는다
    # (2026-11-16에 전체 회귀에서 두 번 넘었고, 따로 돌리면 통과했다).
    _suite("동기화 네트워크·적용 잠금·고정 SHA의 프로세스 경계", "test_sync_network.py",
           timeout=300 if os.name == "nt" else 180)
    _suite("Concurrent new notes and hub conflicts", "test_sync_hub.py")
    _suite("Sync worker replacement and release verification", "test_sync_reload.py")


def test_upgrade_matrix_subprocess():
    """구 릴리스가 만들고 쓴 vault를 그 릴리스 자신의 updater로 후보에 올린다
    (v3.20.1 사고의 경로). full을 요청했으면 이력 부재도 실패다.

    메이저 첫 판은 직전 메이저 전수, 그 밖의 발행은 대표 경로를 검사한다."""
    full = os.environ.get("OSK_MATRIX") == "full"
    parts = None
    if full and SHARD:
        # 샤드에서 전 셀은 몫으로 나눠 돈다.
        parts = matrix_parts()
        if not parts:
            return
    _suite("업그레이드 경로 행렬(구 릴리스 vault → 자기 updater → 후보)",
           MATRIX, timeout=2400, required=full, parts=("OSK_MATRIX_SHARD", parts) if parts else None)


def test_adversarial_subprocess():
    """적대적 하네스 — seed를 준 실행(`OSK_ADVERSARIAL_SEED`), 곧 CI에서만 함께 돈다. 죽이는 시점이 seed마다 달라
    알려진 결함을 고정하는 로컬 정식 회귀에는 들지 않는다. 통과해도 출력을 남긴다 — 시점을 얼마나 놓치는지가 거기 있다."""
    seed = os.environ.get("OSK_ADVERSARIAL_SEED")
    if seed and (out := _suite("적대적 하네스", ADVERSARIAL, timeout=600, args=("--seed", seed))):
        print(out)


def test_release_workflow_subprocess():
    _suite("정식 발행은 검증한 SHA를 태그로 공개한다", "test_release_workflow.py")


def test_architecture_subprocess():
    """구조 규범(public-docs/CODE-STANDARD.md)의 실측이 기준선과 같다 — 위반이 늘어도, 줄이고 기준선을 낮추지
    않아도 실패다. 엔진을 import하지 않는 `ast` 시험이라 엔진이 깨져 있어도 돈다."""
    _suite("구조 규범의 실측이 기준선과 같다", "test_architecture.py")


def test_surface_snapshot_subprocess():
    """MCP 도구의 설명·스키마와 `osk` CLI의 명령·옵션이 기록(`surface_snapshot.json`)과 전문으로 같다.
    구조 개편이 표면을 건드리지 않았음을 본다 — 일부러 바꾸는 PR은 기록을 함께 고친다."""
    _suite("표면 고정: MCP 도구와 CLI가 기록과 같다", "test_surface_snapshot.py")


def test_vault_subprocess():
    """저장소는 값이다(public-docs/CODE-STANDARD.md 4항) — 한 프로세스에서 임시 저장소 둘을 열어 폴더 이름과 대장
    자리가 서로 섞이지 않음을 본다. `osk.core`를 거치지 않는다."""
    _suite("저장소 값: 한 프로세스에서 연 임시 저장소 둘이 섞이지 않는다", "test_vault.py")


GROWTH_SUITES = ("test_distillation.py", "test_node_rename.py", "test_node_delete.py", "test_surface_ergonomics.py", "test_hub_and_cluster_moves.py", "test_integration.py", "test_codex_forks.py", "test_integration_recovery.py", "test_growth.py", "test_growth_workers.py", "test_person_synthesis.py", "test_growth_daily.py", "test_growth_status.py", "test_response_growth.py", "test_retrieval.py", "test_search_lexical.py", "test_organization.py", "test_hidden_raw.py", "test_migration_ledger.py", "test_raw_view.py", "test_space_layout.py", "test_update_review.py", "test_update_notice.py", "test_update_env.py", "test_mcp_process.py", "test_mcp_proxy.py", "test_harness.py", "test_opencode.py", "test_cp949.py", "test_transcript_fixtures.py", "test_turn_replay.py", "test_recall_shadow.py", "test_review_cadence.py", "test_task_baseline.py", "test_setup.py", "test_services.py")


def test_growth_loop_subprocesses():
    # The 72-case capture suite exceeds 180s on hosted Windows runners
    # while still progressing. Keep a finite budget for its durable I/O.
    # The 67-case distillation child took 137s on Windows. Let its 240s timeout fire first.
    # The growth suite starts a process per case. The v7.0.1 release took 198s on Windows and 91s on
    # macOS for 111 cases; the 152 cases of v7.1.0 take 1.5 times that, and a runner varies by 30%.
    slow_windows = {"test_integration.py": 300, "test_distillation.py": 300, "test_growth.py": 600,
                    "test_growth_workers.py": 300}
    slow = {"test_growth.py": 300}
    for name in GROWTH_SUITES:
        timeout = (slow_windows if os.name == "nt" else slow).get(name, 180)
        _suite(f"성장 경로 격리 수트: {name}", name, timeout=timeout)


@contextlib.contextmanager
def _unsharded():
    """아래 메타 시험은 샤드와 범위와 무관하게 전 수트를 흉내 낸다 — 그 호출은 이 실행의 몫(`TOOK`)에 세지 않는다."""
    with (mock.patch.multiple(sys.modules[__name__], SHARD=None, TOOK={}),
          mock.patch.dict(os.environ, OSK_REGRESSION_SCOPE="")):
        yield


def test_suite_timeout_is_isolated():
    """한 격리 수트의 시간 초과는 그 수트의 FAIL이고, 뒤의 수트는 계속 돈다."""
    first, rest = GROWTH_SUITES[0], GROWTH_SUITES[1:]

    def run(cmd, **kw):
        if cmd[-1].endswith(first):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"), output=b"partial")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    n_pass, n_fail = len(PASS), len(FAIL)
    error = None
    with mock.patch("subprocess.run", side_effect=run), _unsharded():
        try:
            test_growth_loop_subprocesses()
        except Exception as e:
            error = e
    passed, failed = PASS[n_pass:], FAIL[n_fail:]
    del PASS[n_pass:], FAIL[n_fail:]
    check("수트 시간 초과가 러너 밖으로 새지 않는다", error is None, repr(error))
    check("시간 초과는 그 수트 이름의 FAIL 한 줄",
          len(failed) == 1 and first in failed[0] and "partial" in failed[0], failed)
    check("뒤의 수트는 전부 계속 실행된다",
          [x.rsplit(": ", 1)[-1] for x in passed] == list(rest), passed)


def test_suite_skip_is_not_pass():
    """격리 수트의 종료 코드 77은 SKIP 한 줄이다 — 통과로도 실패로도 세지 않는다."""
    done = subprocess.CompletedProcess([], SUITE_SKIP, b"...\nSKIP: no release history\n", b"")
    counts = len(PASS), len(FAIL), len(SKIP)
    with mock.patch("subprocess.run", return_value=done), _unsharded():
        _suite("skip-probe", "test_upgrade_matrix.py", timeout=5)
    skipped = SKIP[counts[2]:]
    del SKIP[counts[2]:]
    check("종료 코드 77은 사유와 함께 SKIP으로만 남는다",
          (len(PASS), len(FAIL)) == counts[:2]
          and skipped == ["skip-probe — SKIP: no release history"], skipped)
    counts = len(PASS), len(FAIL), len(SKIP)
    full = mock.patch.dict(os.environ, {"OSK_MATRIX": "full"})
    with mock.patch("subprocess.run", return_value=done), full, _unsharded():
        test_upgrade_matrix_subprocess()
    failed = FAIL[counts[1]:]
    del FAIL[counts[1]:]
    check("full 행렬이 실행되지 않으면 SKIP이 아니라 실패다",
          len(failed) == 1 and "no release history" in failed[0]
          and (len(PASS), len(SKIP)) == (counts[0], counts[2]), failed)


def test_shards_cover_every_suite_once():
    """샤드는 전체를 겹치지 않게 나눈다 — 어떤 n에서든 모든 단위(무게표에 없는 것까지)가 정확히 한 샤드에서
    돈다. 전 셀 행렬은 몫이 단위이고, 샤드들이 받은 몫의 칸을 모으면 돌 칸이 한 번씩이다 — 전 셀이든
    `OSK_MATRIX_CELLS`로 고른 몇 칸이든, 빈 몫을 받는 샤드는 없다."""
    import test_upgrade_matrix
    # A tagged HEAD can be older than the newest tag available in a complete checkout.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        repo = Path(td) / "source"
        test_upgrade_matrix._git("init", "-q", str(repo))
        (repo / "release.json").write_text('{"version":"v42.1.0"}', encoding="utf-8")
        test_upgrade_matrix._git("add", "release.json", cwd=repo)
        test_upgrade_matrix._git("commit", "-qm", "release", cwd=repo)
        test_upgrade_matrix._git("tag", "v42.1.0", cwd=repo)
        test_upgrade_matrix._git("tag", "v42.0.0", cwd=repo)
        test_upgrade_matrix._git("commit", "--allow-empty", "-qm", "later", cwd=repo)
        test_upgrade_matrix._git("tag", "v42.2.8", cwd=repo)
        test_upgrade_matrix._git("checkout", "-q", "--detach", "v42.1.0", cwd=repo)
        with (mock.patch.object(test_upgrade_matrix, "_source", return_value=str(repo)),
              mock.patch.dict(os.environ, OSK_MATRIX="full", OSK_MATRIX_CANDIDATE="", OSK_MATRIX_CELLS="",
                              OSK_REGRESSION_SCOPE="")):
            up = test_upgrade_matrix.Upstream(str(repo), Path(td))
            actual = test_upgrade_matrix.selected_cells(up.releases, up.head_candidate()[0])
            check("후보 생략: 태그가 붙은 HEAD에서 배분과 실행이 두 경로로 일치한다",
                  matrix_split()[0] == 1 and len(actual) == 2 and test_upgrade_matrix.selected_cells() == actual)
    rest = [IN_PROCESS, *LANES.values(), "test_sync_network.py", "test_sync_reload.py", "test_sync_hub.py", "test_release_workflow.py",
            "test_architecture.py", "test_surface_snapshot.py", "test_vault.py", *GROWTH_SUITES, ADVERSARIAL,
            "test_not_in_the_table.py"]
    # Use a fixed candidate and catalog even inside a release job for a different version.
    releases = test_upgrade_matrix.RELEASES
    with (mock.patch.object(test_upgrade_matrix, "release_catalog", return_value=releases),
          mock.patch.object(test_upgrade_matrix, "_source", return_value=None),
          mock.patch.dict(os.environ, OSK_MATRIX_CANDIDATE="v6.0.0", OSK_MATRIX_CELLS="", OSK_MATRIX="full",
                          OSK_REGRESSION_SCOPE="", OSK_ADVERSARIAL_SEED="1")):
        _check_upgrade_shards(test_upgrade_matrix, rest, releases)


def _check_upgrade_shards(test_upgrade_matrix, rest, releases):
    cells = sorted(test_upgrade_matrix.selected_cells())
    check("메이저 첫 판은 직전 메이저 정식판 전체와 두 형식만 검사한다",
          cells == sorted((tag, layout) for tag in releases if tag.startswith("v5.")
                          for layout in ("=", "00_")), cells)
    bad = {}
    # 이 실행에 `OSK_MATRIX_CELLS`가 있어도 아래는 제 값으로 본다 — 그 값은 몫의 수를 바꾼다.
    for matrix, picked, scope in (("", [], ""), ("full", [], ""), ("full", [], "system"), ("full", cells[:1], ""),
                                  ("full", cells[:3], ""), ("full", cells[:25], "")):
        chosen = ",".join("/".join(c) for c in picked)
        with mock.patch.dict(os.environ, {"OSK_MATRIX": matrix, "OSK_MATRIX_CELLS": chosen,
                                          "OSK_REGRESSION_SCOPE": scope}):
            parts = matrix_split()[0] if matrix else 0
            units = rest + ([matrix_part(j, parts) for j in range(1, parts + 1)] if matrix else [MATRIX])
            for n in range(1, 13):
                for u in units:
                    homes = [k for k in range(1, n + 1) if runs_here(u, (k, n))]
                    if len(homes) != (0 if scope and u in PORTABLE else 1):
                        bad[(matrix, chosen, scope, u, n)] = homes
                if matrix:
                    try:        # 빈 몫을 받은 샤드가 있으면 수트가 "holds none"으로 멈춘다
                        specs = [matrix_parts((k, n)) for k in range(1, n + 1)]
                        ran = [c for spec in specs if spec for c in test_upgrade_matrix.shard_cells(picked or cells, spec)]
                    except SystemExit as e:
                        ran = [str(e)]
                    if sorted(ran) != (picked or cells):
                        bad[(matrix, chosen, "cells", n)] = ran[:3]
    check("샤드: 모든 단위가 어느 n에서든 정확히 한 샤드에서 돈다. OS만 보는 실행은 `PORTABLE`만 뺀다", not bad, bad)
    check("범위: OS와 무관하다고 적은 수트는 실제 수트다", set(PORTABLE) <= set(rest), sorted(set(PORTABLE) - set(rest)))
    catalog = {tag: "" for tag in ("v5.6.0", "v6.0.0", "v6.9.0", "v6.10.0", "v6.10.1", "v7.0.0")}
    for candidate, sources in (("v6.10.1", ("v6.0.0", "v6.10.0")), ("v6.1.0", ("v6.0.0",))):
        picked = test_upgrade_matrix.selected_cells(catalog, candidate)
        check(f"{candidate}: 첫 판과 직전 정식판의 두 형식을 중복 없이 검사한다",
              picked == [(t, layout) for t in sources for layout in ("=", "00_")], picked)
        with mock.patch.dict(os.environ, OSK_REGRESSION_SCOPE="system"):
            picked = test_upgrade_matrix.selected_cells(catalog, candidate)
        check(f"{candidate}: OS만 보는 실행은 출발판과 형식을 한 번씩만 거친다",
              picked == [(sources[0], "="), (sources[-1], "00_")], picked)
    check("메이저 첫 판에서 최신으로 올릴 때 직전 메이저 데이터를 이어 받는다",
          test_upgrade_matrix.carried_release(catalog, "v6.0.0", "v6.10.1") == "v5.6.0"
          and test_upgrade_matrix.carried_release(catalog, "v6.10.0", "v6.10.1") is None)
    with mock.patch.dict(os.environ, {"OSK_MATRIX": "full", "OSK_MATRIX_CELLS": "v0.0.0/="}):
        handed = [matrix_parts((k, 3)) for k in (1, 2, 3)]
    check("샤드: 잘못 고른 칸은 한 샤드만 수트에 넘겨 그 거부를 남긴다",
          sorted(filter(None, handed)) == ["1/1"], handed)
    check("샤드: 무게표의 단위는 실제 격리 수트이거나 프로세스 안 시험이다",
          set(SECONDS) <= {*rest, MATRIX}, sorted(set(SECONDS) - {*rest, MATRIX}))
    check("샤드: 프로세스 안 시험에서 뗀 갈래는 러너가 읽은 시험 모듈이다",
          all(m in sys.modules for m in LANES), sorted(set(LANES) - set(sys.modules)))
    seen = []

    def run(cmd, **kw):
        seen.append((Path(cmd[-1]).name, (kw.get("env") or {}).get("OSK_MATRIX_SHARD")))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    n_pass = len(PASS)
    full = mock.patch.dict(os.environ, {"OSK_MATRIX": "full", "OSK_MATRIX_CELLS": ""})
    second = mock.patch.multiple(sys.modules[__name__], SHARD=(2, 3), TOOK={})
    with mock.patch("subprocess.run", side_effect=run), full, second:
        test_upgrade_matrix_subprocess()
        test_growth_loop_subprocesses()
        mine = [n for n in GROWTH_SUITES if shard_of(n, 3) == 2]
        parts, whole = matrix_parts(), matrix_split()[0]
    del PASS[n_pass:]
    check("샤드: 전 셀 행렬은 받은 몫(OSK_MATRIX_SHARD)만 돈다",
          seen[:1] == [(MATRIX, parts)] and parts and whole > 1 and parts.endswith(f"/{whole}"), seen[:1])
    check("샤드: 다른 격리 수트는 제 몫만 돌고 칸을 넘기지 않는다",
          seen[1:] == [(n, None) for n in mine] and mine, seen[1:])
    for spec in ("", "0/3", "4/3", "a/b", "1/"):
        try:
            got = parse_shard(spec)
        except SystemExit:
            got = "refused"
        check(f"샤드 지정 {spec!r}: 빈 값은 전부, 잘못된 값은 거부", got == (None if not spec else "refused"), got)
