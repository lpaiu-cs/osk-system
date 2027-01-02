"""Claude Code / Codex SessionStart 훅 — scope 기억·복구·정돈 주입.

등록(사용자 settings.json → hooks.SessionStart → command):
    <인스턴스>/.venv/Scripts/python.exe <인스턴스>/_governance/_engine/scripts/hooks/claude_session_start.py

stdin으로 하네스가 주는 JSON({cwd, session_id, source, …})을 받고, stdout의
hookSpecificOutput.additionalContext가 세션 문맥에 주입된다. 지시("CLAUDE.md에
쓰라")는 읽혀도 눈앞에 없으면 쓰이지 않는다는 것이 실측이라, 보여주는 일은
훅이 맡는다 — 보이지 않는 것은
통합되지 않는다.

프로젝트 키는 cwd가 속한 git 저장소의 **본 저장소 디렉터리 이름**이다. 워크트리
안에서도 본 저장소 이름으로 접힌다(`git-common-dir`의 부모) — 워크트리 이름은
세션마다 달라 키가 되지 못한다. 서브모듈·bare 저장소는 자기 이름을 받는다.
이름이 같은 **무관한** 저장소는 뿌리 커밋이 달라 파생 키(`<이름>-<뿌리 앞 8자>`)로
갈린다(`session_key`). 한 프로젝트는 여러 scope에 결속될 수 있고 그중 하나가 주된
scope다(시행령 §3 10항) — 훅은 결속된 scope 전부의 기억을 싣는다(주된 scope 먼저).
결속이 없거나 주된 scope가 없어도 `overview`로 착지를 확인하도록 안내한다. 아직 없는
착지를 훅이 대신 정하지 않는다.

**정돈도 같은 길로 싣는다**(Mechanism §9-3 1항). 세션이 곧 주기다 — 별도
스케줄러 없이, 결속이 선 세션이 시작되면 그 scope의 미처분 퇴출 항목 중 오래된
것부터 K개와 Workbench의 경유 노드를 함께 실어 첫 도구 호출에 처분을 함께
실으라고 지시한다. 벽이 아니다. 가장 오래된 항목이 N일을 넘으면 "밀렸다"를
**맨 앞**에 세운다(3항). 문안은 `osk.evictions`가 만든다 — 전용 세션의
프롬프트(`osk tidy prompt`)와 같은 말을 쓰기 위해서다.

자기 대화의 착지를 고정하고 완료 전사의 포착은 분리 작업자에게 넘기며, durable 검토
대기를 이어받는다. 재개는 카운터·대기를 지우지 않는다. 어떤 실패도 세션 시작을 막지 않지만 진단은 싣는다.

**보이는 만큼만 싣는다.** 호스트는 훅 문맥을 자른다(Claude Code는 1만 자를 넘으면 앞
2KB만, Kiro는 3천 자). 잘리면 뒤쪽 블록의 지시가 통째로 사라지므로, 호스트 예산 안에
블록 단위로 조립하고 넘치는 블록은 건수와 읽는 곳의 한 줄로 접는다(`osk.hook_text`).
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2]        # …/_governance/_engine
sys.path.insert(0, str(ENGINE))

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# osk의 훅 사건 → 두 A 호스트의 사건 이름. 엔진을 들이지 못한 진단에만 쓴다.
_EVENTS = {"start": "SessionStart", "input": "UserPromptSubmit", "stop": "Stop"}
# 이 호출을 부른 호스트와 무엇을 냈는지 — 아무것도 내지 않은 호출의 끝(`finish`)이 본다.
_OUT = {"host": None, "written": False}


def emit_raw(data: str) -> None:
    sys.stdout.buffer.write(data.encode("utf-8"))
    sys.stdout.buffer.flush()
    _OUT["written"] = True


def finish() -> None:
    """아무것도 내지 않은 호출의 끝 — JSON 결과만 받는 호스트(Antigravity)에는 빈 객체를 낸다."""
    host = _OUT["host"]
    if not _OUT["written"] and host is not None and host.silence:
        emit_raw(host.silence)


def worker_silence() -> None:
    """OSK_GROWTH_WORKER=1 조기 종료 시 Antigravity(JSON 계약) 호출에만 `{}`를 낸다."""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else None
    except (OSError, ValueError):
        return
    if isinstance(data, dict) and "conversationId" in data:
        emit_raw("{}")


def normalize(env: dict) -> dict:
    """호스트마다 다른 훅 입력을 공통 키로(`osk.harness.normalize`) — 실패하면 그대로 둔다."""
    try:
        from osk import harness
        return harness.normalize(env)
    except Exception:
        return env


def emit_context(event: str, text: str, system_message: str = "", host=None) -> bool:
    """문맥 주입 — `event`는 osk의 사건(`start`·`input`)이고 형식은 호스트 어댑터가
    정한다(`osk.harness`). 호스트를 모르면 두 A 호스트가 함께 받는 JSON 계약으로 낸다
    — `[osk …]` 평문은 Codex에서 JSON으로 오인된다. `system_message`는 모델 문맥이
    아니라 **사용자 화면**에 경고로 뜬다(최상위 `systemMessage`).

    엔진을 들이지 못해도 진단은 나가야 하므로, 그때는 같은 계약을 여기서 쓴다.
    평문을 그대로 받는 호스트(Kiro)의 어댑터는 문자열을 돌려준다."""
    try:
        from osk import harness
        output = (host or harness.FALLBACK).hook_output(event, text, system_message)
    except Exception:
        output = {"hookSpecificOutput": {"hookEventName": _EVENTS[event], "additionalContext": text}}
        if system_message:
            output["systemMessage"] = system_message
    emit_raw(output if isinstance(output, str) else json.dumps(output, ensure_ascii=False))
    return bool(system_message and isinstance(output, dict) and output.get("systemMessage") == system_message)


def open_vault():
    """이 훅이 맡은 저장소 — 엔진을 여기서 처음 읽는다. 열지 못하면(엔진이 깨졌거나 같은 공간의 폴더가
    둘이다) 예외가 호출자의 진단으로 나간다."""
    from osk.vault import Vault
    return Vault.open()


def skip_hook(env: dict) -> bool:
    """비대화형 실행과 하위 에이전트는 실행 기록과 대화 상태를 남기기 전에 거른다."""
    try:
        from osk import harness
        host = harness.host_of(env) if isinstance(env, dict) else None
        _OUT["host"] = host
        if host is None:
            return False
        sid = harness.session_id(env)
        return bool(sid and host.skip_hook(env.get("transcript_path"), sid))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def note_run(vault, event: str, env: dict | None, key: str | None):
    """이 기기에서 이 훅이 불렸다는 기록(`osk.harness.runs`) — `doctor`가 등록과 대조한다.
    훅을 부른 호스트를 돌려준다(출력 형식). 판별·기록 실패는 훅을 막지 않는다. 입력을 읽지 못한 호출은
    아직 저장소를 열지 않았으므로 `vault` 없이(None) 부르고, 여기서 연다 — 열지 못해도 마찬가지다."""
    host = None
    try:
        from osk import harness
        from osk.harness import runs
        host = harness.host_of(env) if isinstance(env, dict) else None
        _OUT["host"] = host
        runs.record_run(vault or open_vault(), host.name if host else None, event, key)
    except Exception:
        pass
    return host


def first_call(vault, event: str, env: dict, host) -> bool:
    """같은 사건이 두 자리에 등록돼 두 번 불렸으면 두 번째 호출은 거짓이다 — 호출자는
    아무것도 내지 않고 끝낸다(`osk.harness.runs.first_call`). 판정 실패는 호출을 막지 않는다."""
    try:
        from osk.harness import runs
        return runs.first_call(vault, host.name if host else None, event, env)
    except Exception:
        return True


# git 한 번의 제한 — 훅 제한(설치 30초, 손으로 등록한 기기 10초)보다 짧아야 git이 멈췄을 때
# 훅이 먼저 끊기지 않는다(#192).
GIT_TIMEOUT = 4
# 작업 폴더의 저장소 판정(`_checkout`)은 git을 두세 번 띄워 부하에서 턴마다 2초 안팎이었다(#192).
# 판정은 거의 바뀌지 않으므로 폴더별로 이만큼 다시 쓴다(`_checkout_cached`).
CHECKOUT_TTL = 3600
_SLOW = []    # 시간을 넘긴 git 호출 — 그 판정은 캐시하지 않는다


def _git(cwd: str, *args: str, input: str | None = None) -> str | None:
    """git의 표준 출력. 실패(비영 종료·시간 초과)는 None — 빈 출력과 구별한다. git은 기기의 코드페이지와
    무관하게 경로를 UTF-8로 낸다. UTF-8이 아닌 경로는 `UnicodeDecodeError`다 — 글자를 바꿔 읽으면 실제로 있는
    다른 저장소를 가리켜 그 저장소의 동일성 캐시를 섞는다."""
    io = {"input": input.encode()} if input is not None else {"stdin": subprocess.DEVNULL}
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, timeout=GIT_TIMEOUT,
                           creationflags=_NO_WINDOW, **io)
    except subprocess.TimeoutExpired:
        _SLOW.append(args[0])
        return None
    return r.stdout.decode("utf-8").strip() if r.returncode == 0 else None


def _shas(path: Path) -> list[str]:
    """캐시의 해시 목록. 읽을 수 없거나 쓰다 끊겼으면 빈 목록이다 — 끊긴 캐시는
    남의 동일성이 되므로 다시 잰다."""
    try:
        got = path.read_text(encoding="ascii").split()
    except (OSError, UnicodeError):
        return []
    return got if all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", x) for x in got) else []


def _checkout(cwd: str, *, read_only: bool = False) -> tuple[str, list[str] | None, Path | None]:
    """(저장소 이름, 저장소 동일성, 공통 디렉터리). 동일성은 저장소가 공유하는 이력 — 브랜치와
    원격 추적 브랜치 — 의 뿌리 커밋 합집합이다. 어느 브랜치를 체크아웃했는지와
    무관하고, 같은 저장소의 사본끼리는 기기가 달라도 겹치며, 네트워크가 필요 없다.
    기기에만 있는 stash·notes는 넣지 않는다. Git 밖·커밋 없는 저장소·얕은 사본은
    None이다(얕은 사본의 뿌리는 경계라 깊이에 따라 바뀐다).

    사본마다 공통 디렉터리에 뿌리와 이미 걸은 끝점을 캐시한다. 끝점이 바뀌면 새로
    온 커밋만 걸어 뿌리를 더하므로(뒤에 받은 orphan 브랜치 등), 훅이 매 턴 이력을
    다시 걷지 않는다. 뿌리는 더해지기만 한다."""
    try:
        out = (_git(cwd, "rev-parse", "--git-common-dir", "--is-shallow-repository")
               or "").splitlines()
        if len(out) != 2:
            return Path(cwd).name, None, None
        gd = Path(out[0])
        gd = (gd if gd.is_absolute() else Path(cwd) / gd).resolve()
        # `.git`(워크트리 포함)은 본 저장소 폴더, 서브모듈(`.git/modules/<이름>`)과
        # bare(`shop.git`)는 자기 이름이다 — `modules`·bare의 부모로 접히지 않게.
        name = gd.parent.name if gd.name.startswith(".") else gd.name.removesuffix(".git")
        if out[1] != "false":
            return name, None, gd
        cache, walked = gd / "osk-repo-identity", gd / "osk-repo-identity.tips"
        roots = _shas(cache)
        seen = _shas(walked) if roots else []      # 뿌리가 없으면 처음부터 다시 걷는다
        tips = _git(cwd, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/remotes")
        new = sorted(set((tips or "").split()) - set(seen))
        if tips is not None and new:
            # ponytail: 첫 계산은 이력 전체를 걷는다(초대형 저장소는 수 초) — 이후엔 새 커밋만.
            found = _git(cwd, "rev-list", "--max-parents=0", "--ignore-missing", "--stdin",
                         input="".join(f"{t}\n" for t in new) + "".join(f"^{s}\n" for s in seen))
            if found is not None:
                grown = sorted(set(roots) | set(found.split()))
                if read_only:
                    return name, grown or None, gd
                try:
                    if grown != roots:
                        cache.write_text("".join(f"{x}\n" for x in grown), encoding="ascii")
                    walked.write_text("".join(f"{x}\n" for x in sorted(set(tips.split()))),
                                      encoding="ascii")
                except OSError:
                    pass
                roots = grown
        return name, roots or None, gd
    except Exception:
        return Path(cwd).name, None, None


def _stamp(gd: Path | None) -> list | None:
    """저장소 동일성 캐시 파일의 (크기, 수정 시각) — 바뀌면 폴더별 판정도 다시 잰다."""
    try:
        st = (gd / "osk-repo-identity").stat()
        return [st.st_size, st.st_mtime_ns]
    except (OSError, TypeError):
        return None


def _dotgit(cwd: str) -> list | None:
    """작업 폴더에서 위로 가장 가까운 `.git` — 폴더면 경로만, 파일(워크트리·서브모듈)이면 그
    크기·시각까지. git을 띄우지 않고 저장소가 새로 생기거나 다른 것으로 바뀐 것을 알아챈다."""
    d = os.path.realpath(cwd)
    while True:
        p = os.path.join(d, ".git")
        if os.path.isdir(p):
            return [p]
        try:
            st = os.stat(p)
            return [p, st.st_size, st.st_mtime_ns]
        except OSError:
            pass
        if os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def _checkout_cached(vault, cwd: str, *, read_only: bool = False) -> tuple[str, list[str] | None]:
    """`_checkout`을 작업 폴더별로 CHECKOUT_TTL 동안 다시 쓴다(기기 로컬 `osk-checkouts.json`).
    다시 쓰는 판정은 둘이다 — 위로 `.git`이 없는 폴더(`.git`이 생기면 바뀐다)와, 가장 가까운
    `.git`과 저장소의 동일성 캐시가 그대로인 저장소. 미확정(커밋 없음·얕은 사본)은 다시 잰다
    — 첫 커밋 뒤에도 이름만 쓰면 같은 이름의 남의 결속을 받는다(#196 리뷰). git이 시간을
    넘기면 지난 판정이 있으면 그것을 쓰고, 그 판정은 캐시하지 않는다."""
    from osk import core
    path, folder, now = core.local_lock_path("osk-checkouts.json", vault.root), os.path.normcase(os.path.abspath(cwd)), time.time()
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        table = {}
    table = table if isinstance(table, dict) else {}
    hit = table.get(folder)
    if not (isinstance(hit, dict) and isinstance(hit.get("name"), str)
            and isinstance(hit.get("repo"), (list, type(None)))):
        hit = None
    gd = Path(hit["gd"]) if hit and isinstance(hit.get("gd"), str) else None
    dotgit = _dotgit(cwd)
    if (hit and 0 <= now - hit.get("at", 0) < CHECKOUT_TTL and hit.get("dotgit") == dotgit
            and (dotgit is None or hit["repo"] and hit.get("stamp") is not None
                 and _stamp(gd) == hit["stamp"])):
        return hit["name"], hit["repo"]
    slow = len(_SLOW)
    name, repo, gd = _checkout(cwd, read_only=read_only)
    if len(_SLOW) > slow:
        return (hit["name"], hit["repo"]) if hit else (name, repo)
    if read_only:
        return name, repo
    table = {k: v for k, v in table.items() if isinstance(v, dict) and 0 <= now - v.get("at", 0) < CHECKOUT_TTL}
    table[folder] = {"name": name, "repo": repo, "gd": str(gd) if gd else None, "stamp": _stamp(gd),
                     "dotgit": dotgit, "at": now}
    try:
        core.atomic_write(path, json.dumps(table, ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass        # 캐시를 못 적으면 다음 훅이 다시 잰다
    return name, repo


def session_key(vault, cwd: str | None, conversation: str = "", *, read_only: bool = False) -> str:
    """프로젝트 키를 정하는 **유일한** 자리 — 세 훅이 모두 이것을 부른다.

    이름만으로는 무관한 두 저장소가 한 키를 나눠 가지므로, Git 저장소는 결속의
    소유자와 뿌리가 다르면 파생 키를 받는다(`write.repo_session`)."""
    from osk import workspaces
    workspace = workspaces.enter(vault, cwd)
    if not cwd or (workspace or {}).get("no_project"):
        return workspaces.unbound_key(conversation)
    name, repo = _checkout_cached(vault, cwd, read_only=read_only)
    if not repo:
        return name
    try:
        from osk import write
        return write.repo_session(vault, name, repo, read_only=read_only)
    except Exception:
        return name


def hook_key(vault, env: dict, *, read_only: bool = False) -> str:
    from osk import conversation_state, harness, workspaces
    host = harness.host_of(env)
    sid = harness.session_id(env)
    if host and sid:
        # A resumed projectless chat must not claim the newly opened repository.
        path = conversation_state.state_path(vault, host.name, sid)
        pinned = conversation_state.load_state(vault, path, host.name, sid).get("session")
        if workspaces.unbound(pinned):
            return pinned
    conversation = f"{host.name if host else ''}/{sid or ''}"
    return session_key(vault, project_cwd(env), conversation, read_only=read_only)


def project_cwd(env: dict) -> str | None:
    """프로젝트 키를 정할 작업 폴더 — 훅의 작업 폴더가 대화를 시작한 폴더(전사의 첫 cwd)
    아래이고 가장 가까운 `.git`이 같으면 그 시작 폴더다. 같은 대화에서 같은 저장소(Git 밖이면
    Git 밖)의 하위 폴더로 옮긴 것은 같은 프로젝트다(#271). 그 아래의 다른 저장소·서브모듈로
    들어갔거나, 밖으로 나갔거나, 시작 폴더를 모르면(전사가 아직 없거나 cwd를 적지 않는 하네스)
    훅의 작업 폴더다."""
    # Antigravity runs the hook from its settings directory. Its adapter
    # deliberately leaves cwd empty when it cannot choose a single workspace.
    if "conversationId" in env:
        return env.get("cwd") or None
    cwd = env.get("cwd") or os.getcwd()
    try:
        from osk import harness, transcripts
        host, path = harness.host_of(env), env.get("transcript_path")
        start = (transcripts.workspace(path, host.name) or {}).get("cwd") if host and path else None
        if (start and Path(cwd).resolve().is_relative_to(Path(start).resolve())
                and (_dotgit(cwd) or [None])[0] == (_dotgit(start) or [None])[0]):
            return start
    except Exception:
        pass        # 시작 폴더를 못 읽으면 전처럼 훅의 작업 폴더다
    return cwd


def _memory_line(vault, st: dict, key: str, space: str | None = None) -> str:
    """전문 대신 싣는 한 줄 — 이 대화가 같은 해시의 전문을 이미 받았을 때(§9-2 5항의 뜻:
    전문은 호출자가 저장본을 모를 때 싣는다). 해시가 바뀌면 다시 전문이다. `space`는 주된
    scope 밖의 결속 scope일 때 준다 — 읽는 호출도 그 space를 함께 준다."""
    arg = json.dumps(key, ensure_ascii=False) + (f", space={json.dumps(space, ensure_ascii=False)}" if space else "")
    remaining = st["limit"] - st["chars"]
    if not st["chars"]:
        return (f"[osk scope memory — {vault.scope}/{st['scope']} · 0/{st['limit']} characters · "
                f"{st['limit']} free (empty)] Scope memory is still empty. To write the first scope brief "
                "(what the next session must know immediately: current state, active constraints, immediate "
                f"pitfalls), call `scope_memory(session={arg}, text=...)` (no `expect_hash` needed for the "
                "first write). Put durable facts, decisions, and history in Scope nodes first via search, "
                "update_node, or create_node.")
    tight = (f" Low free space ({remaining} free) is not a reason to skip — the {st['limit']}-character "
             "limit applies only to the final net length of one `edits` batch, so read the current copy, "
             "then remove superseded or already-preserved entries and add the new brief in the same `edits` call."
             if remaining < 250 else "")
    return (f"[osk scope memory — {vault.scope}/{st['scope']} · {st['chars']}/{st['limit']} characters · "
            f"{remaining} free · hash {st['hash'][:19]}…] The full text is unchanged from "
            "earlier in this conversation. Before editing the scope brief (what the next session must know "
            "immediately), read the current saved copy with `scope_memory(session="
            f"{arg})`.{tight} Review this conversation's raw record alongside the shared memory. To preserve "
            "lasting knowledge, first look for existing Scope nodes with search. Prefer updating those "
            "nodes. Complete the source references and hub links. If nothing is worth keeping, record why.")


def _memory_block(vault, scope_memory, key: str, st: dict | None = None, *, include_empty: bool = True) -> str:
    """scope 기억 전문 — 주된 scope가 비었으면 첫 쓰기 안내를 싣고, 보조 scope가 비었으면 빈 문자열."""
    st = st or scope_memory.read(vault, key)
    text = (st.get("text") or "").strip()
    if not text:
        if not include_empty:
            return ""
        return (
            f"[osk scope memory — {vault.scope}/{st['scope']} · 0/{st['limit']} characters · "
            f"{st['limit']} free (empty)]\nShared brief of what the next session must know immediately "
            "(current state, active constraints, immediate pitfalls; no uncommitted/unpushed git state "
            f"or in-progress runs; durable facts/decisions→Scope nodes).\n{st['session_note']}\n"
            "Scope memory is empty: preserve lasting knowledge in Scope nodes first via search, then "
            "write what belongs in the scope brief with `scope_memory(…, text=...)` (no `expect_hash` "
            "needed for the first write; use `edits` thereafter).")
    # 케이던스는 실행 방식별 안내가 맡는다. 이 공유 블록은 저장 경계와
    # `edits` 계약만 가르쳐 Stop 실행기에 user 턴 재촉을 겹쳐 싣지 않는다.
    #
    # 프로젝트 키도 싣는다. 도구의 `session`은 이 값이어야 하는데 훅만 알고
    # 호출자는 몰라서 매번 지어냈고, 그 결속은 append-only로 영구히 쌓였다.
    remaining = st["limit"] - st["chars"]
    tight_note = (
        f" Low free space ({remaining} free) is NOT a reason to skip updating scope memory: the "
        f"{st['limit']}-character limit applies only to the final net length after all items in one "
        "`edits` batch run, so remove superseded entries, completed status notes, or history already "
        "preserved in Scope nodes and insert the new brief together in the same `edits` call."
        if remaining < 250 else
        " When space is tight, remove superseded entries or history already preserved in Scope nodes "
        "in the same `edits` call."
    )
    return (
        f"[osk scope memory — {vault.scope}/{st['scope']} · {st['chars']}/{st['limit']} characters · "
        f"{remaining} free]\nThis scope brief is shared across all sessions and devices: "
        "keep only what the next session must know immediately (current state, active constraints, "
        "immediate pitfalls). Do not record session-specific state (no uncommitted/unpushed git state "
        f"or in-progress runs); put durable facts, decisions, and history in Scope nodes.\n{st['session_note']}\n"
        "Review this conversation alongside the current shared memory. To preserve lasting knowledge, first "
        "look for existing Scope nodes with search. Prefer updating those nodes. Complete the source "
        "references and hub links. Update scope memory only with what belongs in the scope brief for the "
        f"next session.{tight_note} If nothing is worth keeping, record why. To edit the scope brief, "
        "pass `[{old_text, new_text}, …]` in `edits` **with your next tool call**. Copy the anchors exactly "
        "from the full text below, including spaces and line breaks. The last line has no trailing newline. "
        "Anchored edits do not require a hash. Use `text` and the `hash` below only when replacing the full text.\n"
        f"hash: {st['hash']}\n---\n{text}")


def _bootstrap(vault, key: str, *, bound: bool, ident: tuple | None = None, workspace: dict | None = None,
               landing: str | None = None, bindings: dict | None = None) -> str:
    from osk import update_check, update_state, workspaces
    installed = update_check.current(vault)
    if not isinstance(installed, str) or not re.fullmatch(update_state.VERSION_RE, installed):
        installed = "Unknown"
    arg = json.dumps(key, ensure_ascii=False)
    workspace = workspaces.no_project() if workspaces.unbound(key) else (workspace or {})
    bindings = bindings or {}
    others = [s for s in bindings.get("scopes", []) if s != bindings.get("primary")]
    # `cite_round(conversation=…)` names this conversation by the pair below.
    conversation = (f" · conversation={json.dumps(ident[0] + '/' + ident[1], ensure_ascii=False)}"
                    if ident else "")
    if workspace.get("no_project"):
        landing_note = ("No project binding applies. Specify space for every write. "
                        "Omit session for create_node. For scope_memory use the session above and space.")
    elif bound:
        landing_note = "Use the scope memory below as the starting point for integration."
        if others:
            # 한 프로젝트가 여러 scope의 활동을 품는다(시행령 §3 10항) — 기본 착지는 주된 scope다
            landing_note += (f" This project's primary scope is {bindings['primary']}. It is also bound to "
                             f"{', '.join(others)}. For work in another scope, set the space argument of "
                             "create_node to that scope.")
    elif others:
        landing_note = (f"This project is bound to {', '.join(others)} but has no primary scope"
                        + (" (undetermined because the bindings conflict)" if bindings.get("undetermined") else "")
                        + (" — specify space every time you write a node. The scope assignment for this "
                           "project's own activity comes from either conversation review (primary_scope in "
                           "review) or the user (`routing primary`)."))
    else:
        landing_note = ("No scope binding yet. Do not guess the destination. Find the project in the "
                        "clusters returned by overview, then read scope_memory.")
    guide = vault.root / "public-docs" / "OPERATE-AGENT.md"     # 세션은 vault 밖 작업 폴더에서 돈다 — 절대 경로로
    return (f"[osk session start — session={arg}{conversation}]\n"
            f"Installed OSK version (from the update journal): {installed}\n"
            f"Call `overview(session={arg})` once before you write your first node in this session to check "
            "the clusters, the hub tree (`hub_tree`), open cases, and evidence recheck candidates. Place "
            "each new node in the deepest cluster in the hub tree that covers its topic (Bylaws §3(8)). For "
            f"questions about memory, start with `search(session={arg})`. Before creating a node, use "
            "search to find similar nodes on the same topic, including those in other scopes and Domain. "
            "Add a reference to any node whose claim you rely on. For simple lookups, skip overview and "
            "start with search. Before applying a rule or format or making a judgment, use read_node to "
            "check the body. The summary alone is insufficient. "
            + landing_note
            + (" This is a one-off working folder. OSK neither binds its project key nor uses any existing "
               "bindings for that key (Mechanism §6-2(6)). Omit session from write tool calls and specify "
               "space every time you write a node. That destination applies only to this conversation."
               if workspace.get("one_off") and not workspace.get("no_project") else "")
            + (f" The destination for this conversation is `{landing}`. Pass that path as space when writing."
               if landing and not bound else "")
            + (f" Working folder detection: {workspace['warning']}"
               if workspace.get("warning") and not workspace.get("no_project") else "")
            # 사용자는 개발자가 아닐 수 있다 — osk의 말은 풀어서, 운용 요청은 에이전트용 안내대로.
            + (" When speaking to the user, explain osk terms (scope, binding, cluster, hub, protected "
               f"region) in plain language. For “Check OSK” show only `doctor --apps` in the user's language. "
               f"Follow `{guide}` for OSK status, settings, sign-in, updates, checks, reports or removal."))


def _budget(env: dict, host=None) -> int | None:
    """그 호스트가 받는 훅 문맥의 글자 예산(`Adapter.hook_budget`)."""
    from osk import harness
    return (host or harness.host_of(env) or harness.FALLBACK).hook_budget


def _conversation(vault, st: dict, keep: int):
    """대화별 통합 대기 — 접히면 같은 지시를 CLI `integration prompt`의 text로 읽는다."""
    from osk import core
    from osk.hook_text import Block
    n = len(st.get("pending_refs") or [])
    command = core.cli_command(vault, "integration", "prompt", "--harness", st["harness"],
                               "--conversation", st["conversation_id"])
    return Block("conversation", st["text"], keep,
                 label=f"Rounds awaiting conversation review: {n} — review them this turn" if n else "Conversation review status",
                 pull=f"the text field returned by `{command}`")


def _organization(vault, jobs: list, keep: int, ident=None, *, startup: bool = False, shown_tree: str = ""):
    """조직 검토 블록. 이 대화가 같은 작업(key·snapshot·구간)의 전문을 이미 받았으면 한 줄로
    싣는다 — 같은 글이 9·15턴마다 쌓이지 않게(#275). 시작은 새 문맥이라 다시 전문을 싣는다."""
    from osk import core, organization, conversation_state
    from osk.hook_text import Block
    if not jobs:
        return Block("organization", "")
    j = jobs[0]
    label = (f"organization review for scope {j['scope']} ({j['coverage']['remaining']}/{j['coverage']['total']} "
             "segments remaining)")
    mark = organization.hook_mark(jobs)
    if ident and not startup and conversation_state.shown_before(vault, *ident, "organization", mark):
        command = core.cli_command(vault, "organization", "plan", "--scope", j["scope"])
        return Block("organization", f"[osk reference and organization review pending — {label}. The full "
                                     "text is unchanged since it appeared earlier in this conversation. Run `"
                                     f"{command}` to read it again.]", keep, label=label, pull="overview:organization")
    return Block("organization", organization.hook_prompt(vault, jobs, shown_tree), keep, label=label,
                 pull="overview:organization",
                 on_shown=(lambda: conversation_state.note_shown(vault, *ident, "organization", mark)) if ident else None)


def _organizes(vault) -> bool:
    """대화 안 검토가 조직 검토를 함께 맡는가 — fork와 같은 규칙으로(`growth._fork_scope`), 정기 실행이
    없을 때만. 정기 실행이 있으면 그쪽이 맡는다. 대화 검토와 같은 턴에 실으면 대화 검토에 밀려 판정
    없이 남는다. 대장을 읽지 못하면 지금처럼 싣는다 — 맡을 곳이 없어지지 않게."""
    from osk import growth_ledger, review_runner
    if not review_runner.shared(vault):
        return False
    try:
        return not growth_ledger.daily_active(vault)
    except (OSError, ValueError):   # 기록부를 읽지 못했거나(OSError) 깨졌다(LedgerDamage)
        return True


def _review_prompt(vault, harness: str, sid: str) -> dict:
    """대화 안 검토의 지시문. 조직 검토 작업은 고르기만 하고 블록은 따로 싣는다(`_organization`)."""
    from osk import integration
    return integration.prompt(vault, harness, sid, organization_in_text=False, include_organization=_organizes(vault))


def _organization_jobs(vault, key: str) -> list:
    """세션 시작의 조직 검토 — 포착 대기와 따로 고른다(짧은 대화도 시작에서 착수할 수 있다)."""
    from osk import core, organization, write
    scopes = write.bound_scopes(vault, key)     # 주된 scope부터, 없으면 결속 순서대로(§9-3 1항)
    if not scopes or not _organizes(vault):
        return []
    with core.mutation_lock(vault):
        return organization.pending(vault, scopes, limit=1, record=True)


def _bindings_block(vault, key: str):
    """이 프로젝트의 결속 검토(시행령 §3 10항) — 검토 대상이 아니면 빈 블록이다."""
    from osk import organization
    from osk.hook_text import Block
    try:
        return Block("bindings", organization.bindings_prompt(vault, key), 65,
                     label="Project binding review", pull="overview:organization")
    except Exception as exc:
        return Block("bindings", f"[osk could not read the binding review — {type(exc).__name__}: {exc}. "
                                 "Continue the main task.]")


def _start_organization(vault, key: str, ident=None):
    from osk.hook_text import Block
    try:
        return _organization(vault, _organization_jobs(vault, key), 60, ident, startup=True)
    except Exception as exc:    # 조직 검토를 못 골라도 시작의 경고·나머지는 싣는다
        return Block("organization", "[osk could not read the reference and organization review — "
                                     f"{type(exc).__name__}: {exc}. Continue the main task.]")


def _recovery(vault, scope_memory, key: str):
    from osk.hook_text import Block
    return Block("recovery", scope_memory.recovery_block(vault, key), 90,
                 label="Pending scope recovery", pull="overview:recovery")


def _memory(vault, scope_memory, key: str, ident, *, gate: bool, keep: int, space: str | None = None,
            read_only: bool = False, include_empty: bool | None = None):
    """scope 기억 블록. `gate`면 이 대화가 같은 해시의 전문을 이미 받았을 때 한 줄로 싣고,
    전문이 실제로 실렸을 때만 그 해시를 적는다(`conversation_state.note_memory`). `space`는 주된 scope가
    아닌 결속 scope의 기억을 실을 때 준다(Mechanism §9-3 1항)."""
    from osk import conversation_state
    from osk.hook_text import Block
    st = scope_memory.read(vault, key, space)
    if include_empty is None:
        include_empty = space is None
    if read_only:
        full = f"[osk scope memory — {vault.scope}/{st['scope']}]\n{st['text']}" if st.get("text") else ""
    else:
        full = _memory_block(vault, scope_memory, key, st, include_empty=include_empty)
    name = "memory" if space is None else f"memory:{st['scope']}"
    if not full:
        return Block(name, "")
    # 한 줄로 실어도 접힐 수 있다 — 그때도 접은 줄이 무엇을 어디서 읽을지 말해야 한다(Kiro 실측).
    arg = f"session={json.dumps(key, ensure_ascii=False)}" + (f", space={json.dumps(space, ensure_ascii=False)}" if space else "")
    pull = f"`scope_memory({arg})`"
    seen_as = st["scope"] if space else None     # 주된 scope 밖의 결속 scope는 제 해시를 따로 기억한다
    if gate and ident and conversation_state.memory_seen(vault, *ident, st["hash"], seen_as):
        return Block(name, _memory_line(vault, st, key, space), keep, label="scope memory (identical to the full text included in this conversation)", pull=pull)
    kind_label = "empty scope memory" if not st["chars"] else "full scope memory"
    return Block(name, full, keep, label=f"{kind_label} for {st['scope']} ({st['limit'] - st['chars']} characters free)", pull=pull,
                 on_shown=(lambda: conversation_state.note_memory(vault, *ident, st["hash"], seen_as)) if ident else None)


def _bound_memories(vault, scope_memory, key: str, ident, bindings: dict, *, keep: int, gate: bool = False,
                    read_only: bool = False):
    """주된 scope가 아닌 결속 scope들의 기억 — 주된 scope 다음에, 한도 안에서 싣는다(§9-3 1항)."""
    from osk.hook_text import Block
    out = []
    scopes = bindings.get("scopes", [])
    sole_unprimed = not bindings.get("primary") and len(scopes) == 1
    for sc in scopes:
        if sc == bindings.get("primary"):
            continue
        try:
            out.append(_memory(vault, scope_memory, key, ident, gate=gate, keep=keep, space=f"{vault.scope}/{sc}",
                               read_only=read_only, include_empty=sole_unprimed))
        except Exception as exc:
            out.append(Block(f"memory:{sc}", f"[osk could not read shared memory — {sc}: "
                                             f"{type(exc).__name__}: {exc}]", unavailable=True))
    return out


def _once(vault, ident, text: str, view: dict, startup: bool) -> bool:
    """이어지는 대기·진단을 실을지 — 같은 글은 처음 한 번만이고 나머지는 `integration status`가
    보인다(#192). 시작은 새 문맥이라 다시 싣는다. 포착 중이 아니고 대기가 풀렸으면 잊는다."""
    from osk import conversation_state
    shown = conversation_state.notice_once(vault, *ident, text, settled=not view.get("capture_pending"))
    return bool(text) and (shown or startup)


def _capture_key(key, captured):
    # A transcript can establish a projectless landing during this very hook.
    from osk import workspaces
    return captured["session"] if workspaces.unbound(captured.get("session")) else key


def _process_event(vault, env, key, startup):
    from osk import conversation_capture
    from osk.harness import activation
    if startup:
        return conversation_capture.hook_land(vault, env, key)
    harness, sid, path = conversation_capture.hook_source(vault, env)
    # Stop 경로의 검토도 입력 시계는 잃지 않는다. 실제로 센 뒤에만 전달 증거를 남긴다.
    captured = conversation_capture.tick(vault, harness, sid, env.get("turn_id"))
    prompt = str(env.get("prompt", ""))
    requested = activation.CHECK_PROMPT.casefold() in prompt.casefold() or activation.LEGACY_CHECK_PROMPT in prompt
    # 활성화 검증은 되돌린 검토 완료 턴도 보존한 원래 목록의 위치를 읽는다.
    baseline = captured["captured_rounds"] + captured["reverted_reviewed"]
    captured["early_start"] = activation.prompted(
        vault, harness, sid, _capture_key(key, captured), baseline, captured["prompt_count"], requested,
        turn_id=env.get("turn_id"), transcript_path=path, last_turn=captured.get("last_turn"))
    return captured


def _start_context(vault, key, ident, bindings, seen):
    """시작 훅과 그보다 앞선 첫 입력이 공통으로 싣는 안내와 기억."""
    from osk import scope_memory
    from osk.hook_text import Block
    bootstrap = Block("bootstrap", _bootstrap(vault, key, bound=bool(bindings["primary"]), ident=ident,
                                              workspace=seen.get("workspace"), landing=seen.get("space"), bindings=bindings))
    try:
        recovery = _recovery(vault, scope_memory, key)
    except Exception:
        recovery = Block("recovery", "[osk could not read the scope memory recovery marker — check with the "
                                     "status command in the CLI]")
    return bootstrap, recovery, *_start_memories(vault, key, ident, bindings)


def _start_memories(vault, key, ident, bindings, *, read_only=False):
    from osk import scope_memory
    from osk.hook_text import Block
    memory = []
    if bindings["primary"]:
        try:
            memory.append(_memory(vault, scope_memory, key, ident, gate=False, keep=95, read_only=read_only))
        except Exception as exc:
            memory.append(Block("memory", f"[osk could not read shared memory — {type(exc).__name__}: {exc}]",
                                unavailable=True))
    return memory, _bound_memories(vault, scope_memory, key, ident, bindings, keep=75, read_only=read_only)


def _early_context(vault, env, key, ident, captured):
    """시작 훅보다 앞선 Claude·Codex의 첫 입력에는 시작 안내와 기억만 보충한다(#548).
    문맥 출력 완료와 설치 확인은 여전히 실제 시작 훅만 기록한다."""
    from osk import conversation_capture, write
    from osk.hook_text import Block
    try:
        seen = captured if captured.get("session") else conversation_capture.hook_land(vault, env, key)
        key = _capture_key(key, seen)
        if seen.get("session") != key or seen.get("capture_error") or conversation_capture.one_off(seen):
            return [], None
        bootstrap, recovery, memory, others = _start_context(vault, key, ident, write.bindings(vault, key), seen)
        required = [b for b in (bootstrap, *memory, *others) if b.text]
        return [bootstrap, recovery, *memory, *others], (captured["early_start"], required)
    except (OSError, ValueError, TimeoutError) as exc:
        return [Block("memory", f"[osk could not read shared memory — {type(exc).__name__}: {exc}]")], None


def capture_blocks(vault, env: dict, key: str, *, startup: bool = False):
    """포착·검토 조각, 대화 식별자, 시작 문맥 보충 시 필요한 블록과 시작 시각. 조립과 예산은
    호출자가 한다(`osk.hook_text`). None이면 이 대화의 사건이 아니다.

    훅은 전사 전체를 읽지 않고 구독 CLI도 묻지 않는다 — 둘 다 부하에서 수 초라 훅 제한을
    넘겼다(#192). 종료가 누락된 턴의 중단 여부만 필요할 때 전사 끝에서 확인한다(Claude, Codex).
    저장된 커서로 세고, 새 턴의 포착과 CLI 판정은 분리 작업자가 한다
    (`response_growth.defer`). 세션 시작은 대화의 착지만 고정하고(`conversation_capture.hook_land`)
    마지막 포착 때의 대기를 싣는다 — 그 뒤의 턴은 작업자가 포착해 다음 입력부터 보인다."""
    from osk import response_growth, conversation_capture, notices, harness as adapters
    from osk.hook_text import Block
    ident = None
    early, alerts, supplement = [], [], None

    def result(blocks):
        return early + alerts + blocks, ident, supplement

    try:
        captured = cadence = _process_event(vault, env, key, startup)
        key = _capture_key(key, captured)
        ident = (harness, sid) = captured["harness"], captured["conversation_id"]
        if harness in ("claude", "codex") and captured.get("early_start"):
            early, supplement = _early_context(vault, env, key, ident, captured)
        selected = response_growth.route(vault, env)
        try:
            response_growth.defer(vault, env, key, probe_due=selected['probe_due'])
        except (OSError, ValueError):
            pass        # 다음 훅이나 Stop의 포착이 다시 넘긴다
        # 새 대화의 전사는 첫 턴 뒤에야 생긴다 — 그 사이의 '없다'는 진단이 아니다
        standing = captured['capture_error'] if captured['capture_recovery']['state'] != 'awaiting_input' else None
        if selected['mode'] in ('background', 'off'):
            # The fork's failure count's test (`_review_done`, kept as `reviewed`): a run that
            # finished this conversation's review but deferred its organization job is no wait (#228).
            failures = [r for r in (captured.get('response_growth_stop'), captured.get('response_growth', {}).get('last_result'))
                        if selected['mode'] == 'background' and r and not r.get('ok', True)
                        and not r.get('reviewed') and r.get('state') not in {'running', 'unavailable'}]
            error = standing or '; '.join(r.get('error') or r['state'] for r in failures)
            if _once(vault, ident, error, captured, startup):
                return result([Block("route", (notices.CAPTURE + "\n" if standing else "")
                                     + f"[osk background review pending — {error}. The review was not "
                                       "marked complete. Continue the main task.]")])
            if selected['mode'] == 'off':
                # 끈 하네스: fork도 세션 안 9·15턴 검토도 없다. 포착과 대기는 그대로다.
                return result([Block("route", f"[osk conversation review off — {selected['reason']}. The scheduled "
                                       "growth run integrates its turns from 12 hours after the oldest unreviewed request.]" if startup or selected['changed'] else "")])
            if selected['changed'] and not startup:
                return result([Block("route", "[osk review path recovered — subscription CLI verified. Reviews are "
                                       "again triggered by Stop events after final answers. Existing "
                                       "counters and pending reviews are unchanged.]")])
            return result([Block("route", "[osk conversation review — after every 9 Stop events for final answers, "
                                   "a fork running on your subscription reviews the original conversation "
                                   f"using the same harness and model.{response_growth.recovery_notice(harness)} "
                                   "Check the results in integration "
                                   "status.]"
                          if startup else "")])
        if selected["changed"] and selected.get("warning") == "cli_version":
            title = adapters.get(harness).title
            alerts.append(Block("route", notices.WARNING + f"OSK could not verify a matching {title} CLI version. "
                                "Review will run in this chat at turns 9 and 15. Ask “Check OSK background review”."))
        warning = Block("warning", f"[osk review warning — {selected['reason']}. Integration will run in "
                                   "this session at turns 9 and 15, counted by UserPromptSubmit, without a "
                                   "separate fork. Pending reviews and counters are unchanged.]")
        if startup:
            if not captured["pending"]:
                return result([warning, _start_organization(vault, key, ident)])
            st = _review_prompt(vault, harness, sid)
            return result([warning, _conversation(vault, st, 70), _organization(vault, st["organization_jobs"], 60, ident, startup=True,
                                                                  shown_tree=st.get("hub_tree", ""))])
        overdue_switch = selected['changed'] and cadence['unreviewed_prompts'] >= conversation_capture.SOFT
        if not cadence["due"] and not overdue_switch:
            # A stuck capture has no raw to review: one line once, not the whole review
            # every turn. The wait and the count stay (§9-3 1항).
            blocked = (notices.CAPTURE + f"\n[osk capture pending — {standing}. The pending review and counter for this "
                       "conversation are preserved and shown with the status at turns 9 and 15. Capture has "
                       "not been marked complete. Continue the main task.]"
                       if _once(vault, ident, standing or "", captured, startup) else "")
            return result([warning if selected['changed'] else Block("warning", ""), Block("blocked", blocked)])
        lead = Block("lead", f"[osk review cadence — user turn {cadence['unreviewed_prompts']}] "
                     + ("You may use a separate turn for this review. " if cadence["hard"] or
                        overdue_switch and cadence['unreviewed_prompts'] >= conversation_capture.HARD else
                        "Include the review in your next tool call. Do not use a separate turn just for the "
                        "review. "))
        st = _review_prompt(vault, harness, sid)
        blocks = [warning, lead, _conversation(vault, st, 95),
                  _organization(vault, st["organization_jobs"], 60, ident, shown_tree=st.get("hub_tree", ""))]
    except conversation_capture.SubagentEvent:
        return None  # Not this subagent's conversation: no capture, route or root review text.
    except Exception as exc:
        blocks = [Block("diagnostic", f"[osk capture and integration diagnostic — {type(exc).__name__}: "
                                      f"{exc}. Continue the main task. Pending work was not marked "
                                      "complete.]")]
    # Native capture failures must not hide an independently readable scope's
    # recovery instructions. SessionStart already emits shared memory below.
    if not startup and not early:
        try:
            from osk import scope_memory, write
            bindings = write.bindings(vault, key)
            if bindings["primary"]:
                recovery = _recovery(vault, scope_memory, key)
                # 복구는 현재 엔트리를 정리하는 일이라 앵커를 베낄 전문이 그 자리에 있어야 한다
                # — 복구 대기 중에는 해시가 같아도 전문을 싣는다.
                blocks += [recovery, _memory(vault, scope_memory, key, ident, gate=not recovery.text, keep=85)]
            # 주된 scope가 아닌 결속 scope의 기억도 — 주된 scope 다음에, 한도 안에서(§9-3 1항)
            blocks += _bound_memories(vault, scope_memory, key, ident, bindings, gate=True, keep=75)
        except Exception as exc:
            blocks.append(Block("memory", f"[osk could not read shared memory — {type(exc).__name__}: {exc}]"))
    return result(blocks)


def capture_block(vault, env: dict, key: str, *, startup: bool = False, budget: int | None = None) -> str | None:
    """입력 훅의 문맥 — 호스트의 예산 안에 블록 단위로 조립한다(`osk.hook_text`)."""
    from osk.hook_text import assemble
    found = capture_blocks(vault, env, key, startup=startup)
    if found is None:
        return None
    text, _ = assemble(found[0], budget if budget is not None else _budget(env), session=key)
    return text


IDLE_STATES = {"limited": "provider quota exhausted and no fallback worker available", "rest": "provider paused when weekly usage reached 0.9 of its quota (90%)",
               "unavailable": "no workers available", "busy": "another run holds the lock",
               "worker_fault": "worker error", "missing": "no run history — the scheduled run has not started"}


def _daily_note(vault) -> str:
    """정기 실행이 묶음을 하나도 돌지 못한 날이 이어지면 그 날들과 까닭(#306 D6) — 공백이 안내 없이
    지나가지 않게 한다. 이어지지 않으면 아무것도 싣지 않는다."""
    try:
        from osk import growth_daily, review_runner
        if review_runner.status(vault)["role"] == "conflict":
            return ("[osk shared reviews paused — two checkouts were designated before they synced. Ask the user which "
                    "one to keep, then run `osk growth takeover` only there and sync. Local chat reviews continue.]")
        idle = growth_daily.idle(vault)
    except Exception as exc:
        return f"[osk could not read the scheduled run status — {type(exc).__name__}: {exc}]"
    if not idle:
        return ""
    span = idle["last"][5:] if idle["days"] == 1 else f"{idle['first'][5:]}~{idle['last'][5:]}"
    why = IDLE_STATES.get(idle["state"], idle["state"])
    return (f"[osk scheduled run — {span}. Consecutive days without a batch: {idle['days']} (latest reason: "
            f"{why}). Run `osk growth status` to check for pending reviews. "
            "Continue the main task.]")


def _format_recheck_notes(counts, status: dict | None) -> str:
    notes = []
    if counts.held:
        notes.append(f"[osk evidence recheck — awaiting user review: {counts.held}. These nodes cite each other "
                     "in a loop that the daily review could not settle. Check the rechecks.escalated field of "
                     "the overview response and ask the user which claim stands.]")
    if counts.groups:
        notes.append(f"[osk evidence rechecks — claim assessment candidates before history checks: "
                     f"{counts.groups} (pairs: {counts.pairs}). Missing or oversized diffs go directly "
                     "to recheck. See overview for the final counts. Continue the main task.]")
    if not status or status["active"] or not counts.direct:
        return "\n".join(notes)
    if status["ran"]:
        # 돌았지만 그날 재검토를 맡지 못했다 — 재검토 묶음이 차례를 받지 못했거나, 고른 재검토를
        # 판정하지 못했다(#301). '돌지 않았다'고 쓰면 매일 도는 실행을 다시 켜라는 안내가 된다.
        from datetime import datetime
        at = datetime.fromisoformat(status["last"]["at"]).astimezone().strftime("%m-%d %H:%M")
        notes.append(f"[osk evidence recheck — candidates: {counts.direct}. The latest scheduled run ("
                     f"{at}) left some of that day's rechecks unfinished. The conversation review fork will "
                     "also handle the candidates in this scope, except loops. Continue the main task.]")
    else:
        notes.append(f"[osk evidence recheck — candidates: {counts.direct}. There has been no scheduled "
                     "run in the last 3 days, so the conversation review fork will handle the candidates in "
                     "this scope. Domain candidates and loops require a scheduled run. To enable it, follow 'Periodic "
                     "re-review from Scope to Domain' in SETUP. Continue the main task.]")
    return "\n".join(notes)


def _recheck_note(vault, rechecks, idx=None) -> str:
    """근거 재검토에서 본 세션이 알아야 할 것 — 사용자 검토를 기다리는 수정, 논지 판정 대기,
    그리고 정기 실행이 없을 때 쌓이는 후보(그 처리는 대화 검토 fork가 이 scope 몫을 맡는다).
    모두 없으면 아무것도 싣지 않는다."""
    try:
        from osk import growth_ledger, review_runner
        rows = growth_ledger.ledger_records(vault)
        counts = rechecks.startup_counts(vault, idx, growth_rows=rows)
        status = (growth_ledger.daily_status(vault, rows=rows)
                  if counts and counts.direct and review_runner.shared(vault) else None)
    except Exception as exc:
        return f"[osk could not read evidence recheck data — {type(exc).__name__}: {exc}]"
    return _format_recheck_notes(counts, status) if counts else ""


def _release_notice(vault, screen: bool) -> tuple[str, str]:
    """(에이전트 문맥, 사용자 화면) — 새 릴리스를 에이전트가 받았다고 기록할 때까지 세션마다.
    확인은 기다리지 않는다: 지난 확인이 낡았으면 분리 프로세스로 띄우고, 이번 세션에는 지난
    결과만 싣는다(`osk.update_check`)."""
    try:
        from osk import update_check
        update_check.ensure_fresh(vault)
        return update_check.session_notice(vault, screen=screen)
    except Exception as exc:
        return f"[osk release check diagnostic — {type(exc).__name__}: {exc}. Continue the main task.]", ""


def _health_notice(vault, screen: bool) -> tuple[str, str, dict | None]:
    """Prepare only. The screen receipt belongs to the exact notice flushed by _emit_start."""
    try:
        from osk import health_check
        agent, user, news = health_check.session_notice(vault, screen=screen)
        return agent, user, news if screen and user else None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"[osk check result diagnostic — {type(exc).__name__}: {exc}. Continue the main task.]", "", None


def _containment_notice(vault, screen: bool):
    from osk import notices, worker_preflight
    state = worker_preflight.containment_status(vault)
    return notices.render(vault, screen, *notices.blocked(state))


def _sync_notice(vault, screen: bool) -> tuple[str, str]:
    """(에이전트 문맥, 사용자 화면) — 이 기기의 동기화 데몬이 멈췄을 때만(`sync_daemon.trouble`).
    데몬은 로그에만 남기므로, 여기서 알리지 않으면 사용자는 백업이 멈춘 줄 모른다."""
    try:
        import sync_daemon
        trouble = sync_daemon.trouble(vault.root)
    except Exception as exc:
        return f"[osk could not read sync status — {type(exc).__name__}: {exc}. Continue the main task.]", ""
    if not trouble:
        return "", ""
    from osk import notices
    user = notices.WARNING + "Changes are staying on this device. Ask “Check OSK backup”."
    how = ("For repair instructions, see \"Check the connection\" in `"
           f"{vault.root / 'public-docs' / 'OPERATE-AGENT.md'}`. Make repairs only at the user's request.")
    agent = f"[osk sync has stalled — {trouble}] {how}"
    return (agent, user) if screen else (user + "\n" + agent, "")


def _case_notice(vault) -> str:
    """충돌 심의 요청(헌법 제12조 2항, 시행령 §8 2항의 판정 후보 채널) — 처분을 기다리는 후보가 있을 때만."""
    try:
        from osk import cases
        n = cases.pending_count(vault)
    except (OSError, ValueError) as exc:
        return f"[osk case ledger diagnostic — {type(exc).__name__}: {exc}. Continue the main task.]"
    if not n:
        return ""
    from osk import notices
    return (notices.REVIEW + f"{n} conflicts need a decision. Ask “Show pending conflicts”.\n"
            "List candidates with `osk case list`. To dismiss, docket or adjudicate, use `osk "
            "case dismiss|docket|adjudicate`.")


def _workflow_notice(vault, screen: bool) -> tuple[str, str]:
    """(에이전트 문맥, 사용자 화면) — 개인 vault에 정본 전용 `.github/workflows/`가 남아 있을 때만."""
    try:
        from osk import update_state
        leftover = update_state.canonical_workflows(vault)
        if not leftover:
            return "", ""
        fix = update_state.canonical_workflow_fix(leftover)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"[osk upstream workflow diagnostic — {type(exc).__name__}: {exc}. Continue the main task.]", ""
    files = ", ".join(leftover)
    from osk import notices
    user = notices.WARNING + "Upstream GitHub Actions may run when you push to main. Ask “Check OSK workflows”."
    agent = f"[osk upstream workflows still present — {files}] {fix} Act only at the user’s request."
    return (agent, user) if screen else (user + "\n" + agent, "")


def _moc_block(vault, scope: str | None, key: str):
    """세션 시작 지식 지도(MOC) 블록(#437) — 주된 scope와 Domain 최상위 허브의 순수 상태 지형도.
    `keep=78`로 주된 `scope_memory`(95)·복구(90)·정돈(80) 아래, 보조 결속 기억(75) 위에 둔다."""
    from osk import organization
    from osk.hook_text import Block
    try:
        text = organization.scope_moc(vault, scope)
    except (OSError, ValueError) as exc:
        return Block("moc", f"[osk could not read the knowledge map — {type(exc).__name__}: {exc}]")
    return Block("moc", text, 78, label="Knowledge map (MOC)", pull="overview:")


def _start_blocks(vault, env: dict, key: str, host, ident, captured: list, bindings: dict, seen=None,
                  *, direct=False, idx=None) -> tuple:
    from osk import evictions, rechecks
    from osk.hook_text import Block
    recheck = Block("recheck", _recheck_note(vault, rechecks, idx), 50, label="Evidence recheck notice (rechecks in overview)")
    idle = Block("idle", _daily_note(vault), 45, label="Notice of a gap in scheduled runs (`osk growth status`)")
    notice, shown = _release_notice(vault, direct)
    notice = Block("notice", notice, 40, label="New release notification (update in overview)")
    sync_text, sync_shown = _sync_notice(vault, direct)
    sync = Block("sync", sync_text)
    wf_text, wf_shown = _workflow_notice(vault, direct)
    wf = Block("workflows", wf_text)
    health_text, health_shown, health_receipt = _health_notice(vault, direct)
    health = Block("health", health_text, 85, label="Vault check notice (health in overview)")
    case = Block("case", _case_notice(vault), 40, label="Conflict deliberation request (case_candidates in overview)")
    notices = [health, sync, wf, case, notice]
    screen = "\n".join(s for s in (health_shown, sync_shown, wf_shown, shown) if s)
    scope = bindings["primary"]
    bootstrap, recovery, memory, others = _start_context(vault, key, ident, bindings, seen or {})
    moc = _moc_block(vault, scope, key)
    if not scope:
        return [bootstrap, *notices, idle, recheck, recovery, moc, *others, *captured, _bindings_block(vault, key)], screen, health_receipt
    banner, tidy = Block("banner", ""), Block("tidy", "")
    try:
        parts = evictions.hook_parts(vault, scope, sys.executable, str(ENGINE))
        banner = Block("banner", parts["banner"])
        tidy = Block("tidy", parts["block"], 80, label=parts["label"], pull="overview:tidy")
    except Exception as exc:
        tidy = Block("tidy", f"[osk could not read tidy data — {type(exc).__name__}: {exc}]")
    return [banner, bootstrap, *notices, idle, recheck, recovery, *memory, moc, *others, *captured, tidy, _bindings_block(vault, key)], screen, health_receipt


def activation_block(vault, host, ident, snapshot=None, *, direct=False, supplying_for=None):
    """이 대화의 활성화 경고 — 모델 문맥에 싣는 경우 같은 경고는 대화당 한 번만 싣는다."""
    from osk import conversation_state, harness, notices
    from osk.harness import activation
    from osk.hook_text import Block
    if not ident:
        return None, "", ""
    adapter = host or harness.get(ident[0])
    said, message = activation.warning(vault, adapter.name, snapshot, sid=ident[1],
                                       brief=True, supplying_for=supplying_for)
    if not message:
        return None, "", ""
    slot = "activation:" + said.rpartition(":")[0]
    if not direct and conversation_state.shown_before(vault, *ident, slot, said):
        return None, "", ""
    text, shown, receipt = notices.render(vault, direct, said, message, confirm=False)
    if text:
        mark = lambda: conversation_state.note_shown(vault, *ident, slot, said)
        return Block("activation", text, on_shown=mark), shown, receipt
    return None, shown, receipt


def _emit_start(vault, blocks, shown, env, host, ident, key, snapshot=None, health_receipt=None, *,
                preferences=None):
    from osk import display, notices, health_check, workspaces
    from osk.harness import activation
    from osk.hook_text import Block, layout
    preferences = preferences or {}
    language = preferences.get("language")
    direct = display.direct(language, host)
    receipts = []
    slot = next(i + 1 for i, b in enumerate(blocks) if b.name == "bootstrap")
    if snapshot is None:
        snapshot = activation.registration(vault, ident[0]) if ident else {}
    act_block, act_screen, act_receipt = activation_block(vault, host, ident, snapshot, direct=direct)
    if act_block:
        blocks.insert(slot, act_block)
    if act_screen:
        shown = "\n".join(filter(None, (act_screen, shown)))
        receipts.append(act_receipt)
    c_text, c_screen, c_receipt = _containment_notice(vault, direct)
    if c_text:
        blocks.insert(slot, Block("containment", c_text))
    if c_screen:
        shown = "\n".join(filter(None, (c_screen, shown)))
        receipts.append(c_receipt)
    if ident:
        code, prompt = activation.challenge(key)
        blocks.insert(slot, Block("verify", prompt, 99, label="Installation check"))
    tip = ""
    if ident and workspaces.unbound(key) and display.folder_hint(vault, ident, preferences):
        tip = notices.folder_offer(ident)
        if not notices.delivered(vault, tip):
            message = notices.INFO + workspaces.FOLDER_HINT
            if direct:
                shown = "\n".join(filter(None, (shown, message)))
                receipts.append(tip)
            else:
                blocks.append(Block("folder", message, 35))
    result = layout(blocks, _budget(env, host), session=key, language=language)
    out, folded = result.text, result.folded
    if not out:
        return
    delivered = emit_context("start", out, shown, host)
    result.note_shown()
    if tip and not direct and "folder" not in folded and workspaces.FOLDER_HINT in out:
        # Only a tip. Limit the offer to once per chat, never acknowledge a warning this way.
        notices.mark(vault, tip)
    if ident:
        issued = code if "verify" not in folded and prompt in out else ""
        activation.started(vault, *ident, key, issued, snapshot)
    if delivered:
        for receipt in receipts:
            notices.mark(vault, receipt)
        if health_receipt:
            try:
                health_check.mark_told(vault, health_receipt)
            except (OSError, ValueError, TimeoutError):
                pass  # Already flushed. Retry the notification next session.


def _scripted_start(env, host):
    """비대화형 작업에는 기존 프로젝트 기억만 읽어 준다. 검토·기억 갱신 지시는 싣지 않는다."""
    from osk import harness, write
    from osk.hook_text import Block, assemble
    if host.subagent(env.get("transcript_path"), harness.session_id(env)):
        return
    vault = open_vault()
    key = hook_key(vault, env, read_only=True)
    bindings = write.bindings(vault, key)
    if not bindings["scopes"]:
        return
    header = Block("bootstrap", f"[osk session start — session={json.dumps(key, ensure_ascii=False)} · "
                   f"primary={bindings['primary'] or 'undetermined'} · scopes={', '.join(bindings['scopes'])}]")
    memory, others = _start_memories(vault, key, None, bindings, read_only=True)
    text, _ = assemble([header, *memory, *others], _budget(env, host), session=key)
    emit_context("start", text, host=host)


def main() -> None:
    started_at = time.time()
    if os.environ.get("OSK_GROWTH_WORKER") == "1":
        worker_silence()
        return  # maintenance evidence belongs to its run, not a new integration queue
    try:
        env = json.load(sys.stdin)
        if not isinstance(env, dict):
            raise ValueError("hook input must be a JSON object")
    except Exception as exc:
        note_run(None, "start", None, None)
        emit_context("start", f"[osk could not read hook input — {type(exc).__name__}: {exc}. Continue the "
                              "main task.]")
        return
    env = normalize(env)
    host = None
    try:
        if skip_hook(env):
            host = _OUT["host"]
            _scripted_start(env, host)
            return
        vault = open_vault()
        from osk import core, graph, harness, write, rechecks, conversation_capture, hub_activity, growth_ops
        from osk.harness import activation
        key = hook_key(vault, env)
        host = note_run(vault, "start", env, key)
        if not first_call(vault, "start", env, host):
            return
        sid = harness.session_id(env)
        snapshot = None
        if host and sid:
            snapshot = activation.registration(vault, host.name, env.get("source"))
            activation.entered(vault, host.name, sid, key, started_at, snapshot)
        baseline = "plan.inventory_failed"
        try:
            with core.mutation_lock(vault):
                idx = graph.Index(vault)
                baseline = "plan.recheck_baseline_failed"
                rechecks.ensure_baseline(vault, idx, carry=True)
                baseline = "plan.activity_baseline_failed"
                hub_activity.initialize_locked(vault, idx)
                growth_ops.observe_locked(vault, [("baseline", "startup", None),
                                                  ("recheck_baseline", "recheck", None)])
        except Exception:
            key = "recheck_baseline" if baseline == "plan.recheck_baseline_failed" else "baseline"
            growth_ops.observe(vault, [(key, "startup", baseline)])
            idx = None
        found = capture_blocks(vault, env, key, startup=True)
        if found is None:
            return
        captured, ident, _ = found
        try:
            seen = conversation_capture.status(vault, *ident) if ident else {}
        except Exception:
            seen = {}
        key = _capture_key(key, seen)
        try:
            bindings = write.bindings(vault, key)
        except Exception:
            bindings = {"scopes": [], "primary": None, "undetermined": False}
        from osk import display
        preferences = display.preferences(vault)
        direct = display.direct(preferences.get("language"), host)
        blocks, shown, health_receipt = _start_blocks(vault, env, key, host, ident, captured, bindings, seen,
                                                      direct=direct, idx=idx)
        _emit_start(vault, blocks, shown, env, host, ident, key, snapshot, health_receipt,
                    preferences=preferences)
    except Exception as exc:
        emit_context("start", f"[osk session start diagnostic — {type(exc).__name__}: {exc}. Continue the "
                              "main task.]",
                     host=host)


if __name__ == "__main__":
    from osk import env_boot
    env_boot.dispatch()
    main()
    finish()
