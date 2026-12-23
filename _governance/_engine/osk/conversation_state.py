"""osk.conversation_state — 대화 하나의 커서 파일.

대화마다 기기 로컬에 상태 파일 하나를 둔다: 어디까지 포착했고 어디까지 검토했는가. 키와 자리,
잠금, 읽기와 쓰기, 그리고 라운드 id를 줄여 적는 법이 여기 있다. 무엇을 포착하고 검토하는지는
위의 모듈이 정한다."""
from __future__ import annotations
import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path
from . import core, nodefile
from . import harness as adapters
from ._portalock import lock_exclusive, unlock
from .vault import Vault


MAX_REVIEW_ROUNDS = 15


def conversation_key(vault: Vault, harness: str, conversation_id: str) -> str:
    if harness not in adapters.NAMES or not isinstance(conversation_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", conversation_id):
        raise ValueError(f"explicit {'/'.join(adapters.NAMES)} harness and actual conversation_id required")
    return hashlib.sha256(f"{vault.root.resolve()}\n{harness}\n{conversation_id}".encode()).hexdigest()


def state_path(vault: Vault, harness: str, conversation_id: str) -> Path:
    key = conversation_key(vault, harness, conversation_id)
    root_key = hashlib.sha256(str(vault.root.resolve()).encode()).hexdigest()[:16]
    return core.local_lock_path(f"osk-integration-{root_key}-{key}.json", vault.root).with_suffix(".json")


def read_cursor(p: Path) -> dict:
    """Read a cursor file. Hooks read it without the lock, while a detached worker may be replacing it."""
    return json.loads(core.read_shared(p))


def inventory(vault: Vault) -> list[dict]:
    """Read this vault's local cursors. Never convert unreadable history to zero activity."""
    probe = state_path(vault, "claude", "inventory")
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    states = []
    for path in sorted(p for p in probe.parent.iterdir() if p.match(prefix + "*.json")):
        data = read_cursor(path)
        if path != state_path(vault, data["harness"], data["conversation_id"]):
            raise ValueError(f"integration state filename identity mismatch: {path.name}")
        states.append(validate_state(vault, data, data["harness"], data["conversation_id"]))
    return states


def state_lock(vault: Vault, harness: str, conversation_id: str):
    return locked_path(state_path(vault, harness, conversation_id))


def find_by_id(vault: Vault, conversation_id: str) -> list[str]:
    """로컬 상태 파일 중 `conversation_id`와 일치하는 하네스 목록을 돌려준다."""
    if not isinstance(conversation_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", conversation_id):
        return []
    return [h for h in adapters.NAMES if state_path(vault, h, conversation_id).is_file()]


@contextmanager
def locked_path(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.with_suffix(".lock").open("a+b") as f:
        lock_exclusive(f)
        try:
            yield p
        finally:
            unlock(f)


def load_state(vault: Vault, p: Path, harness: str, sid: str) -> dict:
    if not p.exists():
        # Raw identity follows the native conversation across vault copies;
        # operational ownership remains ROOT-specific in state_path.
        return {"version": 1, "root": str(vault.root.resolve()), "harness": harness,
                "conversation_id": sid, "session": None, "space": None, "transcript_path": None,
                "record": record_name(harness, sid),
                "rounds": [], "reviewed_count": 0, "prompt_count": 0,
                "reviewed_prompt_count": 0, "snapshots": {}, "reviews": [],
                "capture_pending": False, "capture_error": None,
                "native_fingerprint": None, "coverage": None}
    s = read_cursor(p)
    return validate_state(vault, s, harness, sid)


def record_name(harness: str, sid: str) -> str:
    key = hashlib.sha256((harness + "\n" + sid).encode()).hexdigest()[:32]
    return f"{harness}-{key}"


def validate_state(vault: Vault, s: dict, harness: str, sid: str) -> dict:
    """Validate already read bytes; status reports must not reread or repair them."""
    if (s.get("version"), s.get("root"), s.get("harness"), s.get("conversation_id")) != (
            1, str(vault.root.resolve()), harness, sid):
        raise ValueError("integration state identity/version mismatch; not reset")
    if not (isinstance(s.get("rounds"), list) and isinstance(s.get("snapshots"), dict)
            and isinstance(s.get("reviewed_count"), int)
            and 0 <= s["reviewed_count"] <= len(s["rounds"])
            and all(isinstance(r, dict) and ("reverted_reviewed" not in r or
                    r["reverted_reviewed"] is True and i < s["reviewed_count"]) for i, r in enumerate(s["rounds"]))):
        raise ValueError("damaged integration cursor; not reset")
    return s


def live_rounds(s: dict) -> list[dict]:
    """현재 대화의 턴. 되돌린 검토 완료 턴은 과거 ACK가 가리키는 자리에만 남는다.
    reviewed_count와 snapshot.count는 항상 그 자리를 포함한 원래 목록의 위치다."""
    return [r for r in s["rounds"] if not r.get("reverted_reviewed")]


def stored_repair(job: dict) -> dict | None:
    """A corrected stored round is authoritative. A resumed native turn still needs its transcript."""
    repair = job.get("repair")
    return repair if repair and not repair.get("resumed") else None


def review_sources_ready(job: dict) -> bool:
    """A live capture failure remains visible but does not block a stored correction."""
    return bool(stored_repair(job)) or (job.get("ok", True) and not job.get("capture_error"))


def review_key(through: str, repair: dict | None) -> str:
    """The immutable distillation request starts with this snapshot's key."""
    key = "scope-review-" + through.removeprefix("sha256:")
    return key + f"-repair-{repair['review_count']}" if repair else key


def sent_again(entry: dict, turn: dict, reverted) -> bool:
    """Is `turn`, as the transcript reads now, another input at the step `entry` tracked, not
    that input going on? Only Antigravity reuses a turn ID, so only its reader numbers the
    inputs (`occurrence`). An entry an older engine tracked has no number: once its step was
    reused (`reverted` names it) nothing says which input that was, so it counts as replaced."""
    if "occurrence" not in turn:
        return False
    return entry["occurrence"] != turn["occurrence"] if "occurrence" in entry else turn["id"] in reverted


def receipt_current(s: dict, refs, repair: dict | None, proof: dict) -> bool:
    """At a reused Antigravity step even the citation can be identical. A saved
    write may have lost its ACK, so check its request key against still-valid
    snapshots, not the ACK history. Growing the batch keeps earlier snapshots.
    `prior_hashes` and `reinserted_at` marked such a step before `occurrence` did."""
    if s["harness"] != "antigravity" or repair and not repair.get("resumed"):
        return True
    cited = set(refs) & {source.get("native") for source in proof["sources"]}
    replaced = {r["ref"] for r in s["rounds"] if r["ref"] in cited
                and (r.get("reverted_reviewed") or r.get("occurrence", 1) > 1
                     or r.get("prior_hashes") or "reinserted_at" in r)}
    if not replaced:
        return True
    key = proof["key"].partition(":")[0]
    for token, snap in s["snapshots"].items():
        pending = s.get("repair_pending", {}).get(token)
        if snap["count"] <= s["reviewed_count"] and not (pending and pending.get("resumed")):
            continue
        if key == review_key(token, pending):
            return replaced.issubset(review_refs(s, token))
    return False


def save_state(p: Path, s: dict) -> None:
    nodefile.write_file(p, json.dumps(s, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def snapshot(s: dict) -> str | None:
    if not s["rounds"]:
        return None
    return "sha256:" + hashlib.sha256(json.dumps(
        [s["root"], s["harness"], s["conversation_id"], s["rounds"]],
        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def failure_kind(error: str) -> str:
    """A capture failure's kind: what the engine found, without the parts that differ from one
    conversation to the next. `ValueError: <finding>; <what it did>` is its finding with
    numbers masked; any other exception is its type — an I/O error's text is a path."""
    name, _, text = error.partition(": ")
    if name != "ValueError" and re.fullmatch(r"[A-Za-z]+(Error|Missing)", name):
        return name
    return re.sub(r"\d+", "N", (text if name == "ValueError" else error).split(";")[0]).strip()


def cursors(vault: Vault):
    """`(cursor, last save)` of every conversation this device tracks for this vault.
    Read without a lock: a report's material, never a decision's."""
    probe, root = state_path(vault, "claude", "probe"), str(vault.root.resolve())
    for p in probe.parent.glob("-".join(probe.name.split("-")[:3]) + "-*.json"):
        try:
            s = read_cursor(p)
            if s.get("root") == root:
                yield validate_state(vault, s, s["harness"], s["conversation_id"]), p.stat().st_mtime
        except (OSError, ValueError, KeyError):
            continue


def blocked_states(vault: Vault):
    """Those of `cursors` whose capture is stuck."""
    return ((s, saved) for s, saved in cursors(vault) if s.get("capture_error"))


def blocked(vault: Vault, limit: int = 10) -> dict:
    """Conversations whose capture is stuck on this device, newest first (§9-3 3항), and how
    many of each kind (`failure_kind`). `observed` is the cursor's last save; the hooks keep
    only a one-line notice. The newest save says nothing of the rest: a daily retry saves
    the same cursors again every day, so the count of each kind is given whole."""
    from datetime import datetime
    rows, kinds = [], {}
    for s, saved in blocked_states(vault):
        rows.append({"harness": s["harness"], "conversation_id": s["conversation_id"],
                     "error": s["capture_error"], "observed": datetime.fromtimestamp(
                         saved, core.KST).strftime(core.TS_FMT)})
        kind = failure_kind(s["capture_error"])
        kinds[kind] = kinds.get(kind, 0) + 1
    rows.sort(key=lambda r: r["observed"], reverse=True)
    return {"count": len(rows), "kinds": dict(sorted(kinds.items(), key=lambda k: (-k[1], k[0]))),
            "conversations": rows[:limit]}


def memory_seen(vault: Vault, harness: str, conversation_id: str, digest: str, scope: str | None = None) -> bool:
    """Was this conversation last given the shared memory at exactly `digest`? A hook then
    carries one line instead of the whole text; a changed hash carries the whole again.
    `scope` names a bound scope other than the primary — each keeps its own last digest."""
    with state_lock(vault, harness, conversation_id) as p:
        s = load_state(vault, p, harness, conversation_id)
        shown = (s.get("memory_shown_bound") or {}).get(scope) if scope else s.get("memory_shown")
        return shown == digest


def note_memory(vault: Vault, harness: str, conversation_id: str, digest: str, scope: str | None = None) -> None:
    """The hook's output really carried the whole shared memory at `digest`."""
    with state_lock(vault, harness, conversation_id) as p:
        s = load_state(vault, p, harness, conversation_id)
        if scope:
            shown = dict(s.get("memory_shown_bound") or {})
            if shown.get(scope) == digest:
                return
            s["memory_shown_bound"] = {**shown, scope: digest}
        elif s.get("memory_shown") == digest:
            return
        else:
            s["memory_shown"] = digest
        save_state(p, s)


def shown_before(vault: Vault, harness: str, conversation_id: str, slot: str, mark: str) -> bool:
    """Was this conversation last given the hook block `slot` at exactly `mark`? Then a hook
    carries one line instead of the same whole block again (#275)."""
    with state_lock(vault, harness, conversation_id) as p:
        return (load_state(vault, p, harness, conversation_id).get("shown") or {}).get(slot) == mark


def note_shown(vault: Vault, harness: str, conversation_id: str, slot: str, mark: str) -> None:
    """The hook's output really carried the whole block `slot` at `mark`."""
    with state_lock(vault, harness, conversation_id) as p:
        s = load_state(vault, p, harness, conversation_id)
        shown = dict(s.get("shown") or {})
        if shown.get(slot) != mark:
            s["shown"] = {**shown, slot: mark}
            save_state(p, s)


def turn_key(harness: str, round_id: str) -> str:
    """The original turn's identity for citations and review refs. A Claude round is
    `<first user row>:<final message>` and an Antigravity round is its `<user input step>`
    (legacy cursors stored `<user input step>:<last step>`); the first part already names
    the turn while it is still open, so a citation of the open turn and of the finished
    round agree."""
    return round_id.split(":", 1)[0] if harness in ("claude", "antigravity") else round_id


def round_identity(harness: str, round_id: str) -> str:
    """Stable identity of a round across recaptures. Antigravity has no turn-end marker,
    so a background wakeup can append steps after an earlier Stop under the same USER_INPUT
    step; older cursors stored `<start>:<end>`, which matches the start-step id (#425)."""
    return turn_key(harness, round_id) if harness == "antigravity" else round_id


SHORT_ID = 8  # the least prefix a citation may name a turn by (#219)


def short_ids(s: dict):
    """A turn ref → the shortest prefix of its turn ID, at least SHORT_ID, that tells this
    conversation's tracked turns apart. Codex IDs share time-ordered prefixes, so the length
    grows until every tracked turn differs; an untracked ref keeps SHORT_ID."""
    keys = {r["ref"]: turn_key(s["harness"], r["id"]) for r in s["rounds"]}
    n = SHORT_ID
    while len({k[:n] for k in keys.values()}) < len(set(keys.values())):
        n += 1
    return lambda ref: keys[ref][:n] if ref in keys else ref.rsplit(":", 1)[-1][:n]


def range_text(s: dict, refs) -> str:
    """Where a review's turns sit in the conversation, by position and short ID."""
    live = live_rounds(s)
    at = {r["ref"]: i + 1 for i, r in enumerate(live)}
    if any(ref not in at for ref in refs):
        # A correction may reopen a historical receipt after the turn left the conversation.
        return f"{len(refs)} turns from an earlier review (including rewound turns)"
    refs = sorted(refs, key=lambda ref: at.get(ref, 0))
    pos, short, total = [at[ref] for ref in refs], short_ids(s), f"total turns: {len(live)}"
    if len(refs) == 1:
        return f"1 turn at position {pos[0]} (`{short(refs[0])}`, {total})"
    if pos == list(range(pos[0], pos[0] + len(pos))):
        return f"{len(refs)} turns spanning {pos[0]}–{pos[-1]} (`{short(refs[0])}` … `{short(refs[-1])}`, {total})"
    return f"{len(refs)} turns at positions {'·'.join(map(str, pos))} ({total})"


def deduped_refs(s: dict) -> set[str]:
    """다른 대화에서 같은 (UUID, 해시)로 이미 검토돼 작업자 없이 닫은 턴 좌표 집합(#442).
    저장된 `hash`가 있으면 현재 추적 중인 턴의 해시와 일치할 때만 유효하다."""
    raw_map = s.get("deduped") or {}
    if not raw_map:
        return set()
    hashes = {r["ref"]: r.get("hash") for r in s.get("rounds", []) if isinstance(r, dict) and "ref" in r}
    return {ref for ref, info in raw_map.items()
            if ref in hashes and (not isinstance(info, dict) or not info.get("hash") or info["hash"] == hashes[ref])}


def advance_deduped(s: dict) -> int:
    """`reviewed_count` 바로 뒤에 이어진 `deduped` 턴을 커서로 건너뛴다(#442).
    끝까지 닫혔으면 프롬프트·응답 성장 계수도 함께 맞춘다."""
    deduped = deduped_refs(s)
    if not deduped:
        return 0
    start = s["reviewed_count"]
    rs = s["rounds"]
    while s["reviewed_count"] < len(rs) and rs[s["reviewed_count"]]["ref"] in deduped:
        s["reviewed_count"] += 1
    advanced = s["reviewed_count"] - start
    if advanced and s["reviewed_count"] == len(rs) and not s.get("repair_pending"):
        s["reviewed_prompt_count"] = s["prompt_count"]
        if s.get("response_growth"):
            s["response_growth"]["attempted_count"] = s["response_growth"]["count"]
    return advanced


def review_refs(s: dict, through: str) -> list:
    """The turns a review of `through` covers — what its ACK closes and its batch read shows."""
    snap = s["snapshots"].get(through)
    repair = s.get("repair_pending", {}).get(through)
    if not snap or snap["count"] <= s["reviewed_count"] and not repair:
        raise ValueError("through is not an unreviewed snapshot of this conversation")
    if repair:
        return list(repair["refs"])
    deduped = deduped_refs(s)
    return [r["ref"] for r in s["rounds"][s["reviewed_count"]:snap["count"]] if r["ref"] not in deduped]


def notice_once(vault: Vault, harness: str, conversation_id: str, text: str, *, settled: bool = False) -> bool:
    """Should a hook carry this standing diagnostic? Once per text: the same wait read again
    every prompt only fills the context, and `integration status` keeps it (#192). `settled`
    (nothing stands now) forgets it, so a later recurrence is news again."""
    with state_lock(vault, harness, conversation_id) as p:
        s = load_state(vault, p, harness, conversation_id)
        if not text:
            if settled and s.pop("notice", None) is not None:
                save_state(p, s)
            return False
        if s.get("notice") == text:
            return False
        s["notice"] = text
        save_state(p, s)
        return True
