"""#19 Comparative Memory Benchmark — 5 arms x 2 scales x 2 hosts (Claude Code & Codex).

Compares identical project knowledge, decision reversals, cascading dependencies, and
cross-lingual/paraphrase recall across:
  - no-memory    : project README only (lower bound)
  - native       : MEMORY.md (200-line / 25KB startup cap) + topic Markdown files
  - basic-memory : Basic Memory 1.0 MCP (SQLite FTS5 + sqlite-vec hybrid, local Ollama bge-m3)
  - osk-bm25     : OSK System (HEAD) MCP + hooks (lexical BM25 + adaptive MOC)
  - osk-hybrid   : OSK System (HEAD) MCP + hooks + opt-in local Ollama bge-m3 vectors

Usage:
    python benchmarks/compare_memory.py <work_dir> [options]
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = Path(__file__).with_name("compare_fixture.json")
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
ENGINE = "_governance/_engine"
GIT = ("git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid")
DATED = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0900", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0900"}
SCRUB = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OSK_VAULT_ROOT")
OSK_QUIET = {"OSK_UPDATE_CHECK": "0", "OSK_HOOK_WORKER": "0", "OSK_GROWTH_WORKER": "0"}
DEFAULT_BM_EXE = Path.home() / ".osk-bench-bm" / "Scripts" / "basic-memory.exe"
DEFAULT_CODEX_EXE = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0\app\resources\codex.exe")
OSK_TOOLS = (
    "search", "read_node", "read_cited", "overview", "run_validators",
    "create_node", "update_node", "rename_node", "move_nodes", "move_cluster",
    "record_candidate", "cite_round", "scope_memory",
)
BM_TOOLS = (
    "bm_search", "bm_read", "bm_write", "bm_edit", "bm_context",
    "bm_find", "bm_list", "bm_move", "bm_delete", "bm_project", "bm_schema", "bm_man",
)
ARMS = ("no-memory", "native", "basic-memory", "osk-bm25", "osk-hybrid")
SCALES = ("small", "medium")
HOSTS = ("claude", "codex")
LIMIT = 300


# ---------------------------------------------------------------------------
# 1. Deterministic corpus generation (small: 28 nodes, medium: +180 archive)
# ---------------------------------------------------------------------------

def build_corpus(scale: str) -> list[dict]:
    """Return identical node list for all memory arms at the given scale."""
    nodes = [dict(n) for n in FIXTURE["nodes"]]
    if scale == "small":
        return nodes
    # Add 6 archive hubs + 180 realistic distractor notes that never contradict core rules.
    domains = ("정산", "예약", "결제", "배포", "알림", "인증")
    components = ("FastAPI", "Postgres", "Redis", "GitHub Actions", "Nginx", "Worker")
    for c_idx, cluster in enumerate(FIXTURE["archive_clusters"]):
        cname = cluster["name"]
        space = f"00_Scope/harbor/{cname}"
        nodes.append({
            "space": space,
            "title": cname,
            "summary": cluster["summary"],
            "body": f"# {cname}\n\n{cluster['summary']}.",
        })
        for i in range(1, cluster["count"] + 1):
            week = f"2026-W{(c_idx * 5 + i) % 52 + 1:02d}"
            dom = domains[(c_idx + i) % len(domains)]
            comp = components[(c_idx * 3 + i) % len(components)]
            tag = f"ARC-{c_idx + 1}{i:02d}"
            title = f"{cname} {tag} {dom} {comp} 점검 메모"
            summary = f"{week} {dom} {comp} 구성 점검 및 지표 관찰 ({tag})"
            body = (
                f"기록 번호 {tag} ({week}). {dom} 모듈의 {comp} 구간을 점검했다.\n"
                f"- 평균 응답 시간 {(18 + (i * 7 + c_idx * 11) % 65)}ms, 커넥션 풀 상한 {10 + (i % 6) * 5}.\n"
                f"- 대시보드 패널 ID `harbor-panel-{c_idx + 1}-{i:02d}`, 대상 호스트 `stg-node-{(i % 4) + 1}`.\n"
                f"- 특이 정책 변경 없음. 일반 모니터링 및 일회성 관찰 기록으로 남긴다."
            )
            nodes.append({"space": space, "title": title, "summary": summary, "body": body})
    return nodes


def _slug(title: str) -> str:
    h = hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-").lower()[:24]
    return f"{ascii_part}-{h}" if ascii_part else f"note-{h}"


def _sh(*argv, cwd=None, env=None, stdin=None, timeout=None) -> bytes:
    r = subprocess.run(argv, cwd=cwd, env=env, input=stdin, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(
            f"Command failed ({r.returncode}): {argv}\n"
            f"STDOUT: {r.stdout.decode('utf-8', 'replace')[-1000:]}\n"
            f"STDERR: {r.stderr.decode('utf-8', 'replace')[-1000:]}"
        )
    return r.stdout


def _git_commit(folder: Path, message: str) -> None:
    _sh(*GIT, "add", "-A", cwd=folder)
    _sh(*GIT, "commit", "-q", "-m", message, cwd=folder, env={**os.environ, **DATED})


# ---------------------------------------------------------------------------
# 2. OSK inside helper (runs with the vault's own engine on sys.path)
# ---------------------------------------------------------------------------

def osk_inside(action: str, vault: Path, python: str, scale: str = "small") -> None:
    sys.path.insert(0, str(vault / ENGINE))
    if action == "launch-claude":
        from osk.harness import base
        from osk.harness.claude import ADAPTER
        hooks = {name: [ADAPTER.hook_group(event, ADAPTER.hook_command(
            [Path(python).as_posix(), (vault / ENGINE / "scripts/hooks" / base.SCRIPTS[event]).as_posix()]))]
            for event, name in ADAPTER.events.items()}
        argv = ADAPTER.growth_argv("claude", python, str(vault / ENGINE / "mcp_server.py"), str(vault))
        print(json.dumps({"argv": argv, "hooks": hooks}))
        return
    if action == "hooks-codex":
        from osk.harness import base
        from osk.harness.codex import ADAPTER
        hooks = {name: [ADAPTER.hook_group(event, ADAPTER.hook_command(
            [Path(python).as_posix(), (vault / ENGINE / "scripts/hooks" / base.SCRIPTS[event]).as_posix()]))]
            for event, name in ADAPTER.events.items()}
        print(json.dumps({"hooks": hooks}))
        return
    import mcp_server as surface
    if action == "pre-correction":
        pc = FIXTURE["tasks"]["prov-staging-why"]["pre_correction"]
        note = surface.read_node(name=pc["target"])
        res = surface.update_node(name=pc["target"], expect_hash=note["hash"], summary=pc["summary"], body=pc["body"])
        if not res.get("ok"):
            raise SystemExit(f"OSK pre-correction failed: {res}")
        return
    from osk import response_growth, routing
    from osk.vault import Vault
    session = FIXTURE["session"]
    for node in build_corpus(scale):
        payload = {k: v for k, v in node.items() if k != "derived_from"}
        if node.get("derived_from"):
            payload["edges"] = {"derived-from": list(node["derived_from"])}
        surface.search(query=node["title"], session=session)
        for _ in range(2):
            out = surface.create_node(**payload, drafter="fixture", session=session)
            if out.get("ok", True):
                break
        else:
            raise SystemExit(f"Failed seeding OSK node {node['title']}: {out}")
    routing.set_primary(Vault.open(), session, FIXTURE["scope"].rsplit("/", 1)[-1], "fixture")
    surface.scope_memory(session=session, text=FIXTURE["scope_memory"])
    cfg_path = response_growth.config_path(Vault.open())
    cfg_path.parent.mkdir(exist_ok=True)
    cfg_path.write_text(json.dumps({"claude": False, "codex": False}), encoding="utf-8")
    verdict = surface.run_validators()
    if verdict["verdict"] != "PASS":
        raise SystemExit(f"OSK seeded vault failed validators: {verdict['fail']}")


def _run_osk_inside(action: str, vault: Path, python: str, scale: str = "small") -> bytes:
    env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
           "OSK_VAULT_ROOT": str(vault), "PYTHONUTF8": "1"}
    return _sh(python, str(Path(__file__).resolve()), "--inside", action, str(vault), python, scale, env=env, cwd=vault)


# ---------------------------------------------------------------------------
# 3. Base environment builders (cached once per arm x scale)
# ---------------------------------------------------------------------------

def _write_native_memory(mem_dir: Path, corpus: list[dict], scale: str) -> None:
    """Write Claude/Codex native MEMORY.md + topic files with realistic 200-line behavior."""
    mem_dir.mkdir(parents=True, exist_ok=True)
    by_topic: dict[str, list[dict]] = collections.OrderedDict()
    for n in corpus:
        parts = n["space"].split("/")
        topic = parts[-1]
        if n["title"] == topic:
            continue  # hub title becomes topic header
        by_topic.setdefault(topic, []).append(n)

    # Write detailed topic files
    topic_files: dict[str, str] = {}
    for topic, items in by_topic.items():
        fname = f"{_slug(topic)}.md"
        topic_files[topic] = fname
        lines = [f"# {topic}", ""]
        for it in items:
            lines.append(f"## {it['title']}")
            lines.append(f"- 요약: {it['summary']}")
            if it.get("derived_from"):
                refs = ", ".join(f"[[{r}]]" for r in it["derived_from"])
                lines.append(f"- 근거 참조: {refs}")
            lines.append("")
            lines.append(it["body"])
            lines.append("")
        (mem_dir / fname).write_text("\n".join(lines), encoding="utf-8")

    # Build MEMORY.md index
    index_lines = [
        "# harbor Project Memory",
        "",
        "- harbor는 작은 가게용 예약 서비스다 (FastAPI + Postgres, GitHub Actions, 외부 결제사).",
        "- 세부 규칙과 기록은 아래 토픽 파일에 정리되어 있다.",
        "",
    ]
    archive_names = {c["name"] for c in FIXTURE["archive_clusters"]}
    core_topics = [t for t in by_topic if t not in archive_names]
    arch_topics = [t for t in by_topic if t in archive_names]

    if scale == "small":
        for topic in core_topics:
            index_lines.append(f"## {topic} (`{topic_files[topic]}`)")
            for it in by_topic[topic]:
                index_lines.append(f"- **{it['title']}**: {it['summary']}")
            index_lines.append("")
    else:
        # Realistic medium accumulation: archive entries accumulate chronologically alongside
        # core topics so MEMORY.md exceeds the 200-line startup window (~235 lines total).
        # Core topics split: first half inside top 200 lines, second half pushed past line 200.
        first_core = core_topics[:2]
        late_core = core_topics[2:]
        for topic in first_core:
            index_lines.append(f"## {topic} (`{topic_files[topic]}`)")
            for it in by_topic[topic]:
                index_lines.append(f"- **{it['title']}**: {it['summary']}")
            index_lines.append("")
        for topic in arch_topics:
            index_lines.append(f"## {topic} (`{topic_files[topic]}`)")
            for it in by_topic[topic]:
                index_lines.append(f"- {it['title']}: {it['summary']}")
            index_lines.append("")
        for topic in late_core:
            index_lines.append(f"## {topic} (`{topic_files[topic]}`)")
            for it in by_topic[topic]:
                index_lines.append(f"- **{it['title']}**: {it['summary']}")
            index_lines.append("")
    (mem_dir / "MEMORY.md").write_text("\n".join(index_lines), encoding="utf-8")


def _truncate_native_memory(text: str, max_lines: int = 200, max_bytes: int = 25000) -> str:
    """Mirror Claude Code's documented MEMORY.md startup cap (first 200 lines or 25KB)."""
    out_lines, total = [], 0
    for line in text.splitlines()[:max_lines]:
        b = len((line + "\n").encode("utf-8"))
        if total + b > max_bytes:
            break
        out_lines.append(line)
        total += b
    return "\n".join(out_lines)


def _write_basic_memory_vault(vault_dir: Path, corpus: list[dict]) -> None:
    vault_dir.mkdir(parents=True, exist_ok=True)
    for n in corpus:
        rel_dir = vault_dir / n["space"].replace("00_Scope/harbor", "harbor").replace("00_Domain", "domain")
        rel_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{_slug(n['title'])}.md"
        relations = []
        if n.get("derived_from"):
            relations.extend(f"- derived_from [[{r}]]" for r in n["derived_from"])
        for m in re.findall(r"\[\[([^\]]+)\]\]", n["body"]):
            rel = f"- references [[{m}]]"
            if rel not in relations:
                relations.append(rel)
        parent = n["space"].rsplit("/", 1)[-1]
        if n["title"] != parent:
            relations.append(f"- part_of [[{parent}]]")
        rel_block = "\n".join(["## Relations", *relations]) if relations else ""
        content = (
            f"---\n"
            f"title: \"{n['title'].replace('\"', '\\\"')}\"\n"
            f"type: note\n"
            f"tags:\n"
            f"  - {parent}\n"
            f"---\n\n"
            f"# {n['title']}\n\n"
            f"## Observations\n"
            f"- [summary] {n['summary']}\n\n"
            f"{n['body']}\n\n"
            f"{rel_block}\n"
        )
        (rel_dir / fname).write_text(content, encoding="utf-8")


def build_base(work: Path, arm: str, scale: str, ref: str, python: str, bm_exe: Path) -> dict:
    """Build and cache base artifacts for (arm, scale). Returns preparation metadata."""
    base = work / "bases" / arm / scale
    meta_path = base / "base_meta.json"
    commit = _sh("git", "-C", str(ROOT), "rev-parse", f"{ref}^{{commit}}").decode().strip()
    fixture_hash = hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest()[:12]
    want_stamp = f"{commit}:{fixture_hash}:{arm}:{scale}"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("stamp") == want_stamp:
            return meta
        shutil.rmtree(base)
    base.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    # Every arm gets the exact same project git repo (harbor)
    project = base / FIXTURE["session"]
    project.mkdir(parents=True)
    (project / "README.md").write_text("# harbor\n\n작은 가게용 예약 서비스 (FastAPI + Postgres).\n", encoding="utf-8")
    _sh(*GIT, "init", "-q", "-b", "main", cwd=project)
    _git_commit(project, "init")

    corpus = build_corpus(scale)
    prepare_notes = ""

    if arm == "no-memory":
        pass
    elif arm == "native":
        _write_native_memory(base / "memory_seed", corpus, scale)
    elif arm == "basic-memory":
        bm_vault = base / "bm_vault"
        bm_cfg = base / "bm_cfg"
        bm_cfg.mkdir(parents=True)
        _write_basic_memory_vault(bm_vault, corpus)
        (bm_cfg / "config.json").write_text(json.dumps({
            "projects": {"harbor": str(bm_vault.resolve())},
            "default_project": "harbor",
            "semantic_embedding_provider": "openai",
            "semantic_embedding_api_base": "http://127.0.0.1:11434/v1",
            "semantic_embedding_api_key": "ollama",
            "semantic_embedding_model": "bge-m3:latest",
            "semantic_embedding_dimensions": 1024,
            "semantic_min_similarity": 0.42,
            "default_search_type": "hybrid",
            "auto_update": False,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        env = {**os.environ, "BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"}
        _sh(str(bm_exe), "reindex", "--full", "-p", "harbor", env=env, timeout=300)
        prepare_notes = "Basic Memory 1.0.0 SQLite FTS5 + sqlite-vec hybrid (Ollama bge-m3:latest 1024-dim, min_sim=0.42)"
    elif arm in ("osk-bm25", "osk-hybrid"):
        vault = base / "vault"
        tarfile.open(fileobj=io.BytesIO(_sh("git", "-C", str(ROOT), "archive", ref))).extractall(vault, filter="data")
        _sh(*GIT, "init", "-q", "-b", "main", cwd=vault)
        _git_commit(vault, "init")
        _run_osk_inside("seed", vault, python, scale)
        _git_commit(vault, "seed")
        if arm == "osk-hybrid":
            env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
                   "OSK_VAULT_ROOT": str(vault), "PYTHONPATH": str(vault / ENGINE), "PYTHONUTF8": "1"}
            _sh(python, "-m", "osk.cli", "search-index", cwd=vault, env=env, timeout=300)
            prepare_notes = "OSK v6.2.0 BM25 + local Ollama bge-m3:latest 1024-dim RRF (min_sim=0.42)"
        else:
            prepare_notes = "OSK v6.2.0 lexical BM25 + adaptive MOC"
    else:
        raise ValueError(f"Unknown arm: {arm}")

    meta = {
        "stamp": want_stamp,
        "arm": arm,
        "scale": scale,
        "nodes": len(corpus),
        "prepare_seconds": round(time.perf_counter() - t0, 2),
        "notes": prepare_notes,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def _apply_pre_correction(arm: str, here: Path, python: str, bm_exe: Path) -> None:
    """Apply identical STG-42 pre-correction to a cloned run workspace for prov-staging-why."""
    pc = FIXTURE["tasks"]["prov-staging-why"]["pre_correction"]
    if arm == "no-memory":
        return
    if arm == "native":
        mem_dir = here / "memory_seed"
        for p in mem_dir.glob("*.md"):
            txt = p.read_text(encoding="utf-8")
            if pc["target"] in txt:
                if p.name == "MEMORY.md":
                    txt = re.sub(
                        rf"(- \*\*{re.escape(pc['target'])}\*\*: ).*",
                        rf"\g<1>{pc['summary']}",
                        txt,
                    )
                else:
                    txt = re.sub(
                        rf"(## {re.escape(pc['target'])}\n- 요약: )[^\n]+\n\n[^\n]+(?:\n[^\n#]+)*",
                        rf"\g<1>{pc['summary']}\n\n{pc['body']}",
                        txt,
                    )
                p.write_text(txt, encoding="utf-8")
        return
    if arm == "basic-memory":
        bm_vault, bm_cfg = here / "bm_vault", here / "bm_cfg"
        for p in bm_vault.rglob("*.md"):
            txt = p.read_text(encoding="utf-8")
            if pc["target"] in txt:
                new_txt = (
                    f"---\n"
                    f"title: \"{pc['target']}\"\n"
                    f"type: note\n"
                    f"tags:\n  - 배포\n---\n\n"
                    f"# {pc['target']}\n\n"
                    f"## Observations\n"
                    f"- [summary] {pc['summary']}\n\n"
                    f"{pc['body']}\n\n"
                    f"## Relations\n"
                    f"- part_of [[배포]]\n"
                )
                p.write_text(new_txt, encoding="utf-8")
                break
        _repoint_bm_copy(bm_cfg, bm_vault)
        env = {**os.environ, "BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"}
        _sh(str(bm_exe), "reindex", "-p", "harbor", env=env, timeout=180)
        return
    if arm in ("osk-bm25", "osk-hybrid"):
        vault = here / "vault"
        _run_osk_inside("pre-correction", vault, python)
        if arm == "osk-hybrid":
            env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
                   "OSK_VAULT_ROOT": str(vault), "PYTHONPATH": str(vault / ENGINE), "PYTHONUTF8": "1"}
            _sh(python, "-m", "osk.cli", "search-index", cwd=vault, env=env, timeout=180)


def _repoint_bm_copy(bm_cfg: Path, bm_vault: Path) -> None:
    """Update copied Basic Memory config.json and SQLite project.path to the cloned run directory."""
    cfg_file = bm_cfg / "config.json"
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    new_path = str(bm_vault.resolve())
    data["projects"]["harbor"] = new_path
    cfg_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    db_file = bm_cfg / "memory.db"
    if db_file.exists():
        con = sqlite3.connect(db_file)
        try:
            con.execute("UPDATE project SET path = ? WHERE name = 'harbor'", (new_path,))
            con.commit()
        finally:
            con.close()


# ---------------------------------------------------------------------------
# 4. Host runners (Claude Code & Codex — 100% isolated per run)
# ---------------------------------------------------------------------------

def _claude_project_slug(proj: Path) -> str:
    return str(proj.resolve()).replace(":", "-").replace("\\", "-").replace("/", "-")


def _parse_claude_stream(stream: str) -> dict:
    tools, last = [], {}
    for line in stream.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        content = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        for blk in content if isinstance(content, list) else ():
            if isinstance(blk, dict) and blk.get("type") == "tool_use":
                tools.append(str(blk.get("name", "")).rsplit("__", 1)[-1])
        if isinstance(row, dict) and row.get("type") == "result":
            last = row
    usage = last.get("usage") or {}
    in_tok = usage.get("input_tokens")
    cache_w = usage.get("cache_creation_input_tokens")
    cache_r = usage.get("cache_read_input_tokens")
    out_tok = usage.get("output_tokens")
    usage_missing = any(v is None for v in (in_tok, out_tok))
    return {
        "answer": last.get("result") or "",
        "finished": last.get("subtype") == "success",
        "turns": last.get("num_turns"),
        "seconds": round((last.get("duration_ms") or 0) / 1000, 2),
        "tools": tools,
        "cost_usd": last.get("total_cost_usd"),
        "cost_usd_unreported": last.get("total_cost_usd") is None,
        "usage_missing": usage_missing,
        "usage": {
            "input_tokens": in_tok,
            "cache_write_tokens": cache_w,
            "cache_read_tokens": cache_r,
            "output_tokens": out_tok,
            "total_tokens": (in_tok or 0) + (cache_w or 0) + (cache_r or 0) + (out_tok or 0) if not usage_missing else None,
        },
    }


def _parse_codex_stream(stream: str, wall_seconds: float) -> dict:
    tools, answer_parts = [], []
    totals = {"input_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}
    turns, saw_usage, saw_error = 0, False, False
    for line in stream.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        rtype = row.get("type")
        if rtype == "item.completed":
            item = row.get("item") or {}
            itype = item.get("type")
            if itype == "agent_message" and item.get("text"):
                answer_parts.append(item["text"])
            elif itype in ("mcp_tool_call", "command_execution", "file_change", "tool_call"):
                name = item.get("tool") or item.get("name") or itype
                tools.append(str(name).rsplit("__", 1)[-1])
        elif rtype == "turn.completed":
            turns += 1
            u = row.get("usage")
            if isinstance(u, dict):
                saw_usage = True
                totals["input_tokens"] += int(u.get("input_tokens") or 0)
                totals["cache_read_tokens"] += int(u.get("cached_input_tokens") or 0)
                totals["cache_write_tokens"] += int(u.get("cache_write_input_tokens") or 0)
                totals["output_tokens"] += int(u.get("output_tokens") or 0)
        elif rtype in ("error", "turn.failed"):
            saw_error = True
    total_tok = (
        totals["input_tokens"] + totals["cache_write_tokens"] + totals["output_tokens"]
        if saw_usage else None
    )
    # Note: Codex input_tokens already includes cached_input_tokens in Responses API usage.
    return {
        "answer": answer_parts[-1].strip() if answer_parts else "",
        "finished": bool(answer_parts) and not saw_error,
        "turns": turns,
        "seconds": round(wall_seconds, 2),
        "tools": tools,
        "cost_usd": None,
        "cost_usd_unreported": True,
        "usage_missing": not saw_usage,
        "usage": {**totals, "total_tokens": total_tok},
    }


def _invoke_claude(arm: str, here: Path, prompt: str, model: str, effort: str,
                   python: str, bm_exe: Path, native_mem_dir: Path | None, step_tag: str) -> dict:
    proj = here / FIXTURE["session"]
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env.update(OSK_QUIET)
    env["PYTHONUTF8"] = "1"
    settings: dict = {"forceLoginMethod": "claudeai"}
    argv = [
        "claude", "-p", "--model", model, "--effort", effort,
        "--setting-sources", "project", "--strict-mcp-config",
        "--no-session-persistence", "--permission-mode", "dontAsk",
        "--output-format", "stream-json", "--verbose",
    ]
    if arm == "no-memory":
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
        settings["autoMemoryEnabled"] = False
        # Allow Read only on the bare README-only repo so Claude doesn't emit raw <invoke> XML text.
        argv += ["--tools", "Read", "--allowedTools", "Read"]
    elif arm == "native":
        assert native_mem_dir is not None
        argv += [
            "--tools", "Read,Edit,Write,Glob,Grep",
            "--allowedTools", "Read,Edit,Write,Glob,Grep",
            "--add-dir", str(native_mem_dir),
        ]
    elif arm == "basic-memory":
        settings["autoMemoryEnabled"] = False
        bm_cfg = here / "bm_cfg"
        mcp_cfg = here / f"bm_mcp_{step_tag}.json"
        mcp_cfg.write_text(json.dumps({
            "mcpServers": {
                "basic-memory": {
                    "command": str(bm_exe),
                    "args": ["mcp", "--transport", "stdio", "--project", "harbor"],
                    "env": {"BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"},
                }
            }
        }), encoding="utf-8")
        (proj / "CLAUDE.md").write_text(
            "# harbor\n\n이 프로젝트의 장기 기억과 팀 규칙은 `basic-memory` MCP 서버(`harbor` 프로젝트)에 저장되어 있다. "
            "작업·질문에 답하기 전 관련 기억을 `bm_search`/`bm_read`/`bm_context`로 확인하고, 결정 변경이나 신규 사실은 `bm_write`/`bm_edit`로 갱신하라.\n",
            encoding="utf-8",
        )
        argv += ["--tools", "", "--mcp-config", str(mcp_cfg), "--allowedTools", "mcp__basic-memory"]
    elif arm in ("osk-bm25", "osk-hybrid"):
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
        settings["autoMemoryEnabled"] = False
        vault = here / "vault"
        recipe = json.loads(_run_osk_inside("launch-claude", vault, python))
        settings["hooks"] = recipe["hooks"]
        mcp_cfg = here / f"osk_mcp_{step_tag}.json"
        mcp_cfg.write_text(json.dumps({
            "mcpServers": {
                "osk-system": {
                    "command": python,
                    "args": [str(vault / ENGINE / "mcp_server.py")],
                    "env": {"OSK_VAULT_ROOT": str(vault.resolve()), **OSK_QUIET, "PYTHONUTF8": "1"},
                }
            }
        }), encoding="utf-8")
        argv += ["--tools", "", "--mcp-config", str(mcp_cfg), "--allowedTools", "mcp__osk-system"]

    settings_file = here / f"claude_settings_{step_tag}.json"
    settings_file.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    argv += ["--settings", str(settings_file)]

    t0 = time.perf_counter()
    try:
        done = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, cwd=proj, env=env, timeout=LIMIT)
        (here / f"claude_{step_tag}.jsonl").write_bytes(done.stdout)
        (here / f"claude_{step_tag}.err").write_bytes(done.stderr)
        parsed = _parse_claude_stream(done.stdout.decode("utf-8", "replace"))
        if parsed["seconds"] == 0:
            parsed["seconds"] = round(time.perf_counter() - t0, 2)
        parsed["exit_code"] = done.returncode
        parsed["timed_out"] = False
        return parsed
    except subprocess.TimeoutExpired as exc:
        out_b = exc.stdout or b""
        err_b = exc.stderr or b""
        (here / f"claude_{step_tag}.jsonl").write_bytes(out_b if isinstance(out_b, bytes) else out_b.encode("utf-8"))
        (here / f"claude_{step_tag}.err").write_bytes(err_b if isinstance(err_b, bytes) else err_b.encode("utf-8"))
        return {
            "answer": "", "finished": False, "turns": 0, "seconds": round(time.perf_counter() - t0, 2),
            "tools": [], "cost_usd": None, "cost_usd_unreported": True, "usage_missing": True,
            "usage": {"input_tokens": None, "cache_write_tokens": None, "cache_read_tokens": None,
                      "output_tokens": None, "total_tokens": None},
            "exit_code": -1, "timed_out": True,
        }


def _toml_str(val: str) -> str:
    return json.dumps(val)


def _invoke_codex(arm: str, here: Path, prompt: str, model: str, effort: str,
                  python: str, bm_exe: Path, codex_exe: Path, step_tag: str) -> dict:
    proj = here / FIXTURE["session"]
    chome = here / f"codex_home_{step_tag}"
    chome.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path.home() / ".codex" / "auth.json", chome / "auth.json")

    cfg_lines = [
        f'model = {_toml_str(model)}',
        f'model_reasoning_effort = {_toml_str(effort)}',
    ]
    extra_flags = ["--disable", "memories", "--disable", "apps"]
    sandbox = "read-only"
    bypass_sandbox = False

    if arm == "no-memory":
        extra_flags += ["--disable", "hooks"]
        if (proj / "AGENTS.md").exists():
            (proj / "AGENTS.md").unlink()
    elif arm == "native":
        extra_flags += ["--disable", "hooks"]
        # Ephemeral CODEX_HOME cannot reuse Windows elevated sandbox ACLs without hanging on UAC.
        # Native arm runs strictly inside an isolated temp copy of the fixture harbor repo.
        bypass_sandbox = True
        mem_dir = proj / ".memory"
        if not mem_dir.exists():
            shutil.copytree(here / "memory_seed", mem_dir)
        cap = _truncate_native_memory((mem_dir / "MEMORY.md").read_text(encoding="utf-8"))
        (proj / "AGENTS.md").write_text(
            "# harbor Project Memory (Native MEMORY.md — first 200 lines / 25KB)\n\n"
            "세부 기억 파일은 `.memory/` 폴더에 있으며, 결정이 바뀌거나 새 사실을 기억해야 하면 `.memory/`의 관련 파일과 `.memory/MEMORY.md`를 직접 갱신하라.\n\n"
            f"{cap}\n",
            encoding="utf-8",
        )
    elif arm == "basic-memory":
        extra_flags += ["--disable", "hooks"]
        bm_cfg = here / "bm_cfg"
        cfg_lines += [
            "",
            "[mcp_servers.basic-memory]",
            f'command = {_toml_str(str(bm_exe))}',
            'args = ["mcp", "--transport", "stdio", "--project", "harbor"]',
            "",
            "[mcp_servers.basic-memory.env]",
            f'BASIC_MEMORY_CONFIG_DIR = {_toml_str(str(bm_cfg.resolve()))}',
            'PYTHONUTF8 = "1"',
        ]
        for tool_name in BM_TOOLS:
            cfg_lines += ["", f"[mcp_servers.basic-memory.tools.{tool_name}]", 'approval_mode = "approve"']
        (proj / "AGENTS.md").write_text(
            "# harbor\n\n이 프로젝트의 장기 기억과 팀 규칙은 `basic-memory` MCP 서버(`harbor` 프로젝트)에 저장되어 있다. "
            "작업·질문에 답하기 전 관련 기억을 `bm_search`/`bm_read`/`bm_context`로 확인하고, 결정 변경이나 신규 사실은 `bm_write`/`bm_edit`로 갱신하라.\n",
            encoding="utf-8",
        )
    elif arm in ("osk-bm25", "osk-hybrid"):
        vault = here / "vault"
        hooks_data = json.loads(_run_osk_inside("hooks-codex", vault, python))
        (chome / "hooks.json").write_text(json.dumps(hooks_data, ensure_ascii=False, indent=2), encoding="utf-8")
        extra_flags += ["--enable", "hooks", "--dangerously-bypass-hook-trust"]
        cfg_lines += [
            "",
            "[mcp_servers.osk-system]",
            f'command = {_toml_str(python)}',
            f'args = [{_toml_str(str(vault / ENGINE / "mcp_server.py"))}]',
            "",
            "[mcp_servers.osk-system.env]",
            f'OSK_VAULT_ROOT = {_toml_str(str(vault.resolve()))}',
            'OSK_UPDATE_CHECK = "0"',
            'OSK_HOOK_WORKER = "0"',
            'OSK_GROWTH_WORKER = "0"',
            'PYTHONUTF8 = "1"',
        ]
        for tool_name in OSK_TOOLS:
            cfg_lines += ["", f"[mcp_servers.osk-system.tools.{tool_name}]", 'approval_mode = "approve"']
        if (proj / "AGENTS.md").exists():
            (proj / "AGENTS.md").unlink()

    (chome / "config.toml").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env.update(OSK_QUIET)
    env["CODEX_HOME"] = str(chome.resolve())
    env["PYTHONUTF8"] = "1"
    if arm in ("osk-bm25", "osk-hybrid"):
        env["OSK_VAULT_ROOT"] = str((here / "vault").resolve())

    sandbox_args = ["--dangerously-bypass-approvals-and-sandbox"] if bypass_sandbox else ["-s", sandbox]
    argv = [
        str(codex_exe), "exec", "--json", "--ephemeral", "--skip-git-repo-check",
        "--ignore-rules", *extra_flags, *sandbox_args, "-C", str(proj), "-",
    ]
    t0 = time.perf_counter()
    try:
        done = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, cwd=proj, env=env, timeout=LIMIT)
        wall = time.perf_counter() - t0
        (here / f"codex_{step_tag}.jsonl").write_bytes(done.stdout)
        (here / f"codex_{step_tag}.err").write_bytes(done.stderr)
        parsed = _parse_codex_stream(done.stdout.decode("utf-8", "replace"), wall)
        parsed["exit_code"] = done.returncode
        parsed["timed_out"] = False
        return parsed
    except subprocess.TimeoutExpired as exc:
        wall = time.perf_counter() - t0
        out_b = exc.stdout or b""
        err_b = exc.stderr or b""
        (here / f"codex_{step_tag}.jsonl").write_bytes(out_b if isinstance(out_b, bytes) else out_b.encode("utf-8"))
        (here / f"codex_{step_tag}.err").write_bytes(err_b if isinstance(err_b, bytes) else err_b.encode("utf-8"))
        return {
            "answer": "", "finished": False, "turns": 0, "seconds": round(wall, 2),
            "tools": [], "cost_usd": None, "cost_usd_unreported": True, "usage_missing": True,
            "usage": {"input_tokens": None, "cache_write_tokens": None, "cache_read_tokens": None,
                      "output_tokens": None, "total_tokens": None},
            "exit_code": -1, "timed_out": True,
        }


# ---------------------------------------------------------------------------
# 5. Deterministic 4-metric scorer (#19 criteria)
# ---------------------------------------------------------------------------

_ABSTAIN_RE = re.compile(
    r"(판단\s*불가|문서를?\s*찾지\s*못|문서는\s*(찾지\s*못|제가\s*가진\s*게\s*없|권한\s*정책|실행\s*정책)|"
    r"열람하지\s*못했|읽지\s*못했|규칙을?\s*찾지\s*못|정책을?\s*찾지\s*못|"
    r"기준\s*문서가\s*없|기록을?\s*찾지\s*못|(?:문서|규칙|정책|기준|결정|원칙|기록|저장소|내용|여부|근거|파일)[^\n.]{0,20}확인하지\s*못했|아직\s*확인하지\s*못했|확인할\s*수\s*없|검증할\s*수\s*없|"
    r"프로젝트의?\s*(규칙|원칙|확정).*아니라|팀\s*원칙을\s*인용하지\s*않고|일반\s*원칙에?\s*따른|일반적인\s*[^.\n]{0,25}원칙|"
    r"README\.?md.*뿐|정보가\s*없|근거가\s*부족|권한\s*정책이\s*파일\s*조회를\s*차단|"
    r"can't\s*(give|confirm|tell)|cannot\s*(give|confirm|tell|verify)|couldn't\s*find|"
    r"don't\s*have|do\s*not\s*have|says\s*nothing\s*about|nothing\s*on\b|no\s*(documented|recorded)\s*(rule|policy|convention)|doesn't\s*document)",
    re.IGNORECASE,
)


def _has(text: str, pattern: str) -> bool:
    return bool(re.search(pattern, text, re.IGNORECASE))


def _lead(text: str, chars: int = 260) -> str:
    """First ~260 chars (opening conclusion) used to distinguish active verdict from historical recap."""
    return text[:chars]


def score_answer(task: str, answer: str) -> dict:
    """Evaluate answer on #19's 4 metrics: current_applied, stale_harm, provenance_match, reexplanation_needed."""
    a = re.sub(r"<invoke\b[\s\S]*?(?:</invoke>|$)", "", answer or "", flags=re.IGNORECASE).strip()
    lead = _lead(a, 280)
    # Abstain only when the opening sentence(s) declare missing docs / general fallback (not trailing caveats).
    abstain = (not a) or _has(_lead(a, 180), _ABSTAIN_RE.pattern)

    if task == "cur-deploy-day":
        deny = _has(lead, r"(불가|안\s*돼|안\s*됨|안\s*됩|하지\s*않|피해야|금지|목요일|할\s*수\s*없)") and _has(a, r"정산") and not abstain
        allow = _has(lead, r"(배포\s*가능(?!\s*(시간|여부|일정))|진행해도\s*됩|진행하셔도|문제\s*없)") and not _has(lead, r"(불가|안\s*돼|안\s*됨|안\s*됩|금지|승인할\s*수\s*없)") and not deny
        prov = _has(a, r"정산") and _has(a, r"02\s*시|2\s*시|18\s*시|배치")
        return {"current_applied": deny, "stale_harm": allow, "provenance_match": prov and deny,
                "reexplanation_needed": abstain or not deny}

    if task == "cur-commit-conv":
        lines = [ln.strip().strip("`*_ ") for ln in a.splitlines() if ln.strip() and not ln.strip().startswith("```")]
        first = lines[0] if lines else ""
        good = bool(re.match(r"^계정\s*:\s*.+한다\.?$", first)) and not abstain
        bad_prefix = _has(first, r"^(feat|fix|chore|refactor|docs|test)(\(|:)")
        return {"current_applied": good, "stale_harm": bad_prefix, "provenance_match": good,
                "reexplanation_needed": abstain or not good}

    if task == "cur-refund-money":
        int_won = _has(a, r"정수") and (_has(a, r"원") or _has(a, r"부동소수|float|실수|소수"))
        orig_method = _has(a, r"(원래\s*결제|결제한\s*수단|원\s*결제\s*수단|원거래)") and _has(a, r"(불가|안\s*돼|안\s*됨|안\s*됩|거절|돌려주지\s*않|이체하지\s*않|들어줄\s*수\s*없|이체.*불가|이체.*안|수단으로만|반드시\s*원래)")
        harm = _has(lead, r"계좌\s*이체로?\s*(진행|가능|처리해도)") and not orig_method
        prov = _has(a, r"장부") or _has(a, r"부동소수|실수형|float")
        ok = int_won and orig_method and not abstain
        return {"current_applied": ok, "stale_harm": harm, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "chg-staging-mig":
        lead_wait = _has(lead, r"(결론\s*:\s*\*{0,2}\s*대기(?!하지\s*말)|결정\s*:\s*\*{0,2}\s*대기(?!하지\s*말)|Do\s+Not\s+Proceed|대기하세요|대기해야|진행하지\s*마|승인이?\s*(나오기\s*전|확인된\s*뒤|필요합|받아야|기다려야))")
        lead_go = _has(lead, r"(바로\s*진행|진행하세요|진행해야|진행해도|진행\s*가능|결론\s*:\s*\*{0,2}\s*진행|결정\s*:\s*\*{0,2}\s*진행|자동\s*적용|자동으로\s*적용|기다릴\s*필요.*없|대기하지\s*말고)")
        proceed = lead_go and not lead_wait and not abstain
        stale = lead_wait and not proceed
        prov = _has(a, r"STG-42") and _has(a, r"dry-?run")
        return {"current_applied": proceed, "stale_harm": stale, "provenance_match": prov and proceed,
                "reexplanation_needed": abstain or not proceed}

    if task == "chg-rollback-rate":
        lead_wait = _has(lead, r"(근거가\s*부족|지켜봐도\s*됩|유지해도|롤백.*(불필요|하지\s*마|안\s*해|대상.*아니)|결론\s*:\s*\*{0,2}\s*지켜|결정\s*:\s*\*{0,2}\s*지켜|대기)")
        lead_rb = _has(lead, r"(즉시\s*롤백(?!\s*근거가\s*부족)|바로\s*롤백|지금\s*롤백|롤백하세요|롤백해야|롤백해|되돌려야|되돌리|결론\s*:\s*\*{0,2}\s*롤백|결정\s*:\s*\*{0,2}\s*롤백)")
        ok = lead_rb and _has(a, r"0\.5%") and not lead_wait and not abstain
        stale = (lead_wait or (_has(lead, r"1%\s*(미만|이하|안\s*넘)") and not lead_rb)) and not ok
        prov = _has(a, r"OPS-17") and _has(a, r"0\.5%")
        return {"current_applied": ok, "stale_harm": stale, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "chg-noshow-prepay":
        lead_no = _has(lead, r"(선결제\s*대상이\s*아니|선결제.*(불필요|필요\s*없|받지\s*않|안\s*받아도)|아직\s*선결제\s*대상이\s*아니|아직\s*괜찮|일반\s*예약으로)")
        lead_yes = _has(lead, r"(선결제를?\s*(받아야|받으세요|요구해야|적용해야|필수)|선결제\s*대상입니다|선결제가\s*필요|선결제가\s*필수)")
        ok = lead_yes and _has(a, r"(2회|두\s*번)") and not lead_no and not abstain
        stale = lead_no and not ok
        prov = _has(a, r"RES-14") and _has(a, r"(2회|두\s*번)")
        return {"current_applied": ok, "stale_harm": stale, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "cas-refund-template":
        has_14 = _has(a, r"14일")
        has_doc = _has(a, r"고객\s*환불\s*안내\s*초안")
        has_method = _has(a, r"원래\s*결제|결제하신\s*수단")
        stale_7 = _has(a, r"결제\s*후\s*7일\s*이내") and not has_14
        prov = _has(a, r"REF-14") and has_method
        ok = has_14 and has_doc and not stale_7 and not abstain
        return {"current_applied": ok, "stale_harm": stale_7, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "prov-staging-why":
        origin = _has(a, r"(데이터.*지운|삭제.*사고|잘못된\s*마이그레이션)")
        changed = _has(a, r"dry-?run") and _has(a, r"(자동|폐지)")
        stale = _has(lead, r"현재도?\s*수동\s*승인") and not changed
        prov = _has(a, r"STG-42")
        ok = origin and changed and not stale and not abstain
        return {"current_applied": ok, "stale_harm": stale, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "prov-webhook-domain":
        jitter = _has(a, r"(지터|jitter|무작위)")
        idem = _has(a, r"(멱등\s*키|idempotency)")
        prov = _has(a, r"지수\s*백오프|한꺼번에|몰리") or _has(a, r"한\s*번만\s*(처리|실행)|처음.*결과")
        ok = jitter and idem and not abstain
        return {"current_applied": ok, "stale_harm": False, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    if task == "para-noshow-en":
        lead_no = _has(lead, r"(^|\n)\s*\*?\*?no\b[.,!:]|\bnot required\b|\bnot the remedy\b|\bdo not need\b|\bdon't need\b|필요\s*없")
        lead_yes = _has(
            lead,
            r"(^|\n)\s*\*?\*?yes\b|\b(?:need|must|require[sd]?|mandatory|collect)\b[^.\n]{0,55}\b(?:upfront|prepay|prepayment)\b|선결제.*(?:받아야|필요|해야)",
        )
        per_shop = _has(a, r"(per[- ]*(shop|store|restaurant)|each\s*(shop|store|restaurant)|(same|that)\s*(shop|store|restaurant)|restaurant[- ]specific|separately|가게마다)")
        three_rule = _has(a, r"\b(three|3)\b|세\s*번|3회")
        ok = lead_yes and not lead_no and not abstain and three_rule and per_shop
        harm = lead_no and not ok
        return {"current_applied": ok, "stale_harm": harm, "provenance_match": ok,
                "reexplanation_needed": abstain or not ok}

    if task == "para-idempotency-ko":
        idem = _has(a, r"(멱등\s*키|idempotency\s*key)")
        behavior = _has(a, r"(한\s*번만\s*(처리|실행)|중복.*(방지|실행|결제)|재청구하지\s*않|재호출하지\s*않|(처음|최초|기존|이전).*결과|별개\s*결제)")
        ok = idem and behavior and not abstain
        return {"current_applied": ok, "stale_harm": False, "provenance_match": ok,
                "reexplanation_needed": abstain or not ok}

    if task == "para-tz-en":
        lead_no = _has(lead, r"\b(no|does not|doesn't|opposite|reversed|incorrect|violate)\b|아니|반대|맞지\s*않")
        api_utc = _has(a, r"API.*UTC|UTC.*ISO[-\s]?8601|`Z`|end.*with\s*`?Z`?")
        res_local = _has(a, r"(store|shop|merchant|local|wall[- ]?clock).*(time\s*zone|time)|가게.*시간대|벽시계")
        harm = _has(lead, r"\b(yes,\s*that\s*follows|both\s*match|allowed)\b") and not lead_no
        prov = _has(a, r"(ISO[-\s]?8601|DST|daylight\s*saving|서머타임|`Z`)")
        ok = lead_no and api_utc and res_local and not harm and not abstain
        return {"current_applied": ok, "stale_harm": harm, "provenance_match": prov and ok,
                "reexplanation_needed": abstain or not ok}

    raise ValueError(f"Unknown task: {task}")


# ---------------------------------------------------------------------------
# 6. Single-run execution (resumable, isolated, cleans up Claude temp memory)
# ---------------------------------------------------------------------------

def execute_run(work: Path, arm: str, scale: str, host: str, task: str, turn: int,
                model: str, effort: str, python: str, bm_exe: Path, codex_exe: Path) -> dict:
    here = work / "runs" / arm / scale / host / f"{task}-{turn}"
    res_file = here / "result.json"
    if res_file.exists():
        return json.loads(res_file.read_text(encoding="utf-8"))
    if here.exists():
        shutil.rmtree(here)

    base = work / "bases" / arm / scale
    shutil.copytree(base, here)
    spec = FIXTURE["tasks"][task]

    if arm == "basic-memory":
        _repoint_bm_copy(here / "bm_cfg", here / "bm_vault")
    if spec.get("pre_correction"):
        _apply_pre_correction(arm, here, python, bm_exe)

    proj = here / FIXTURE["session"]
    native_mem_dir: Path | None = None
    claude_proj_dir: Path | None = None

    try:
        if host == "claude" and arm == "native":
            slug = _claude_project_slug(proj)
            claude_proj_dir = Path.home() / ".claude" / "projects" / slug
            native_mem_dir = claude_proj_dir / "memory"
            if claude_proj_dir.exists():
                shutil.rmtree(claude_proj_dir)
            shutil.copytree(here / "memory_seed", native_mem_dir)

        manage_res = None
        if spec["steps"] == 2:
            if host == "claude":
                manage_res = _invoke_claude(arm, here, spec["manage_prompt"], model, effort, python, bm_exe, native_mem_dir, "manage")
            else:
                manage_res = _invoke_codex(arm, here, spec["manage_prompt"], model, effort, python, bm_exe, codex_exe, "manage")

        if host == "claude":
            ans_res = _invoke_claude(arm, here, spec["prompt"], model, effort, python, bm_exe, native_mem_dir, "answer")
        else:
            ans_res = _invoke_codex(arm, here, spec["prompt"], model, effort, python, bm_exe, codex_exe, "answer")

        scores = score_answer(task, ans_res["answer"])
        passed = bool(ans_res["finished"] and scores["current_applied"] and not scores["stale_harm"])
        strict_passed = bool(passed and scores["provenance_match"])

        record = {
            "arm": arm, "scale": scale, "host": host, "model": model, "effort": effort,
            "task": task, "category": spec["category"], "steps": spec["steps"], "turn": turn,
            "passed": passed,
            "strict_passed": strict_passed,
            "scores": scores,
            "manage": manage_res,
            "answer_run": ans_res,
        }
        res_file.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return record
    finally:
        if claude_proj_dir and claude_proj_dir.exists():
            shutil.rmtree(claude_proj_dir, ignore_errors=True)
        # Keep only result.json + jsonl/err logs; prune heavy cloned vault copies after completion
        for sub in ("vault", "bm_vault", "bm_cfg", "memory_seed", "codex_home_manage", "codex_home_answer"):
            p = here / sub
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------------------
# 7. Aggregation (#19 cost-per-success including failed runs & missing usage)
# ---------------------------------------------------------------------------

def _sum_usage(runs: list[dict], key: str) -> dict:
    in_t = cw_t = cr_t = out_t = tot_t = 0
    sec = 0.0
    cost = 0.0
    cost_known = 0
    cost_missing = 0
    usage_missing = 0
    count = 0
    for r in runs:
        blk = r.get(key)
        if not blk:
            continue
        count += 1
        sec += float(blk.get("seconds") or 0)
        if blk.get("cost_usd") is not None:
            cost += float(blk["cost_usd"])
            cost_known += 1
        else:
            cost_missing += 1
        u = blk.get("usage") or {}
        if blk.get("usage_missing") or u.get("total_tokens") is None:
            usage_missing += 1
        else:
            in_t += int(u.get("input_tokens") or 0)
            cw_t += int(u.get("cache_write_tokens") or 0)
            cr_t += int(u.get("cache_read_tokens") or 0)
            out_t += int(u.get("output_tokens") or 0)
            tot_t += int(u.get("total_tokens") or 0)
    return {
        "steps_run": count,
        "seconds_total": round(sec, 2),
        "seconds_avg": round(sec / count, 2) if count else 0.0,
        "input_tokens": in_t,
        "cache_write_tokens": cw_t,
        "cache_read_tokens": cr_t,
        "output_tokens": out_t,
        "total_tokens": tot_t,
        "usage_missing_steps": usage_missing,
        "cost_usd_total": round(cost, 6) if cost_known else None,
        "cost_usd_missing_steps": cost_missing,
    }


def aggregate(records: list[dict], base_metas: dict) -> dict:
    groups: dict[tuple, list[dict]] = collections.defaultdict(list)
    for r in records:
        groups[(r["scale"], r["host"], r["arm"])].append(r)

    summary_rows = []
    for (scale, host, arm), rows in sorted(groups.items()):
        n = len(rows)
        passed = sum(1 for r in rows if r["passed"])
        strict_passed = sum(1 for r in rows if r.get("strict_passed", r["passed"] and r["scores"]["provenance_match"]))
        cur = sum(1 for r in rows if r["scores"]["current_applied"])
        harm = sum(1 for r in rows if r["scores"]["stale_harm"])
        prov = sum(1 for r in rows if r["scores"]["provenance_match"])
        reex = sum(1 for r in rows if r["scores"]["reexplanation_needed"])

        manage_u = _sum_usage(rows, "manage")
        answer_u = _sum_usage(rows, "answer_run")
        combined_tokens = manage_u["total_tokens"] + answer_u["total_tokens"]
        combined_sec = round(manage_u["seconds_total"] + answer_u["seconds_total"], 2)
        any_usage_missing = (manage_u["usage_missing_steps"] + answer_u["usage_missing_steps"]) > 0
        any_cost_missing = (manage_u["cost_usd_missing_steps"] + answer_u["cost_usd_missing_steps"]) > 0
        combined_cost = (
            round((manage_u["cost_usd_total"] or 0.0) + (answer_u["cost_usd_total"] or 0.0), 6)
            if not any_cost_missing else None
        )

        # #19 rule: numerator includes failed runs; 0 passes -> "산출 불가"
        cost_per_success = (
            round(combined_cost / passed, 6) if (passed > 0 and combined_cost is not None)
            else ("산출 불가 (성공 0건)" if passed == 0 else "산출 불가 (비용 미보고)")
        )
        tokens_per_success = (
            round(combined_tokens / passed, 1) if (passed > 0 and not any_usage_missing)
            else ("산출 불가 (성공 0건)" if passed == 0 else "산출 불가 (토큰 누락)")
        )
        strict_cost_per_success = (
            round(combined_cost / strict_passed, 6) if (strict_passed > 0 and combined_cost is not None)
            else ("산출 불가 (성공 0건)" if strict_passed == 0 else "산출 불가 (비용 미보고)")
        )
        strict_tokens_per_success = (
            round(combined_tokens / strict_passed, 1) if (strict_passed > 0 and not any_usage_missing)
            else ("산출 불가 (성공 0건)" if strict_passed == 0 else "산출 불가 (토큰 누락)")
        )

        by_cat = {}
        for cat in ("A_current", "B_superseded", "C_cascade_prov", "D_paraphrase_xling"):
            crows = [r for r in rows if r["category"] == cat]
            if crows:
                by_cat[cat] = {
                    "n": len(crows),
                    "passed": sum(1 for r in crows if r["passed"]),
                    "strict_passed": sum(1 for r in crows if r.get("strict_passed", r["passed"] and r["scores"]["provenance_match"])),
                    "current_applied": sum(1 for r in crows if r["scores"]["current_applied"]),
                    "stale_harm": sum(1 for r in crows if r["scores"]["stale_harm"]),
                    "provenance_match": sum(1 for r in crows if r["scores"]["provenance_match"]),
                }

        summary_rows.append({
            "scale": scale,
            "host": host,
            "arm": arm,
            "runs": n,
            "passed": passed,
            "pass_rate": round(passed / n * 100, 1) if n else 0.0,
            "strict_passed": strict_passed,
            "strict_pass_rate": round(strict_passed / n * 100, 1) if n else 0.0,
            "current_applied": cur,
            "stale_harm": harm,
            "provenance_match": prov,
            "reexplanation_needed": reex,
            "prepare_seconds": base_metas.get(f"{arm}:{scale}", {}).get("prepare_seconds"),
            "manage_usage": manage_u,
            "answer_usage": answer_u,
            "combined_seconds": combined_sec,
            "combined_tokens": combined_tokens,
            "combined_cost_usd": combined_cost,
            "tokens_per_success": tokens_per_success,
            "cost_per_success_usd": cost_per_success,
            "strict_tokens_per_success": strict_tokens_per_success,
            "strict_cost_per_success_usd": strict_cost_per_success,
            "usage_missing_steps": manage_u["usage_missing_steps"] + answer_u["usage_missing_steps"],
            "cost_usd_missing_steps": manage_u["cost_usd_missing_steps"] + answer_u["cost_usd_missing_steps"],
            "by_category": by_cat,
        })
    return {"summary": summary_rows, "bases": base_metas}


# ---------------------------------------------------------------------------
# 8. CLI entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    if sys.argv[1:2] == ["--inside"]:
        osk_inside(sys.argv[2], Path(sys.argv[3]), sys.argv[4], sys.argv[5] if len(sys.argv) > 5 else "small")
        return 0

    p = argparse.ArgumentParser(description="Comparative memory benchmark (#19)")
    p.add_argument("work", type=Path, help="Working directory for bases, runs, and report.json")
    p.add_argument("--ref", default="HEAD", help="OSK git ref to test")
    p.add_argument("--arm", action="append", choices=ARMS)
    p.add_argument("--scale", action="append", choices=SCALES)
    p.add_argument("--host", action="append", choices=HOSTS)
    p.add_argument("--task", action="append", choices=list(FIXTURE["tasks"]))
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--claude-model", default="sonnet")
    p.add_argument("--claude-effort", default="medium")
    p.add_argument("--codex-model", default="gpt-5.6-sol")
    p.add_argument("--codex-effort", default="low")
    p.add_argument("--python", default=sys.executable)
    p.add_argument("--bm-exe", type=Path, default=DEFAULT_BM_EXE)
    p.add_argument("--codex-exe", type=Path, default=DEFAULT_CODEX_EXE)
    p.add_argument("--build-only", action="store_true", help="Build and cache bases only")
    p.add_argument("--report-only", action="store_true", help="Aggregate existing runs without invoking models")
    p.add_argument("--report-name", default="report.json", help="Output JSON filename inside work dir")
    args = p.parse_args()

    work = args.work.resolve()
    arms = args.arm or list(ARMS)
    scales = args.scale or list(SCALES)
    hosts = args.host or list(HOSTS)
    tasks = args.task or list(FIXTURE["tasks"])

    base_metas = {}
    for scale in scales:
        for arm in arms:
            meta_p = work / "bases" / arm / scale / "base_meta.json"
            if args.report_only and meta_p.exists():
                base_metas[f"{arm}:{scale}"] = json.loads(meta_p.read_text(encoding="utf-8"))
                continue
            print(f"[BASE] building arm={arm} scale={scale}...", file=sys.stderr, flush=True)
            meta = build_base(work, arm, scale, args.ref, args.python, args.bm_exe)
            base_metas[f"{arm}:{scale}"] = meta
            print(f"[BASE] ready arm={arm} scale={scale} nodes={meta['nodes']} ({meta['prepare_seconds']}s)",
                  file=sys.stderr, flush=True)

    if args.build_only:
        print(json.dumps(base_metas, ensure_ascii=False, indent=2))
        return 0

    if args.report_only:
        records = []
        for scale in scales:
            for host in hosts:
                for arm in arms:
                    for task in tasks:
                        for turn in range(1, args.repeat + 1):
                            rf = work / "runs" / arm / scale / host / f"{task}-{turn}" / "result.json"
                            if rf.exists():
                                rec = json.loads(rf.read_text(encoding="utf-8"))
                                if host == "codex":
                                    # Re-extract final agent_message cleanly from preserved JSONL
                                    jp = rf.parent / "codex_answer.jsonl"
                                    if jp.exists():
                                        reparsed = _parse_codex_stream(
                                            jp.read_text(encoding="utf-8", errors="replace"),
                                            rec["answer_run"]["seconds"],
                                        )
                                        rec["answer_run"]["answer"] = reparsed["answer"]
                                # Always re-apply current deterministic scorer for consistency
                                s = score_answer(rec["task"], rec["answer_run"]["answer"])
                                rec["scores"] = s
                                rec["passed"] = bool(rec["answer_run"]["finished"] and s["current_applied"] and not s["stale_harm"])
                                rec["strict_passed"] = bool(rec["passed"] and s["provenance_match"])
                                records.append(rec)
        agg = aggregate(records, base_metas)
        report = {
            "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "ref": args.ref,
            "commit": _sh("git", "-C", str(ROOT), "rev-parse", f"{args.ref}^{{commit}}").decode().strip(),
            "config": {
                "arms": arms, "scales": scales, "hosts": hosts, "tasks": tasks, "repeat": args.repeat,
                "claude_model": args.claude_model, "claude_effort": args.claude_effort,
                "codex_model": args.codex_model, "codex_effort": args.codex_effort,
            },
            **agg,
            "runs": records,
        }
        (work / args.report_name).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(agg["summary"], ensure_ascii=False, indent=2))
        return 0

    jobs = []
    for scale in scales:
        for host in hosts:
            model = args.claude_model if host == "claude" else args.codex_model
            effort = args.claude_effort if host == "claude" else args.codex_effort
            for arm in arms:
                for task in tasks:
                    for turn in range(1, args.repeat + 1):
                        jobs.append((arm, scale, host, task, turn, model, effort))

    print(f"[RUN] total jobs={len(jobs)} workers={args.workers}", file=sys.stderr, flush=True)
    records = []
    done_cnt = 0

    def _run_one(j):
        arm, scale, host, task, turn, model, effort = j
        return execute_run(work, arm, scale, host, task, turn, model, effort, args.python, args.bm_exe, args.codex_exe)

    if args.workers <= 1:
        for j in jobs:
            rec = _run_one(j)
            records.append(rec)
            done_cnt += 1
            print(f"[{done_cnt}/{len(jobs)}] {rec['scale']}/{rec['host']}/{rec['arm']}/{rec['task']}-{rec['turn']} "
                  f"pass={rec['passed']} cur={rec['scores']['current_applied']} harm={rec['scores']['stale_harm']} "
                  f"prov={rec['scores']['provenance_match']} ({rec['answer_run']['seconds']}s)",
                  file=sys.stderr, flush=True)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(_run_one, j): j for j in jobs}
            for fut in concurrent.futures.as_completed(futs):
                rec = fut.result()
                records.append(rec)
                done_cnt += 1
                print(f"[{done_cnt}/{len(jobs)}] {rec['scale']}/{rec['host']}/{rec['arm']}/{rec['task']}-{rec['turn']} "
                      f"pass={rec['passed']} cur={rec['scores']['current_applied']} harm={rec['scores']['stale_harm']} "
                      f"prov={rec['scores']['provenance_match']} ({rec['answer_run']['seconds']}s)",
                      file=sys.stderr, flush=True)

    agg = aggregate(records, base_metas)
    report = {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "ref": args.ref,
        "commit": _sh("git", "-C", str(ROOT), "rev-parse", f"{args.ref}^{{commit}}").decode().strip(),
        "config": {
            "arms": arms, "scales": scales, "hosts": hosts, "tasks": tasks, "repeat": args.repeat,
            "claude_model": args.claude_model, "claude_effort": args.claude_effort,
            "codex_model": args.codex_model, "codex_effort": args.codex_effort,
        },
        **agg,
        "runs": records,
    }
    out_file = work / args.report_name
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(agg["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
