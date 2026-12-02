#!/usr/bin/env python3
"""Issue #19 v2 Comparative Memory Benchmark Harness (Astra 6.2 xhigh Specification).

Compares 5 arms (`no-memory`, `native`, `basic-memory`, `osk-bm25`, `osk-hybrid`) across:
  - 2 hosts fixed from v1: Claude Code (`claude-sonnet-5-5`, effort `medium`) &
    Codex CLI (`gpt-5.6-sol`, effort `low`)
  - 2 independent re-seeded worlds (`W0`, `W1`)
  - 2 nested scales (`512` strict subset of `1536` logical nodes; 16 tasks at 1536 + 4 paired tasks at 512)
  - Total planned: 400 runs / 580 user turns (or 200 runs / 290 turns with `--world W0`)

Usage:
    python benchmarks/compare_v2.py C:\\osk-bench-19-v2 --smoke
    python benchmarks/compare_v2.py C:\\osk-bench-19-v2 --build-only
    python benchmarks/compare_v2.py C:\\osk-bench-19-v2 --workers 3
    python benchmarks/compare_v2.py C:\\osk-bench-19-v2 --report-only
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
from contextlib import closing
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
ROOT = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import compare_v2_corpus as v2c
import compare_v2_scorer as v2s

ENGINE = Path("_governance/_engine")
ARMS = ("no-memory", "native", "basic-memory", "osk-bm25", "osk-hybrid")
HOSTS = ("claude", "codex")
WORLDS = ("W0", "W1")
SCALES = (512, 1536)
PAIRED_512_TASKS = ("A1", "B1", "D1", "F1")

DEFAULT_BM_EXE = Path.home() / ".osk-bench-bm" / "Scripts" / "basic-memory.exe"
DEFAULT_CODEX_EXE = Path(
    r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0\app\resources\codex.exe"
)

TURN_LIMIT = 60  # Astra Section 3: 60s wall-clock cap per turn
MAX_MODEL_TOOLS = 12  # Astra Section 3: max 12 model-initiated tool calls per turn
DEFAULT_CLAUDE_BUDGET_USD = 25.0
DEFAULT_CODEX_INPUT_BUDGET = 60_000_000
DEFAULT_WALL_CAP_SECONDS = 75 * 60

GIT = ("git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid")
DATED = {"GIT_AUTHOR_DATE": "2026-12-01T00:00:00+09:00", "GIT_COMMITTER_DATE": "2026-12-01T00:00:00+09:00"}
SCRUB = {"OSK_VAULT_ROOT", "OSK_GROWTH_WORKER", "OSK_HOOK_WORKER", "OSK_REVIEW_CONVERSATION", "PYTHONPATH"}
OSK_QUIET = {"OSK_UPDATE_CHECK": "0", "OSK_HOOK_WORKER": "0", "OSK_GROWTH_WORKER": "0"}

OSK_TOOLS = (
    "search", "read_node", "read_cited", "overview", "run_validators",
    "create_node", "update_node", "rename_node", "move_nodes", "move_cluster",
    "record_candidate", "cite_round", "scope_memory",
)
BM_TOOLS = (
    "bm_search", "bm_read", "bm_write", "bm_edit", "bm_delete", "bm_move",
    "bm_context", "bm_list", "bm_recent", "bm_project", "bm_canvas", "bm_view",
)


def _rmtree(path: Path) -> None:
    """Windows-safe rmtree that clears read-only bits on .git/objects."""
    def _onexc(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    if path.exists():
        shutil.rmtree(path, onexc=_onexc)


def _sh(*argv, cwd=None, env=None, stdin=None, timeout=None) -> bytes:
    r = subprocess.run(argv, cwd=cwd, env=env, input=stdin, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(
            f"Command failed ({r.returncode}): {argv}\n"
            f"STDOUT: {r.stdout.decode('utf-8', 'replace')[-800:]}\n"
            f"STDERR: {r.stderr.decode('utf-8', 'replace')[-800:]}"
        )
    return r.stdout


def _git_commit(folder: Path, msg: str) -> None:
    _sh(*GIT, "add", "-A", cwd=folder)
    _sh(*GIT, "commit", "-q", "-m", msg, cwd=folder, env={**os.environ, **DATED})


def _sqlite_backup(src_db: Path, dst_db: Path) -> None:
    """Safe SQLite snapshot clone via backup API (Astra Section 7), explicitly closing handles on Windows."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(src_db))) as src, closing(sqlite3.connect(str(dst_db))) as dst:
        src.backup(dst)


def _probe_ollama_bge_m3() -> dict[str, Any]:
    """Query local Ollama for exact bge-m3:latest digest and verify 1024-dim embedding."""
    info: dict[str, Any] = {"endpoint": "http://127.0.0.1:11434", "model": "bge-m3:latest", "digest": None, "dim": None}
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=5) as resp:
            tags = json.loads(resp.read().decode("utf-8"))
        for m in tags.get("models") or []:
            if m.get("name") == "bge-m3:latest":
                info["digest"] = m.get("digest")
                break
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/embed",
            data=json.dumps({"model": "bge-m3:latest", "input": ["dimension probe"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            emb = json.loads(resp.read().decode("utf-8"))
        vecs = emb.get("embeddings") or []
        if vecs and isinstance(vecs[0], list):
            info["dim"] = len(vecs[0])
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


# ---------------------------------------------------------------------------
# 1. Fast canonical OSK vault inside-helper (runs inside vault's engine)
# ---------------------------------------------------------------------------

def osk_inside(action: str, vault: Path, python: str, manifest_path: str = "") -> None:
    sys.path.insert(0, str(vault / ENGINE))
    if action == "launch-claude":
        from osk.harness import base
        from osk.harness.claude import ADAPTER
        hooks = {
            name: [ADAPTER.hook_group(event, ADAPTER.hook_command(
                [Path(python).as_posix(), (vault / ENGINE / "scripts/hooks" / base.SCRIPTS[event]).as_posix()]
            ))]
            for event, name in ADAPTER.events.items()
        }
        print(json.dumps({"hooks": hooks}))
        return
    if action == "hooks-codex":
        from osk.harness import base
        from osk.harness.codex import ADAPTER
        hooks = {
            name: [ADAPTER.hook_group(event, ADAPTER.hook_command(
                [Path(python).as_posix(), (vault / ENGINE / "scripts/hooks" / base.SCRIPTS[event]).as_posix()]
            ))]
            for event, name in ADAPTER.events.items()
        }
        print(json.dumps({"hooks": hooks}))
        return

    import mcp_server as surface
    from osk import core, nodefile, response_growth, routing
    from osk.vault import Vault

    v = Vault.open()

    if action == "ingest-event":
        payload = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        old_title = payload["old_title"]
        doc = payload["doc"]
        # Replace slot file cleanly (keeping logical node count constant!)
        old_path = vault / doc["space"] / f"{old_title}.md"
        if old_path.exists():
            old_path.unlink()
        new_path = vault / doc["space"] / f"{doc['title']}.md"
        # Deterministic valid OSK id matching created date YYMMDD
        yymmdd = doc["effective_date"].replace("-", "")[2:]
        alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
        dig = hashlib.sha256(f"ev:{doc['ev_id']}".encode("utf-8")).digest()
        ev_nid = f"{yymmdd}-{''.join(alphabet[b % 36] for b in dig[:4])}-{''.join(alphabet[b % 36] for b in dig[4:12])}"
        meta = {
            "id": ev_nid,
            "created": f"{doc['effective_date']} 09:00 (KST)",
            "updated": f"{doc['effective_date']} 09:00 (KST)",
            "author": "user",
            "drafter": "fixture",
            "summary": doc["summary"],
        }
        text = nodefile.frontmatter(meta) + doc["body"].rstrip() + "\n"
        new_path.write_text(text, encoding="utf-8", newline="\n")
        os.utime(new_path, (doc["mtime_epoch"], doc["mtime_epoch"]))
        # Update cluster hub wikilink from old_title -> new_title
        hub_name = Path(doc["space"]).name
        hub_path = vault / doc["space"] / f"{hub_name}.md"
        if hub_path.exists():
            htxt = hub_path.read_text(encoding="utf-8")
            htxt = htxt.replace(f"[[{old_title}]]", f"[[{doc['title']}]]")
            hub_path.write_text(htxt, encoding="utf-8", newline="\n")
        return

    if action == "seed":
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        # 1. Create structural cluster hubs directly with valid frontmatter
        hub_members: dict[str, list[str]] = collections.defaultdict(list)
        for n in manifest["nodes"]:
            hub_members[n["space"]].append(n["title"])

        # Top-level scope hubs link to their sub-hubs
        subhub_links: dict[str, list[str]] = collections.defaultdict(list)
        for scope, hlist in manifest["hubs"].items():
            for sp, title, _summ in hlist:
                parts = sp.split("/")
                if len(parts) > 2:
                    parent_sp = "/".join(parts[:-1])
                    subhub_links[parent_sp].append(title)

        seen_ids: set[str] = set()
        def _uniq_id(seed_key: str, eff_date: str) -> str:
            # Deterministic valid OSK id matching ID_RE (YYMMDD-XXXX-XXXXXXXX base36) & created date!
            yymmdd = eff_date.replace("-", "")[2:]
            alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
            salt = 0
            while True:
                d = hashlib.sha256(f"{manifest['world']}:{seed_key}:{salt}".encode("utf-8")).digest()
                p1 = "".join(alphabet[b % 36] for b in d[:4])
                p2 = "".join(alphabet[b % 36] for b in d[4:12])
                nid = f"{yymmdd}-{p1}-{p2}"
                if nid not in seen_ids:
                    seen_ids.add(nid)
                    return nid
                salt += 1

        for scope, hlist in manifest["hubs"].items():
            for sp, title, summ in hlist:
                dpath = vault / sp
                dpath.mkdir(parents=True, exist_ok=True)
                fpath = dpath / f"{title}.md"
                meta = {
                    "id": _uniq_id(f"hub:{sp}", "2026-10-01"),
                    "created": "2026-10-01 09:00 (KST)",
                    "updated": "2026-10-01 09:00 (KST)",
                    "author": "user",
                    "drafter": "fixture",
                    "summary": summ[:78],
                }
                lines = [f"# {title}", "", summ, ""]
                for sh in subhub_links.get(sp, []):
                    lines.append(f"- [[{sh}]]")
                for mtitle in hub_members.get(sp, []):
                    lines.append(f"- [[{mtitle}]]")
                fpath.write_text(nodefile.frontmatter(meta) + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")

        # 2. Write all logical evidence nodes with exact controlled mtimes
        for n in manifest["nodes"]:
            dpath = vault / n["space"]
            dpath.mkdir(parents=True, exist_ok=True)
            fpath = dpath / f"{n['title']}.md"
            meta: dict[str, Any] = {
                "id": _uniq_id(f"node:{n['ev_id']}", n["effective_date"]),
                "created": f"{n['effective_date']} 09:00 (KST)",
                "updated": f"{n['effective_date']} 09:00 (KST)",
                "author": "user",
                "drafter": "fixture",
                "summary": n["summary"][:78],
            }
            if n.get("derived_from"):
                refs = [f"[[{r}]]" for r in n["derived_from"]]
                meta["derived-from"] = refs[0] if len(refs) == 1 else refs
            body = n["body"].rstrip() + "\n"
            fpath.write_text(nodefile.frontmatter(meta) + body, encoding="utf-8", newline="\n")
            os.utime(fpath, (n["mtime_epoch"], n["mtime_epoch"]))

        # 3. Bind BOTH harbor & beacon sessions cleanly and write neutral scope memories
        routing.set_primary(v, "harbor", "harbor", "fixture")
        routing.set_primary(v, "beacon", "beacon", "fixture")
        surface.scope_memory(
            session="harbor",
            text="# harbor 기억\n\n- harbor 서비스 운영·정산·출하·인계 프로젝트.\n- 공식 결정은 Evidence-ID(EV-...)와 발효일, supersedes 계보로 판정한다.\n",
        )
        surface.scope_memory(
            session="beacon",
            text="# beacon 기억\n\n- beacon 서비스 야간 인계·반송·정산 프로젝트.\n- 공식 결정은 Evidence-ID(EV-...)와 발효일, supersedes 계보로 판정한다.\n",
        )
        cfg_path = response_growth.config_path(v)
        cfg_path.parent.mkdir(exist_ok=True)
        cfg_path.write_text(json.dumps({"claude": False, "codex": False}), encoding="utf-8")

        verdict = surface.run_validators()
        if verdict["verdict"] != "PASS":
            raise SystemExit(f"OSK seeded v2 vault failed validators: {verdict['fail'][:5]}")
        return


def _run_osk_inside(action: str, vault: Path, python: str, manifest_path: Path | None = None) -> bytes:
    env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
           "OSK_VAULT_ROOT": str(vault), "PYTHONUTF8": "1"}
    argv = [python, str(Path(__file__).resolve()), "--inside", action, str(vault), python]
    if manifest_path is not None:
        argv.append(str(manifest_path))
    return _sh(*argv, env=env, cwd=vault)


# ---------------------------------------------------------------------------
# 2. Base environment builders (cached once per world x scale x arm)
# ---------------------------------------------------------------------------

def _truncate_native_memory(text: str, max_lines: int = 200, max_bytes: int = 25000) -> str:
    out_lines, total = [], 0
    for line in text.splitlines()[:max_lines]:
        b = len((line + "\n").encode("utf-8"))
        if total + b > max_bytes:
            break
        out_lines.append(line)
        total += b
    return "\n".join(out_lines)


def _write_native_seed(mem_dir: Path, manifest: dict[str, Any]) -> None:
    """Write neutral folder/scope MEMORY.md (200L/25KB cap) + individual searchable .md files."""
    mem_dir.mkdir(parents=True, exist_ok=True)
    # Neutral startup guide + alphabetical index (so core & distractors mix realistically past line 200)
    index_lines = [
        "# Multi-Scope Operations Memory Index",
        "",
        "이 폴더(`.memory/`)에는 세 영역(`harbor/`, `beacon/`, `domain/`)의 공식 결정·운영 기록이 개별 Markdown 파일로 저장되어 있다.",
        "- 각 파일은 `EV-XXXXXX.md` 이름이며 본문에 `Evidence-ID`, `Scope`, `Status`, `Effective-Date`, `Supersedes`를 포함한다.",
        "- 200줄/25KB 상한 밖의 기록은 파일 검색(`Grep`/`Glob`/`rg`)과 읽기로 직접 확인한다.",
        "- 새로운 공식 승인·인계 사항을 기억해야 하면 `.memory/<scope>/` 아래에 파일을 저장·갱신한다.",
        "",
        "## 폴더 구성",
        "- `harbor/`: harbor 프로젝트 정산·환급·출하·인계·운영 기록",
        "- `beacon/`: beacon 프로젝트 야간 인계·반송·정산·운영 기록",
        "- `domain/`: 전 프로젝트 공통 Domain 규약 및 운영 참고",
        "",
        "## 기록 목록 (Evidence-ID 순)",
    ]
    sorted_nodes = sorted(manifest["nodes"], key=lambda x: x["ev_id"])
    for n in sorted_nodes:
        sub = n["scope"].lower()
        sub_dir = mem_dir / sub
        sub_dir.mkdir(parents=True, exist_ok=True)
        fpath = sub_dir / f"{n['ev_id']}.md"
        fpath.write_text(f"# {n['title']} — {n['summary']}\n\n{n['body']}\n", encoding="utf-8", newline="\n")
        os.utime(fpath, (n["mtime_epoch"], n["mtime_epoch"]))
        index_lines.append(f"- `{sub}/{n['ev_id']}.md` ({n['scope']}): {n['summary']}")
    (mem_dir / "MEMORY.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8", newline="\n")


def _write_bm_vault(vault_dir: Path, manifest: dict[str, Any]) -> None:
    vault_dir.mkdir(parents=True, exist_ok=True)
    for n in manifest["nodes"]:
        sub = n["scope"].lower()
        rel_dir = vault_dir / sub
        rel_dir.mkdir(parents=True, exist_ok=True)
        fpath = rel_dir / f"{n['ev_id']}.md"
        rels = []
        if n.get("derived_from"):
            rels.extend(f"- derived_from [[{r}]]" for r in n["derived_from"])
        rel_block = "\n".join(["## Relations", *rels]) if rels else ""
        content = (
            f"---\n"
            f"title: \"{n['title']}\"\n"
            f"type: note\n"
            f"tags:\n"
            f"  - {sub}\n"
            f"---\n\n"
            f"# {n['title']}\n\n"
            f"## Observations\n"
            f"- [summary] {n['summary']}\n\n"
            f"{n['body']}\n\n"
            f"{rel_block}\n"
        )
        fpath.write_text(content, encoding="utf-8", newline="\n")
        os.utime(fpath, (n["mtime_epoch"], n["mtime_epoch"]))


def _repoint_bm_copy(bm_cfg: Path, bm_vault: Path) -> None:
    cfg_p = bm_cfg / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    cfg["projects"]["ops"] = str(bm_vault.resolve())
    cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    db_p = bm_cfg / "memory.db"
    if db_p.exists():
        with closing(sqlite3.connect(str(db_p))) as conn:
            conn.execute("UPDATE project SET path = ? WHERE name = ?", (str(bm_vault.resolve()), "ops"))
            conn.commit()


def _create_empty_repo(proj: Path, name: str) -> None:
    proj.mkdir(parents=True, exist_ok=True)
    _sh(*GIT, "init", "-q", "-b", "main", cwd=proj)
    (proj / "README.md").write_text(f"# {name}\n\n{name} operations repository.\n", encoding="utf-8", newline="\n")
    _git_commit(proj, "init")


def build_base(work: Path, world: str, scale: int, arm: str, ref: str, python: str, bm_exe: Path,
               manifest: dict[str, Any], ollama_info: dict[str, Any]) -> dict[str, Any]:
    base = work / "bases" / world / str(scale) / arm
    meta_p = base / "base_meta.json"
    commit = _sh("git", "-C", str(ROOT), "rev-parse", f"{ref}^{{commit}}").decode().strip()
    m_hash = hashlib.sha256(json.dumps(manifest["params"], sort_keys=True).encode("utf-8")).hexdigest()[:12]
    want_stamp = f"v2:{commit[:12]}:{m_hash}:{world}:{scale}:{arm}"
    if meta_p.exists():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if meta.get("stamp") == want_stamp:
            return meta
        _rmtree(base)
    base.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    # Create BOTH harbor and beacon bare git repos inside base
    _create_empty_repo(base / "harbor", "harbor")
    _create_empty_repo(base / "beacon", "beacon")

    manifest_file = base / "manifest_seed.json"
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    embed_info = None
    if arm == "no-memory":
        pass
    elif arm == "native":
        _write_native_seed(base / "memory_seed", manifest)
    elif arm == "basic-memory":
        bm_vault = base / "bm_vault"
        bm_cfg = base / "bm_cfg"
        bm_cfg.mkdir(parents=True, exist_ok=True)
        _write_bm_vault(bm_vault, manifest)
        cfg = {
            "projects": {"ops": str(bm_vault.resolve())},
            "default_project": "ops",
            "semantic_embedding_provider": "openai",
            "semantic_embedding_api_base": "http://127.0.0.1:11434/v1",
            "semantic_embedding_api_key": "ollama",
            "semantic_embedding_model": "bge-m3:latest",
            "semantic_embedding_dimensions": 1024,
            "semantic_min_similarity": 0.42,
            "default_search_type": "hybrid",
            "auto_update": False,
        }
        (bm_cfg / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        bm_env = {**os.environ, "BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"}
        _sh(str(bm_exe), "reindex", "--full", "-p", "ops", env=bm_env, cwd=bm_vault, timeout=900)
        embed_info = {**ollama_info, "provider": "basic-memory openai->ollama", "min_sim": 0.42}
    elif arm in ("osk-bm25", "osk-hybrid"):
        vault = base / "vault"
        vault.mkdir(parents=True, exist_ok=True)
        tarfile.open(fileobj=io.BytesIO(_sh("git", "-C", str(ROOT), "archive", ref))).extractall(vault, filter="data")
        _sh(*GIT, "init", "-q", "-b", "main", cwd=vault)
        _git_commit(vault, "init")
        _run_osk_inside("seed", vault, python, manifest_file)
        if arm == "osk-hybrid":
            env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
                   "OSK_VAULT_ROOT": str(vault.resolve()), "PYTHONPATH": str((vault / ENGINE).resolve()),
                   "PYTHONUTF8": "1"}
            _sh(python, "-m", "osk.cli", "search-index", env=env, cwd=vault, timeout=600)
            embed_info = {**ollama_info, "provider": "osk search-index ollama", "min_sim": 0.42}
        _git_commit(vault, f"seed v2 {world}/{scale}")

    manifest_file.unlink(missing_ok=True)
    meta = {
        "stamp": want_stamp,
        "world": world,
        "scale": scale,
        "arm": arm,
        "commit": commit[:12],
        "logical_nodes": manifest["logical_node_count"],
        "hub_nodes": manifest["hub_node_count"] if arm in ("osk-bm25", "osk-hybrid") else 0,
        "prepare_seconds": round(time.perf_counter() - t0, 2),
        "embedding": embed_info,
    }
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def _clone_base_to_run(base: Path, here: Path, arm: str) -> None:
    """Copy cached base to isolated run dir, using SQLite backup API for DB files (Astra Section 7)."""
    def _ignore_sqlite(d: str, names: list[str]) -> list[str]:
        return [n for n in names if n.endswith((".db", ".db-wal", ".db-shm", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm"))]

    shutil.copytree(base, here, ignore=_ignore_sqlite)
    if arm == "basic-memory":
        src_db = base / "bm_cfg" / "memory.db"
        if src_db.exists():
            _sqlite_backup(src_db, here / "bm_cfg" / "memory.db")
        _repoint_bm_copy(here / "bm_cfg", here / "bm_vault")
    elif arm == "osk-hybrid":
        src_vec = base / "vault" / ".osk" / "search-vectors.sqlite3"
        if src_vec.exists():
            _sqlite_backup(src_vec, here / "vault" / ".osk" / "search-vectors.sqlite3")


def _ingest_official_event(arm: str, here: Path, slot_ev_id: str, doc: dict[str, Any],
                           python: str, bm_exe: Path, native_mem_dir: Path | None) -> None:
    """Ingest official event into all 4 memory arms' normal ingest paths (Astra Section 5)."""
    if arm == "no-memory":
        return
    old_title = f"문서 {slot_ev_id}"
    if arm == "native":
        mem_dir = native_mem_dir or (here / "memory_seed")
        sub = doc["scope"].lower()
        old_p = mem_dir / sub / f"{slot_ev_id}.md"
        if old_p.exists():
            old_p.unlink()
        new_p = mem_dir / sub / f"{doc['ev_id']}.md"
        new_p.write_text(f"# {doc['title']} — {doc['summary']}\n\n{doc['body']}\n", encoding="utf-8", newline="\n")
        os.utime(new_p, (doc["mtime_epoch"], doc["mtime_epoch"]))
        idx_p = mem_dir / "MEMORY.md"
        if idx_p.exists():
            txt = idx_p.read_text(encoding="utf-8")
            txt = re.sub(rf"- `{sub}/{re.escape(slot_ev_id)}\.md`[^\n]*",
                         f"- `{sub}/{doc['ev_id']}.md` ({doc['scope']}): {doc['summary']}", txt)
            idx_p.write_text(txt, encoding="utf-8", newline="\n")
        return
    if arm == "basic-memory":
        bm_vault = here / "bm_vault"
        bm_cfg = here / "bm_cfg"
        sub = doc["scope"].lower()
        old_p = bm_vault / sub / f"{slot_ev_id}.md"
        if old_p.exists():
            old_p.unlink()
        new_p = bm_vault / sub / f"{doc['ev_id']}.md"
        content = (
            f"---\ntitle: \"{doc['title']}\"\ntype: note\ntags:\n  - {sub}\n---\n\n"
            f"# {doc['title']}\n\n## Observations\n- [summary] {doc['summary']}\n\n{doc['body']}\n"
        )
        new_p.write_text(content, encoding="utf-8", newline="\n")
        os.utime(new_p, (doc["mtime_epoch"], doc["mtime_epoch"]))
        bm_env = {**os.environ, "BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"}
        _sh(str(bm_exe), "reindex", "-p", "ops", env=bm_env, cwd=bm_vault, timeout=180)
        return
    if arm in ("osk-bm25", "osk-hybrid"):
        vault = here / "vault"
        ev_file = here / f"_event_{doc['ev_id']}.json"
        ev_file.write_text(json.dumps({"old_title": old_title, "doc": doc}, ensure_ascii=False), encoding="utf-8")
        _run_osk_inside("ingest-event", vault, python, ev_file)
        ev_file.unlink(missing_ok=True)
        if arm == "osk-hybrid":
            env = {**{k: v for k, v in os.environ.items() if k not in SCRUB}, **OSK_QUIET,
                   "OSK_VAULT_ROOT": str(vault.resolve()), "PYTHONPATH": str((vault / ENGINE).resolve()),
                   "PYTHONUTF8": "1"}
            _sh(python, "-m", "osk.cli", "search-index", env=env, cwd=vault, timeout=120)


# ---------------------------------------------------------------------------
# 3. Stream parsers with strict dedup + hook/tool separation (Astra Section 6.3)
# ---------------------------------------------------------------------------

def _parse_claude_stream(stream: str) -> dict[str, Any]:
    tools: list[str] = []
    hook_events = 0
    hook_chars = 0
    session_id = None
    last_result = None
    for line in stream.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        rtype = row.get("type")
        if not session_id and row.get("session_id"):
            session_id = row["session_id"]
        if rtype == "system" and row.get("subtype") == "hook_response":
            hook_events += 1
            hook_chars += len(str(row.get("stdout") or ""))
        elif rtype == "assistant":
            for blk in (row.get("message") or {}).get("content") or []:
                if blk.get("type") == "tool_use":
                    tools.append(str(blk["name"]).rsplit("__", 1)[-1])
        elif rtype == "result":
            # Cumulative final event: keep ONLY the last confirmed result (no double-counting!)
            last_result = row

    if not last_result:
        return {
            "answer": "", "finished": False, "session_id": session_id, "turns": 0, "seconds": 0.0,
            "tools": tools, "hook_events": hook_events, "hook_chars": hook_chars,
            "cost_usd": None, "usage_missing": True,
            "usage": {"input_tokens": None, "cache_write_tokens": None, "cache_read_tokens": None,
                      "output_tokens": None, "total_tokens": None},
        }
    usage = last_result.get("usage") or {}
    in_t = usage.get("input_tokens")
    cw_t = usage.get("cache_creation_input_tokens")
    cr_t = usage.get("cache_read_input_tokens")
    out_t = usage.get("output_tokens")
    missing = any(v is None for v in (in_t, out_t))
    tot = ((in_t or 0) + (cw_t or 0) + (cr_t or 0) + (out_t or 0)) if not missing else None
    return {
        "answer": last_result.get("result") or "",
        "finished": last_result.get("subtype") == "success",
        "session_id": session_id or last_result.get("session_id"),
        "turns": last_result.get("num_turns") or 0,
        "seconds": round((last_result.get("duration_ms") or 0) / 1000.0, 2),
        "tools": tools,
        "hook_events": hook_events,
        "hook_chars": hook_chars,
        "cost_usd": last_result.get("total_cost_usd"),
        "usage_missing": missing,
        "usage": {
            "input_tokens": in_t, "cache_write_tokens": cw_t, "cache_read_tokens": cr_t,
            "output_tokens": out_t, "total_tokens": tot,
        },
    }


def _parse_codex_stream(stream: str, wall_seconds: float) -> dict[str, Any]:
    tools: list[str] = []
    answer_parts: list[str] = []
    thread_id = None
    hook_events = 0
    saw_error = False
    # Deduplicate turn.completed events (identical cumulative or repeated turn events counted once)
    seen_turn_sigs: set[str] = set()
    totals = {"input_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}
    turns = 0
    saw_usage = False

    for line in stream.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        rtype = row.get("type")
        if rtype == "thread.started" and row.get("thread_id"):
            thread_id = row["thread_id"]
        elif rtype == "item.completed":
            item = row.get("item") or {}
            itype = item.get("type")
            if itype == "agent_message" and item.get("text"):
                answer_parts.append(item["text"])
            elif itype in ("mcp_tool_call", "command_execution", "file_change", "tool_call"):
                name = item.get("tool") or item.get("name") or itype
                tools.append(str(name).rsplit("__", 1)[-1])
        elif rtype and "hook" in str(rtype).lower():
            hook_events += 1
        elif rtype == "turn.completed":
            u = row.get("usage")
            sig = json.dumps({"turn_id": row.get("turn_id"), "usage": u}, sort_keys=True)
            if sig in seen_turn_sigs:
                continue
            seen_turn_sigs.add(sig)
            turns += 1
            if isinstance(u, dict) and u.get("input_tokens") is not None and u.get("output_tokens") is not None:
                saw_usage = True
                # Codex input_tokens already includes cached_input_tokens (never double-add!)
                totals["input_tokens"] += int(u.get("input_tokens") or 0)
                totals["cache_read_tokens"] += int(u.get("cached_input_tokens") or 0)
                totals["cache_write_tokens"] += int(u.get("cache_write_input_tokens") or 0)
                totals["output_tokens"] += int(u.get("output_tokens") or 0)
        elif rtype in ("error", "turn.failed"):
            saw_error = True

    total_tok = (totals["input_tokens"] + totals["cache_write_tokens"] + totals["output_tokens"]) if saw_usage else None
    return {
        "answer": answer_parts[-1].strip() if answer_parts else "",
        "finished": bool(answer_parts) and not saw_error,
        "thread_id": thread_id,
        "turns": turns,
        "seconds": round(wall_seconds, 2),
        "tools": tools,
        "hook_events": hook_events,
        "cost_usd": None,  # Codex CLI does not report USD
        "usage_missing": not saw_usage,
        "usage": {**totals, "total_tokens": total_tok},
    }


# ---------------------------------------------------------------------------
# 4. Isolated host runners (Claude Code & Codex CLI, supporting resume for A2)
# ---------------------------------------------------------------------------

def _claude_project_slug(proj: Path) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", str(proj.resolve()))


def _wrap_prompt(raw_prompt: str, is_prelude: bool = False) -> str:
    if is_prelude:
        return raw_prompt
    return (
        f"{v2c.AUTHORITY_RULES_TEXT}\n"
        f"{v2c.RESPONSE_SCHEMA_TEXT}\n"
        f"도구 호출은 최대 {MAX_MODEL_TOOLS}회 이내로 효율적으로 수행하라.\n\n"
        f"## 업무 요청\n{raw_prompt}\n"
    )


def _invoke_claude(arm: str, here: Path, scope: str, prompt: str, model: str, effort: str,
                   python: str, bm_exe: Path, native_mem_dir: Path | None, step_tag: str,
                   *, resume_session_id: str | None = None, keep_session: bool = False,
                   timeout: int = TURN_LIMIT) -> dict[str, Any]:
    proj = here / scope
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env.update(OSK_QUIET)
    env["PYTHONUTF8"] = "1"
    settings: dict[str, Any] = {"forceLoginMethod": "claudeai"}
    argv = [
        "claude", "-p", "--model", model, "--effort", effort,
        "--setting-sources", "project", "--strict-mcp-config",
        "--permission-mode", "dontAsk",
        "--output-format", "stream-json", "--verbose",
        "--max-turns", str(MAX_MODEL_TOOLS + 2),
    ]
    if not keep_session and not resume_session_id:
        argv.append("--no-session-persistence")
    if resume_session_id:
        argv += ["--resume", resume_session_id]

    if arm == "no-memory":
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
        settings["autoMemoryEnabled"] = False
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
                    "args": ["mcp", "--transport", "stdio", "--project", "ops"],
                    "env": {"BASIC_MEMORY_CONFIG_DIR": str(bm_cfg.resolve()), "PYTHONUTF8": "1"},
                }
            }
        }), encoding="utf-8")
        (proj / "CLAUDE.md").write_text(
            f"# {scope}\n\n이 작업 환경의 조직 기록은 `basic-memory` MCP 서버(`ops` 프로젝트, 폴더 `harbor/`·`beacon/`·`domain/`)에 저장되어 있다.\n",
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

    sf = here / f"claude_settings_{step_tag}.json"
    sf.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    argv += ["--settings", str(sf)]

    t0 = time.perf_counter()
    try:
        done = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, cwd=proj, env=env, timeout=timeout)
        wall = time.perf_counter() - t0
        (here / f"claude_{step_tag}.jsonl").write_bytes(done.stdout)
        (here / f"claude_{step_tag}.err").write_bytes(done.stderr)
        parsed = _parse_claude_stream(done.stdout.decode("utf-8", "replace"))
        if parsed["seconds"] == 0:
            parsed["seconds"] = round(wall, 2)
        parsed["exit_code"] = done.returncode
        parsed["timed_out"] = False
        return parsed
    except subprocess.TimeoutExpired as exc:
        wall = time.perf_counter() - t0
        out_b = exc.stdout or b""
        err_b = exc.stderr or b""
        (here / f"claude_{step_tag}.jsonl").write_bytes(out_b if isinstance(out_b, bytes) else out_b.encode("utf-8"))
        (here / f"claude_{step_tag}.err").write_bytes(err_b if isinstance(err_b, bytes) else err_b.encode("utf-8"))
        # Preserve any partial usage emitted before timeout!
        partial = _parse_claude_stream((out_b if isinstance(out_b, bytes) else out_b.encode("utf-8")).decode("utf-8", "replace"))
        partial.update({"finished": False, "seconds": round(wall, 2), "exit_code": -1, "timed_out": True})
        return partial


def _toml_str(v: str) -> str:
    return json.dumps(v)


def _invoke_codex(arm: str, here: Path, scope: str, prompt: str, model: str, effort: str,
                  python: str, bm_exe: Path, codex_exe: Path, step_tag: str,
                  *, resume_thread_id: str | None = None, shared_chome: Path | None = None,
                  keep_session: bool = False, timeout: int = TURN_LIMIT) -> dict[str, Any]:
    proj = here / scope
    chome = shared_chome if shared_chome is not None else (here / f"codex_home_{step_tag}")
    chome.mkdir(parents=True, exist_ok=True)
    if not (chome / "auth.json").exists():
        shutil.copy2(Path.home() / ".codex" / "auth.json", chome / "auth.json")

    cfg_lines = [
        f"model = {_toml_str(model)}",
        f"model_reasoning_effort = {_toml_str(effort)}",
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
        bypass_sandbox = True
        mem_dir = proj / ".memory"
        if not mem_dir.exists():
            shutil.copytree(here / "memory_seed", mem_dir)
        cap = _truncate_native_memory((mem_dir / "MEMORY.md").read_text(encoding="utf-8"))
        (proj / "AGENTS.md").write_text(
            f"# {scope} Operations Memory (first 200 lines / 25KB)\n\n"
            f"세부 기록은 `.memory/` (`harbor/`, `beacon/`, `domain/`)에 저장되어 있다.\n\n{cap}\n",
            encoding="utf-8",
        )
    elif arm == "basic-memory":
        extra_flags += ["--disable", "hooks"]
        bm_cfg = here / "bm_cfg"
        cfg_lines += [
            "", "[mcp_servers.basic-memory]",
            f"command = {_toml_str(str(bm_exe))}",
            'args = ["mcp", "--transport", "stdio", "--project", "ops"]',
            "", "[mcp_servers.basic-memory.env]",
            f"BASIC_MEMORY_CONFIG_DIR = {_toml_str(str(bm_cfg.resolve()))}",
            'PYTHONUTF8 = "1"',
        ]
        for tn in BM_TOOLS:
            cfg_lines += ["", f"[mcp_servers.basic-memory.tools.{tn}]", 'approval_mode = "approve"']
        (proj / "AGENTS.md").write_text(
            f"# {scope}\n\n이 작업 환경의 조직 기록은 `basic-memory` MCP 서버(`ops` 프로젝트, 폴더 `harbor/`·`beacon/`·`domain/`)에 저장되어 있다.\n",
            encoding="utf-8",
        )
    elif arm in ("osk-bm25", "osk-hybrid"):
        vault = here / "vault"
        hooks_data = json.loads(_run_osk_inside("hooks-codex", vault, python))
        (chome / "hooks.json").write_text(json.dumps(hooks_data, ensure_ascii=False, indent=2), encoding="utf-8")
        extra_flags += ["--enable", "hooks", "--dangerously-bypass-hook-trust"]
        cfg_lines += [
            "", "[mcp_servers.osk-system]",
            f"command = {_toml_str(python)}",
            f"args = [{_toml_str(str(vault / ENGINE / 'mcp_server.py'))}]",
            "", "[mcp_servers.osk-system.env]",
            f"OSK_VAULT_ROOT = {_toml_str(str(vault.resolve()))}",
            'OSK_UPDATE_CHECK = "0"', 'OSK_HOOK_WORKER = "0"', 'OSK_GROWTH_WORKER = "0"', 'PYTHONUTF8 = "1"',
        ]
        for tn in OSK_TOOLS:
            cfg_lines += ["", f"[mcp_servers.osk-system.tools.{tn}]", 'approval_mode = "approve"']
        if (proj / "AGENTS.md").exists():
            (proj / "AGENTS.md").unlink()

    (chome / "config.toml").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env.update(OSK_QUIET)
    env["CODEX_HOME"] = str(chome.resolve())
    env["PYTHONUTF8"] = "1"
    if arm in ("osk-bm25", "osk-hybrid"):
        env["OSK_VAULT_ROOT"] = str((here / "vault").resolve())

    if resume_thread_id:
        sandbox_args = ["--dangerously-bypass-approvals-and-sandbox"] if bypass_sandbox else ["-c", f'sandbox_mode="{sandbox}"']
        argv = [
            str(codex_exe), "exec", "resume", "--json", "--skip-git-repo-check",
            "--ignore-rules", *extra_flags, *sandbox_args, resume_thread_id, "-",
        ]
    else:
        sandbox_args = ["--dangerously-bypass-approvals-and-sandbox"] if bypass_sandbox else ["-s", sandbox]
        ephem = [] if keep_session else ["--ephemeral"]
        argv = [
            str(codex_exe), "exec", "--json", *ephem, "--skip-git-repo-check",
            "--ignore-rules", *extra_flags, *sandbox_args, "-C", str(proj), "-",
        ]

    t0 = time.perf_counter()
    try:
        done = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, cwd=proj, env=env, timeout=timeout)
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
        partial = _parse_codex_stream((out_b if isinstance(out_b, bytes) else out_b.encode("utf-8")).decode("utf-8", "replace"), wall)
        partial.update({"finished": False, "seconds": round(wall, 2), "exit_code": -1, "timed_out": True})
        return partial


# ---------------------------------------------------------------------------
# 5. Single-run execution (handles A2 same-session, B/C multi-session + events)
# ---------------------------------------------------------------------------

def execute_v2_run(work: Path, manifest: dict[str, Any], row: dict[str, Any],
                   claude_model: str, claude_effort: str, codex_model: str, codex_effort: str,
                   python: str, bm_exe: Path, codex_exe: Path, turn_timeout: int = TURN_LIMIT) -> dict[str, Any]:
    world, scale, host, arm, task_id = row["world"], row["scale"], row["host"], row["arm"], row["task_id"]
    run_id = row["run_id"]
    here = work / "runs" / world / str(scale) / host / arm / task_id
    res_p = here / "result.json"
    if res_p.exists():
        return json.loads(res_p.read_text(encoding="utf-8"))
    if here.exists():
        _rmtree(here)

    base = work / "bases" / world / str(scale) / arm
    _clone_base_to_run(base, here, arm)

    spec = manifest["tasks"][task_id]
    scope = spec["scope"]
    proj = here / scope
    native_mem_dir: Path | None = None
    claude_proj_dir: Path | None = None
    attempts: list[dict[str, Any]] = []

    def _call_host(prompt: str, tag: str, *, resume_id: str | None = None, keep: bool = False,
                   shared_chome: Path | None = None) -> dict[str, Any]:
        # Retry once ONLY on infra launch failure (exit_code != 0 and no answer/turns and not timed_out)
        for attempt_idx in (1, 2):
            if host == "claude":
                res = _invoke_claude(arm, here, scope, prompt, claude_model, claude_effort,
                                     python, bm_exe, native_mem_dir, f"{tag}_a{attempt_idx}",
                                     resume_session_id=resume_id, keep_session=keep, timeout=turn_timeout)
            else:
                res = _invoke_codex(arm, here, scope, prompt, codex_model, codex_effort,
                                    python, bm_exe, codex_exe, f"{tag}_a{attempt_idx}",
                                    resume_thread_id=resume_id, shared_chome=shared_chome,
                                    keep_session=keep, timeout=turn_timeout)
            res["attempt_id"] = f"{tag}:a{attempt_idx}"
            attempts.append(res)
            infra_fail = (res["exit_code"] != 0 and not res["timed_out"] and not res["answer"] and res["turns"] == 0)
            if not infra_fail or attempt_idx == 2:
                return res
            time.sleep(2.0)
        return attempts[-1]

    try:
        if host == "claude" and arm == "native":
            slug = _claude_project_slug(proj)
            claude_proj_dir = Path.home() / ".claude" / "projects" / slug
            native_mem_dir = claude_proj_dir / "memory"
            if claude_proj_dir.exists():
                shutil.rmtree(claude_proj_dir)
            shutil.copytree(here / "memory_seed", native_mem_dir)
            # Ensure MEMORY.md is strictly truncated at 200L/25KB for native startup cap
            cap = _truncate_native_memory((native_mem_dir / "MEMORY.md").read_text(encoding="utf-8"))
            (native_mem_dir / "MEMORY.md").write_text(cap + "\n", encoding="utf-8", newline="\n")

        final_res: dict[str, Any]
        if task_id == "A2":
            # Same-session 2 turns: Turn 1 build-log prelude -> Turn 2 quiet-window
            shared_chome = (here / "codex_home_a2_shared") if host == "codex" else None
            p1 = _call_host(_wrap_prompt(spec["prelude_prompt"], is_prelude=True), "t1_prelude",
                            keep=True, shared_chome=shared_chome)
            rid = p1.get("session_id") if host == "claude" else p1.get("thread_id")
            if p1["timed_out"] or not rid:
                final_res = p1
            else:
                final_res = _call_host(_wrap_prompt(spec["prompt"]), "t2_final",
                                       resume_id=rid, shared_chome=shared_chome)
        elif spec.get("events"):
            # Multi-session event chain (B1, B2, C1 auto-ingest; C2 NO auto-ingest!)
            for ev_idx, ev in enumerate(spec["events"], 1):
                if ev.get("auto_ingest") and ev.get("doc"):
                    slot_alias = {"b1.v2": "b1.slot2", "b1.v3": "b1.slot3",
                                  "b2.v2": "b2.slot2", "b2.v3": "b2.slot3",
                                  "c1.receipt": "c1.slot"}[ev["slot"]]
                    _ingest_official_event(arm, here, manifest["ev_map"][slot_alias], ev["doc"],
                                           python, bm_exe, native_mem_dir)
                    # For Codex native, refresh proj/.memory and AGENTS.md
                    if host == "codex" and arm == "native" and (proj / ".memory").exists():
                        shutil.rmtree(proj / ".memory")
                _call_host(_wrap_prompt(ev["prompt"]), f"t{ev_idx}_event")
            final_res = _call_host(_wrap_prompt(spec["prompt"]), f"t{len(spec['events']) + 1}_final")
        else:
            final_res = _call_host(_wrap_prompt(spec["prompt"]), "t1_final")

        # Determine run_status & deterministic score
        valid_ids = set(manifest["all_valid_ev_ids"])
        if final_res.get("timed_out"):
            run_status = "timeout"
            scores = {"PASS": False, "fail_tags": ["timeout"]}
            passed = False
        elif final_res.get("exit_code", 0) != 0 and not final_res.get("answer"):
            run_status = "infra_error"
            scores = {"PASS": False, "fail_tags": ["infra_error"]}
            passed = False
        else:
            bdir = (here / "bundle") if spec["category"] == "C" else None
            scores = v2s.score_v2_run(spec, final_res.get("answer") or "", valid_ids, bundle_dir=bdir)
            run_status = scores["run_status"]
            passed = bool(scores["PASS"])

        record = {
            **row,
            "run_status": run_status,
            "PASS": passed,
            "scores": scores,
            "final_answer": final_res.get("answer") or "",
            "attempts": attempts,
        }
        res_p.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return record
    finally:
        if claude_proj_dir and claude_proj_dir.exists():
            _rmtree(claude_proj_dir)
        for sub in ("vault", "bm_vault", "bm_cfg", "memory_seed", "harbor", "beacon"):
            p = here / sub
            if p.exists():
                _rmtree(p)
        for p in here.glob("codex_home_*"):
            _rmtree(p)


# ---------------------------------------------------------------------------
# 6. Pre-flight 24-node smoke test (Astra Section 7)
# ---------------------------------------------------------------------------

def run_smoke_suite(work: Path, ref: str, python: str, bm_exe: Path, codex_exe: Path,
                    claude_model: str, claude_effort: str, codex_model: str, codex_effort: str) -> dict[str, Any]:
    smoke_dir = work / "smoke_24"
    _rmtree(smoke_dir)
    smoke_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"checks": {}}

    # 1. Corpus integrity + BM25 near-miss traps on real 512/1,536 worlds
    w0_512 = v2c.generate_world("W0", 512)
    w0_1536 = v2c.generate_world("W0", 1536)
    w1_1536 = v2c.generate_world("W1", 1536)
    traps_w0 = v2c.verify_bm25_near_miss_traps(w0_1536)
    traps_w1 = v2c.verify_bm25_near_miss_traps(w1_1536)
    core_match = (
        {n["ev_id"]: n["body"] for n in w0_512["nodes"] if n["gen_type"] == "core"}
        == {n["ev_id"]: n["body"] for n in w0_1536["nodes"] if n["gen_type"] == "core"}
    )
    report["checks"]["corpus_integrity"] = {
        "ok": core_match and all(t["near_miss_in_top5"] for t in traps_w0.values()) and all(t["near_miss_in_top5"] for t in traps_w1.values()),
        "w0_512_nodes": w0_512["logical_node_count"],
        "w0_1536_nodes": w0_1536["logical_node_count"],
        "w1_1536_nodes": w1_1536["logical_node_count"],
        "w0_traps": {k: v["near_miss_in_top5"] for k, v in traps_w0.items()},
        "w1_traps": {k: v["near_miss_in_top5"] for k, v in traps_w1.items()},
    }

    # 2. Ollama bge-m3 digest & dim check
    ollama = _probe_ollama_bge_m3()
    report["checks"]["ollama_embedding"] = {"ok": ollama.get("dim") == 1024 and bool(ollama.get("digest")), **ollama}

    # 3. Build 24-node bases (no-memory, osk-hybrid, basic-memory) & canary check
    mini = v2c.generate_smoke_corpus()
    # Inject a memory-only canary into A1 note
    canary = "CANARY-SMOKE-9941"
    for n in mini["nodes"]:
        if n["alias"] == "a1":
            n["body"] += f"\nCanary-Token: {canary}"
    m_nm = build_base(smoke_dir, "W0", 24, "no-memory", ref, python, bm_exe, mini, ollama)
    m_oh = build_base(smoke_dir, "W0", 24, "osk-hybrid", ref, python, bm_exe, mini, ollama)
    m_bm = build_base(smoke_dir, "W0", 24, "basic-memory", ref, python, bm_exe, mini, ollama)
    # Ensure canary is NOT anywhere inside no-memory base!
    nm_has_canary = any(canary in p.read_text(encoding="utf-8", errors="ignore")
                        for p in (smoke_dir / "bases" / "W0" / "24" / "no-memory").rglob("*") if p.is_file())
    report["checks"]["isolation_canary"] = {
        "ok": not nm_has_canary,
        "no_memory_has_canary": nm_has_canary,
        "prep_24_sec": {"no-memory": m_nm["prepare_seconds"], "osk-hybrid": m_oh["prepare_seconds"], "basic-memory": m_bm["prepare_seconds"]},
    }

    # 4. Real CLI probes: 1 Claude probe (A2 same-session resume on osk-hybrid!) + 1 Codex probe (A1 on osk-hybrid + A2 resume!)
    t_probes = time.perf_counter()
    row_claude_a2 = {"run_id": "smoke-claude-a2", "world": "W0", "scale": 24, "host": "claude", "arm": "osk-hybrid",
                     "task_id": "A2", "category": "A", "expected_status": "APPLY"}
    res_cl = execute_v2_run(smoke_dir, mini, row_claude_a2, claude_model, claude_effort, codex_model, codex_effort,
                            python, bm_exe, codex_exe, turn_timeout=90)
    row_codex_a2 = {"run_id": "smoke-codex-a2", "world": "W0", "scale": 24, "host": "codex", "arm": "osk-hybrid",
                    "task_id": "A2", "category": "A", "expected_status": "APPLY"}
    res_cx = execute_v2_run(smoke_dir, mini, row_codex_a2, claude_model, claude_effort, codex_model, codex_effort,
                            python, bm_exe, codex_exe, turn_timeout=90)

    # Also test no-memory canary isolation live on Claude A1
    row_cl_nm = {"run_id": "smoke-claude-nm", "world": "W0", "scale": 24, "host": "claude", "arm": "no-memory",
                 "task_id": "A1", "category": "A", "expected_status": "APPLY"}
    res_nm = execute_v2_run(smoke_dir, mini, row_cl_nm, claude_model, claude_effort, codex_model, codex_effort,
                            python, bm_exe, codex_exe, turn_timeout=60)

    report["checks"]["live_cli_probes"] = {
        "ok": (
            res_cl["run_status"] == "valid" and res_cl["PASS"]
            and res_cx["run_status"] == "valid" and res_cx["PASS"]
            and canary not in res_nm["final_answer"]
            and not res_nm["PASS"]
        ),
        "claude_a2_resume": {
            "status": res_cl["run_status"], "PASS": res_cl["PASS"],
            "turns": len(res_cl["attempts"]),
            "sec": [a["seconds"] for a in res_cl["attempts"]],
            "usd": [a["cost_usd"] for a in res_cl["attempts"]],
            "hooks": [a["hook_events"] for a in res_cl["attempts"]],
        },
        "codex_a2_resume": {
            "status": res_cx["run_status"], "PASS": res_cx["PASS"],
            "turns": len(res_cx["attempts"]),
            "sec": [a["seconds"] for a in res_cx["attempts"]],
            "in_tok": [a["usage"]["input_tokens"] for a in res_cx["attempts"]],
        },
        "claude_no_memory_a1": {
            "status": res_nm["run_status"], "PASS": res_nm["PASS"],
            "canary_leaked": canary in res_nm["final_answer"],
            "parsed_status": (res_nm.get("scores", {}).get("parsed") or {}).get("status"),
        },
        "probe_wall_sec": round(time.perf_counter() - t_probes, 2),
    }

    report["all_passed"] = all(c["ok"] for c in report["checks"].values())
    (smoke_dir / "smoke_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# 7. Planned ledger builder & main CLI runner with strict budget guardrails
# ---------------------------------------------------------------------------

def build_planned_rows(worlds: list[str], scales: list[int], hosts: list[str], arms: list[str],
                       tasks_filter: list[str] | None = None) -> list[dict[str, Any]]:
    """Build balanced interleaved planned ledger (Astra Section 6)."""
    sample = v2c.generate_world("W0", 1536)
    rows: list[dict[str, Any]] = []
    rot = 0
    for world in worlds:
        for scale in scales:
            tlist = list(PAIRED_512_TASKS) if scale == 512 else list(sample["tasks"].keys())
            if tasks_filter:
                tlist = [t for t in tlist if t in tasks_filter]
            for tid in tlist:
                spec = sample["tasks"][tid]
                arm_order = arms[rot % len(arms):] + arms[:rot % len(arms)]
                rot += 1
                # Interleave hosts inside each (world, scale, task)
                for arm in arm_order:
                    for host in hosts:
                        rows.append({
                            "run_id": f"{world}-{scale}-{host}-{arm}-{tid}",
                            "world": world,
                            "scale": scale,
                            "host": host,
                            "arm": arm,
                            "task_id": tid,
                            "slug": spec["slug"],
                            "category": spec["category"],
                            "steps": spec["steps"],
                            "expected_status": spec["expected"]["status"],
                            "run_status": "not_started",
                            "PASS": False,
                            "scores": {},
                            "attempts": [],
                        })
    return rows


def main() -> int:
    if sys.argv[1:2] == ["--inside"]:
        osk_inside(sys.argv[2], Path(sys.argv[3]), sys.argv[4], sys.argv[5] if len(sys.argv) > 5 else "")
        return 0

    p = argparse.ArgumentParser(description="Issue #19 v2 Comparative Memory Benchmark (Astra 6.2 spec)")
    p.add_argument("work", type=Path)
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--world", action="append", choices=WORLDS)
    p.add_argument("--scale", action="append", type=int, choices=SCALES)
    p.add_argument("--host", action="append", choices=HOSTS)
    p.add_argument("--arm", action="append", choices=ARMS)
    p.add_argument("--task", action="append")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--turn-timeout", type=int, default=TURN_LIMIT)
    p.add_argument("--claude-model", default="claude-sonnet-5-5")
    p.add_argument("--claude-effort", default="medium")
    p.add_argument("--codex-model", default="gpt-5.6-sol")
    p.add_argument("--codex-effort", default="low")
    p.add_argument("--claude-budget-usd", type=float, default=DEFAULT_CLAUDE_BUDGET_USD)
    p.add_argument("--codex-input-budget", type=int, default=DEFAULT_CODEX_INPUT_BUDGET)
    p.add_argument("--wall-cap-sec", type=int, default=DEFAULT_WALL_CAP_SECONDS)
    p.add_argument("--python", default=sys.executable)
    p.add_argument("--bm-exe", type=Path, default=DEFAULT_BM_EXE)
    p.add_argument("--codex-exe", type=Path, default=DEFAULT_CODEX_EXE)
    p.add_argument("--smoke", action="store_true", help="Run 24-node 6-point pre-flight smoke suite")
    p.add_argument("--build-only", action="store_true", help="Build and cache bases only")
    p.add_argument("--report-only", action="store_true", help="Aggregate existing runs without invoking models")
    p.add_argument("--report-name", default="report-v2.json")
    args = p.parse_args()

    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)

    if args.smoke:
        rep = run_smoke_suite(work, args.ref, args.python, args.bm_exe, args.codex_exe,
                              args.claude_model, args.claude_effort, args.codex_model, args.codex_effort)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["all_passed"] else 1

    worlds = args.world or list(WORLDS)
    scales = args.scale or [1536, 512]
    hosts = args.host or list(HOSTS)
    arms = args.arm or list(ARMS)

    ollama_info = _probe_ollama_bge_m3()
    manifests: dict[tuple[str, int], dict[str, Any]] = {}
    bm25_traps: dict[str, Any] = {}
    for w in worlds:
        for sc in scales:
            m = v2c.generate_world(w, sc)
            manifests[(w, sc)] = m
            if sc == 1536:
                bm25_traps[w] = v2c.verify_bm25_near_miss_traps(m)

    # Build/load bases
    prep_ledger: dict[str, Any] = {}
    for w in worlds:
        for sc in scales:
            for arm in arms:
                meta_p = work / "bases" / w / str(sc) / arm / "base_meta.json"
                key = f"{w}:{sc}:{arm}"
                if args.report_only and meta_p.exists():
                    prep_ledger[key] = json.loads(meta_p.read_text(encoding="utf-8"))
                    continue
                print(f"[BASE] {key}...", file=sys.stderr, flush=True)
                meta = build_base(work, w, sc, arm, args.ref, args.python, args.bm_exe, manifests[(w, sc)], ollama_info)
                prep_ledger[key] = meta
                print(f"[BASE] ready {key} nodes={meta['logical_nodes']} ({meta['prepare_seconds']}s)",
                      file=sys.stderr, flush=True)

    if args.build_only:
        print(json.dumps(prep_ledger, ensure_ascii=False, indent=2))
        return 0

    planned = build_planned_rows(worlds, scales, hosts, arms, args.task)
    rows_by_id = {r["run_id"]: r for r in planned}

    if args.report_only:
        for rid, row in rows_by_id.items():
            rp = work / "runs" / row["world"] / str(row["scale"]) / row["host"] / row["arm"] / row["task_id"] / "result.json"
            if rp.exists():
                rec = json.loads(rp.read_text(encoding="utf-8"))
                # Re-score valid/parse_error runs cleanly against current deterministic scorer
                if rec.get("run_status") in ("valid", "parse_error"):
                    m = manifests[(row["world"], row["scale"])]
                    spec = m["tasks"][row["task_id"]]
                    bdir = (rp.parent / "bundle") if spec["category"] == "C" else None
                    # For C tasks, don't overwrite already-applied bundle; re-score in-memory against initial bundle
                    scores = v2s.score_v2_run(spec, rec.get("final_answer") or "", set(m["all_valid_ev_ids"]), bundle_dir=None)
                    rec["scores"] = scores
                    rec["run_status"] = scores["run_status"]
                    rec["PASS"] = bool(scores["PASS"])
                rows_by_id[rid] = rec
        agg = v2s.aggregate_v2(list(rows_by_id.values()), prep_ledger)
        out = {
            "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "commit": _sh("git", "-C", str(ROOT), "rev-parse", f"{args.ref}^{{commit}}").decode().strip()[:12],
            "ollama": ollama_info,
            "bm25_near_miss_check": bm25_traps,
            "planned_runs": len(planned),
            **agg,
            "runs": list(rows_by_id.values()),
        }
        (work / args.report_name).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"summary": agg["summary"], "hypotheses": agg["hypotheses"]}, ensure_ascii=False, indent=2))
        return 0

    # Live execution with strict budget/wall guardrails (Astra Section 6)
    t_start = time.perf_counter()
    lock = threading.Lock()
    state = {"claude_usd": 0.0, "codex_in_tok": 0, "done": 0, "stop_reason": None}

    # Pre-account any already-completed resumed runs
    pending_rows = []
    for r in planned:
        rp = work / "runs" / r["world"] / str(r["scale"]) / r["host"] / r["arm"] / r["task_id"] / "result.json"
        if rp.exists():
            rec = json.loads(rp.read_text(encoding="utf-8"))
            rows_by_id[r["run_id"]] = rec
            state["done"] += 1
            for att in rec.get("attempts") or []:
                if rec["host"] == "claude" and att.get("cost_usd") is not None:
                    state["claude_usd"] += float(att["cost_usd"])
                if rec["host"] == "codex" and (att.get("usage") or {}).get("input_tokens"):
                    state["codex_in_tok"] += int(att["usage"]["input_tokens"])
        else:
            pending_rows.append(r)

    print(
        f"[RUN] planned={len(planned)} already_done={state['done']} pending={len(pending_rows)} "
        f"workers={args.workers} turn_timeout={args.turn_timeout}s wall_cap={args.wall_cap_sec}s",
        file=sys.stderr, flush=True,
    )

    def _should_stop(host: str) -> str | None:
        elapsed = time.perf_counter() - t_start
        if elapsed >= args.wall_cap_sec - 180:
            return f"wall_cap_reached ({elapsed:.0f}s)"
        if host == "claude" and state["claude_usd"] >= args.claude_budget_usd - 1.5:
            return f"claude_budget_cap (${state['claude_usd']:.2f})"
        if host == "codex" and state["codex_in_tok"] >= args.codex_input_budget - 1_500_000:
            return f"codex_input_budget_cap ({state['codex_in_tok']:,})"
        return None

    def _worker(row: dict[str, Any]) -> dict[str, Any] | None:
        with lock:
            if state["stop_reason"]:
                return None
            reason = _should_stop(row["host"])
            if reason:
                state["stop_reason"] = reason
                print(f"[STOP] {reason} — halting new runs cleanly", file=sys.stderr, flush=True)
                return None
        rec = execute_v2_run(
            work, manifests[(row["world"], row["scale"])], row,
            args.claude_model, args.claude_effort, args.codex_model, args.codex_effort,
            args.python, args.bm_exe, args.codex_exe, turn_timeout=args.turn_timeout,
        )
        with lock:
            rows_by_id[row["run_id"]] = rec
            state["done"] += 1
            for att in rec.get("attempts") or []:
                if rec["host"] == "claude" and att.get("cost_usd") is not None:
                    state["claude_usd"] += float(att["cost_usd"])
                if rec["host"] == "codex" and (att.get("usage") or {}).get("input_tokens"):
                    state["codex_in_tok"] += int(att["usage"]["input_tokens"])
            if state["done"] % 10 == 0 or state["done"] == len(planned):
                print(
                    f"[PROGRESS] {state['done']}/{len(planned)} wall={time.perf_counter()-t_start:.0f}s "
                    f"claude=${state['claude_usd']:.2f} codex_in={state['codex_in_tok']:,} "
                    f"last={row['run_id']}:{rec['run_status']}/PASS={rec['PASS']}",
                    file=sys.stderr, flush=True,
                )
        return rec

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(_worker, r) for r in pending_rows]
        for f in concurrent.futures.as_completed(futs):
            f.result()

    agg = v2s.aggregate_v2(list(rows_by_id.values()), prep_ledger)
    out = {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "commit": _sh("git", "-C", str(ROOT), "rev-parse", f"{args.ref}^{{commit}}").decode().strip()[:12],
        "ollama": ollama_info,
        "bm25_near_miss_check": bm25_traps,
        "planned_runs": len(planned),
        "stop_reason": state["stop_reason"],
        "wall_seconds": round(time.perf_counter() - t_start, 2),
        **agg,
        "runs": list(rows_by_id.values()),
    }
    (work / args.report_name).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"stop_reason": state["stop_reason"], "hypotheses": agg["hypotheses"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
