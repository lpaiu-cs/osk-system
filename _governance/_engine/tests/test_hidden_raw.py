"""Cited-record storage checks in an isolated vault; no live vault or GUI claims.

The engine reads and writes only the root `_cited/.records/*.txt`. Records left in an old place (scope
`_cited/`·`_raw/`, `00_Person/_cited/`) or as `.md` storage are not read: a coordinate spelled with an old
path still names the root record of the same name, the old-format check reports what is left, and only
`osk doctor --migrate` (`raw.consolidate`) moves it (Mechanism §5 4항 · §8 9항 · §9 5항)."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import fnmatch
import os
from pathlib import Path
import sys
import tempfile
from unittest import mock


def main():
    with tempfile.TemporaryDirectory(prefix="osk-hidden-raw-") as folder:
        os.environ["OSK_VAULT_ROOT"] = folder
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from osk import cli, core, contract, distillation as D, doctor, graph, old_formats, raw, validate, write
        from osk import evidence_migration as em
        from osk.vault import Vault
        VAULT = Vault.open()
        validate.make_mini_vault(VAULT, folder)
        root = VAULT.root
        assert root == Path(folder).resolve()
        base = root / "00_Scope/W1/_raw"
        base.mkdir(exist_ok=True)
        cited = root / "_cited/.records"

        def append_round(session, record, user, agent, space=None):
            r = raw.append_rounds(VAULT, session, record, [{"user": user, "agent": agent}], space)
            return {"path": r["path"], "index": r["indices"][0], "round_ref": r["round_refs"][0]}

        def reject(fn, *args, **kwargs):
            try:
                fn(*args, **kwargs)
            except (ValueError, OSError):
                return
            raise AssertionError("unsafe operation accepted")

        def rel(p):
            return p.relative_to(root).as_posix()

        def put(p, data):
            p.parent.mkdir(parents=True, exist_ok=True)     # 이관은 비운 옛 자리를 걷는다
            p.write_bytes(data)

        # New writes are neither Markdown files nor Obsidian wiki links, and live in the root _cited.
        first = append_round("hidden-test", "new", "observation", "answer", "00_Scope/W1")
        new = root / first["path"]
        assert new.suffix == ".txt" and new.parent == cited          # 루트 `_cited/` (헌법 4조 3항)
        assert "[[" not in first["round_ref"]
        assert not (base / "new.md").exists() and not (base / ".records/new.txt").exists()
        # 옛 scope 자리의 표기는 같은 이름의 루트 기록으로 접힌다(Mechanism §8 9항)
        assert raw.read_round(VAULT, "[[00_Scope/W1/_cited/new.md#1]]")["text"] == raw.read_round(VAULT, first["round_ref"])["text"]
        assert graph.Index(VAULT).resolve("00_Scope/W1/_cited/new.md") == ("nonnode", ("raw", None))
        assert graph.Index(VAULT).resolve(first["path"]) == ("nonnode", ("raw", None))
        reject(raw.write_raw, VAULT, base / "bypass.md", "not allowed")
        reject(raw.write_raw, VAULT, base / ".records" / "bypass.txt", raw.round_block(1, "q", "a"))   # 옛 자리에 쓰지 않는다
        assert not (base / "bypass.md").exists() and not (base / ".records/bypass.txt").exists()
        url = "https://example.invalid/_raw/evidence.md#1"
        assert raw.canonical_ref(VAULT, url) == url
        assert write._as_links(VAULT, "derived-from", url) == f"[[{url}]]"
        assert write._as_links(VAULT, "derived-from", f"[[{url}]]") == f"[[{url}]]"
        assert write._as_links(VAULT, "derived-from", f"[[ {url} ]]") == f"[[ {url} ]]"
        assert raw.canonical_ref(VAULT, "[[ 00_Scope/W1/_cited/new.md#1 ]]") == first["round_ref"]
        assert raw.canonical_ref(VAULT, "00_Scope/W1/_cited/new.md #1") == first["round_ref"]
        # 한 읽기가 들고 다니는 색인(`Records`)도 같은 자리를 찾는다 — 디렉터리는 한 번만 읽는다
        records = raw.Records(VAULT)
        assert raw.canonical_ref(VAULT, "[[ 00_Scope/W1/_cited/new.md#1 ]]", records) == first["round_ref"]
        assert graph.Index(VAULT).resolve("00_Scope/W1/_cited/new.md", records) == ("nonnode", ("raw", None))
        assert records.raw_file(first["path"]) == raw.raw_file(VAULT, first["path"]) == new
        assert graph.Index(VAULT).resolve(url) == ("external",)
        reject(append_round, "hidden-test", "x" * 253, "q", "a")
        # A contained symlink must not move another scope's canonical record.
        with mock.patch.object(raw, "resolve_in_root", return_value=new):
            reject(raw._record_pair, VAULT, base / "redirect.md")

        # A record in an old place is not read: its coordinate does not resolve, the record index and listing
        # skip it, and a same-name append is refused — a second root record would give `Legacy#1` two meanings.
        old = base / "Legacy.MD"
        original = (f"## 1\n\n{raw._CODEX_V2}\n\n### user\n\n질문\r\n\\## 2\n\n### agent\n\n답변\n"
                    .replace("\n", "\r\n").encode())
        put(old, original)
        legacy = "[[00_Scope/W1/_raw/Legacy.MD#1]]"
        reject(raw.read_round, VAULT, legacy)
        assert "Legacy" not in raw.Records(VAULT).names
        assert {r["record"] for r in raw.list_records(VAULT)["records"]} == {"new"}
        reject(append_round, "hidden-test", "Legacy", "new question", "new answer")
        assert old.read_bytes() == original and not list(cited.glob("Legacy*"))
        # The old-format check reports it by path alone, and the validator fails on it whatever is activated.
        assert old_formats.scan(VAULT)["records"] == ["00_Scope/W1/_raw/Legacy.MD"]
        # On a case-sensitive host `glob("*.md")` does not return `Legacy.MD`; the listing must not depend on it,
        # or the record is neither read nor reported nor migrated there.
        host_glob = Path.glob

        def strict_glob(self, pattern, **kw):
            return (p for p in host_glob(self, pattern, **kw)
                    if fnmatch.fnmatchcase(p.name, pattern.rsplit("/", 1)[-1]))
        with mock.patch.object(Path, "glob", strict_glob):
            assert old_formats.scan(VAULT)["records"] == ["00_Scope/W1/_raw/Legacy.MD"]
            assert raw.consolidate(VAULT)["count"] == 1
        rep = validate.run(VAULT, cli.published_tools)
        failed = {name: errs for f in rep["fail"] for name, errs in f.items()}
        assert rep["old_formats"]["records"] == 1 and "doctor --migrate" in failed["Legacy formats"][0], rep

        # CRLF, Unicode, escaped headings and markers survive a byte-exact move into the root.
        assert raw.consolidate(VAULT)["count"] == 1 and old.read_bytes() == original
        moved = raw.consolidate(VAULT, apply=True)
        dest = root / moved["files"][0]["to"]
        assert dest == cited / "Legacy.txt" and not old.exists() and dest.read_bytes() == original
        assert raw.read_round(VAULT, legacy)["text"] == raw.recalled_text(original.decode())
        assert raw.consolidate(VAULT, apply=True)["count"] == 0
        assert {r["record"] for r in raw.list_records(VAULT)["records"]} == {"new", "Legacy"}
        assert raw.record_path(VAULT, "W1", "LEGACY") == dest
        assert old_formats.scan(VAULT)["records"] == []

        # A same-name copy left behind is held, never merged or overwritten.
        put(old, original)
        held = raw.consolidate(VAULT, apply=True)
        assert held["count"] == 0 and [c["path"] for c in held["conflicts"]] == [rel(old)], held
        assert old.read_bytes() == dest.read_bytes() == original
        old.unlink()  # Test fixture cleanup only.

        # `.md` storage in the root is old as well: unread, refused, and moved into `.records/`.
        root_md = root / "_cited" / "rootmd.md"
        put(root_md, raw.round_block(1, "q", "a").encode())
        reject(raw.read_round, VAULT, "_cited/rootmd.md#1")
        reject(append_round, "hidden-test", "rootmd", "q2", "a2")
        assert old_formats.scan(VAULT)["records"] == ["_cited/rootmd.md"]
        assert [m["to"] for m in raw.consolidate(VAULT, apply=True)["files"]] == ["_cited/.records/rootmd.txt"]
        assert raw.read_round(VAULT, "_cited/rootmd.md#1")["index"] == 1
        assert append_round("hidden-test", "rootmd", "q2", "a2")["index"] == 2
        # A root `.md` copy that sits beside the `.txt` record of the same name may be another record: until
        # the conflict is cleared the `.md` spelling resolves to neither, the `.txt` spelling keeps naming the
        # record, and consolidation holds the copy (PR 490 review).
        put(root_md, raw.round_block(1, "another q", "another a").encode())
        try:
            raw.read_round(VAULT, "_cited/rootmd.md#1")
            raise AssertionError("a `.md` spelling resolved to the `.txt` record beside a held `.md` copy")
        except write.WriteError as e:
            assert "A legacy record remains at _cited/rootmd.md" in e.violations[0], e.violations
        assert raw.canonical_ref(VAULT, "_cited/rootmd.md#1") != raw.canonical_ref(VAULT, "_cited/.records/rootmd.txt#1")
        assert raw.read_round(VAULT, "_cited/.records/rootmd.txt#2")["index"] == 2
        assert [c["path"] for c in raw.consolidate(VAULT)["conflicts"]] == ["_cited/rootmd.md"]
        root_md.unlink()  # Test fixture cleanup only.
        assert raw.read_round(VAULT, "_cited/rootmd.md#2")["index"] == 2

        # NFC/NFD duplicates can coexist even on Windows. Never choose one.
        for directory, suffix in ((base, ".md"), (base / ".records", ".txt")):
            duplicates = [directory / (stem + suffix) for stem in ("caf\u00e9", "cafe\u0301")]
            for i, path in enumerate(duplicates):
                put(path, raw.round_block(1, f"different source {i}", "a").encode())
            frozen = {path: path.read_bytes() for path in duplicates}
            if not os.path.samefile(*duplicates):
                # APFS/HFS+ fold normalization: there one physical record exists and nothing is to choose.
                reject(raw.record_path, VAULT, "W1", "caf\u00e9")
                reject(append_round, "hidden-test", "caf\u00e9", "q2", "a2")
                plan = raw.consolidate(VAULT, apply=True)
                assert plan["count"] == 0 and len(plan["conflicts"]) == 2, plan
            assert all(path.read_bytes() == data for path, data in frozen.items())
            for path in duplicates:
                path.unlink(missing_ok=True)  # Isolated conflicting fixtures only.

        # Old 255-byte filenames move without shortening; an old-place coordinate then reads the root record.
        # This also runs on ext4: .txt on the old stem would raise ENAMETOOLONG.
        for name in ("x" * 252, "가" * 84, "e\u0301" * 84):
            old = base / (name + ".md")
            original = raw.round_block(1, "q", "a").encode()
            put(old, original)
            ref = f"00_Scope/W1/_raw/{name}.md#1"
            reject(raw.read_round, VAULT, ref)
            raw.consolidate(VAULT, apply=True)
            dest = raw.record_path(VAULT, "W1", name)
            assert dest.name == "record.txt" and dest.parent.name == name and dest.parent.parent == cited
            assert all(len(p.encode("utf-8")) <= 255 for p in dest.relative_to(root).parts)
            assert dest.read_bytes() == original and not old.exists()
            assert raw.read_round(VAULT, ref)["text"] == raw.read_round(VAULT, str(dest) + "#1")["text"]
            assert raw.canonical_ref(VAULT, ref) == raw.canonical_ref(VAULT, str(dest) + "#1")
            assert raw.canonical_ref(VAULT, ref, raw.Records(VAULT)) == raw.canonical_ref(VAULT, ref)
            alternate = write.unicodedata.normalize("NFC", name.upper())
            assert raw.record_path(VAULT, "W1", alternate) == dest
            assert append_round("hidden-test", alternate, "q2", "a2")["index"] == 2
            assert dest.read_bytes().startswith(original)
            assert name in {r["record"] for r in raw.list_records(VAULT)["records"]}
            # No old/new ambiguity or normalization-equivalent directory twin.
            put(old, original)
            assert [c["path"] for c in raw.consolidate(VAULT, apply=True)["conflicts"]] == [rel(old)]
            old.unlink()
            normalized = write.unicodedata.normalize("NFC", name)
            if normalized != name:
                twin = cited / normalized
                if twin.exists():  # Normalization-insensitive FS: the twin is dest.parent.
                    assert os.path.samefile(twin, dest.parent)
                else:
                    twin.mkdir()
                    reject(raw.record_path, VAULT, "W1", name)
                    reject(raw.Records(VAULT).raw_file, ref.split("#")[0])
                    reject(append_round, "hidden-test", name, "q3", "a3")
                    twin.rmdir()
                flat = cited / (normalized + ".txt")
                flat.write_bytes(original)
                reject(raw.record_path, VAULT, "W1", name)
                reject(raw.Records(VAULT).raw_file, ref.split("#")[0])
                flat.unlink()
        assert raw.consolidate(VAULT, apply=True)["count"] == 0

        # New maximum-length names use the same lossless layout.
        fresh_long = append_round("hidden-test", "z" * 252, "q", "a")
        assert (root / fresh_long["path"]).name == "record.txt"
        assert "_cited" in Path(fresh_long["path"]).parts

        # A failed move keeps old bytes; retry converges without changing rounds.
        crash = base / "crash.md"
        put(crash, raw.round_block(1, "q", "a").encode())
        with mock.patch.object(raw.ml, "move_file", side_effect=OSError("injected move failure")):
            reject(raw.consolidate, VAULT, apply=True)
        assert crash.is_file()
        raw.consolidate(VAULT, apply=True)
        assert raw.read_round(VAULT, "00_Scope/W1/_raw/crash.md#1")["index"] == 1

        # Receipts that name a source with an old-place path verify after the move; the round is bound by its
        # evidence line.
        record = base / "proof.md"
        put(record, raw.round_block(1, "durable observation", "verified result").encode())
        raw.consolidate(VAULT, apply=True)
        ref = "[[00_Scope/W1/_raw/proof.md#1]]"
        out = D.create_node(VAULT, {"key": "legacy-proof", "sources": [ref], "hub": "W1"},
                            title="hidden-raw-proof", summary="preserved observation",
                            body="The observed result is retained.\n\n# 관측\n\n"
                                 "- 2026-10-31 · `proof#1` — durable observation",
                            drafter="test-model", space="00_Scope/W1")
        assert out["distillation"]["status"] == "complete", out
        target = root / out["path"]
        saved = target.read_bytes()
        assert "derived-from" not in contract.parse(target).meta
        historic = D.status(VAULT, "legacy-proof")
        historic["sources"][0].update(ref=ref, path="00_Scope/W1/_raw/proof.md")
        assert D.verify_receipt(VAULT, historic)["status"] == "complete"
        assert D.status(VAULT, "legacy-proof")["status"] == "complete"
        append_round("hidden-test", "proof", "later", "reply")
        assert D.verify_receipt(VAULT, historic)["status"] == "complete"
        proof_path = raw.raw_file(VAULT, "00_Scope/W1/_raw/proof.md")
        assert proof_path == cited / "proof.txt"
        proof_path.write_bytes(proof_path.read_bytes().replace(b"verified result", b"tampered result"))
        assert D.verify_receipt(VAULT, historic)["status"] == "pending"
        proof_path.write_bytes(proof_path.read_bytes().replace(b"tampered result", b"verified result"))
        assert D.verify_receipt(VAULT, historic)["status"] == "complete"
        reject(raw.read_round, VAULT, "../../outside.md#1")
        assert not list(base.rglob("*.md")) and not list(base.rglob("*.MD")) and not list(base.rglob("*.txt"))

        # `doctor --migrate` gathers old-place records into the root `_cited/` (Mechanism §9 5항): it applies
        # in one call and keeps bytes and old-place coordinates. A copy
        # shadowed by a root record is reported, never moved.
        before = {}
        for name in ("alpha", "beta"):
            put(base / ".records" / f"{name}.txt", raw.round_block(1, f"{name} question", "a").encode())
            before[name] = raw.recalled_text((base / ".records" / f"{name}.txt").read_text(encoding="utf-8"))
        shadow = base / ".records" / "new.txt"
        put(shadow, raw.round_block(1, "older copy", "a").encode())
        frozen = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
        plan = raw.consolidate(VAULT)
        assert plan["count"] == len(before) and not plan["applied"], plan
        assert [c["path"] for c in plan["conflicts"]] == ["00_Scope/W1/_raw/.records/new.txt"], plan
        records = "Citation records in the old location → `_cited/` at the vault root (v5.2)"
        rep, code = doctor.vault(VAULT, cli.published_tools)
        checks = {i["check"]: i for i in rep["items"]}
        assert checks[records]["level"] == "warn" and "Record conflict" in checks, rep["items"]
        legacy = checks["Validation: Legacy formats"]
        assert legacy["level"] == "fail" and "doctor --migrate" in legacy["fix"], checks
        rep, code = doctor.migrate(VAULT, plan_only=True)
        assert code == 0 and rep["ok"] and "approval_required" not in rep, rep
        assert dict(rep["plan"]["migrations"]) == {records: [[m["from"], m["hash"]] for m in plan["files"]]}, rep
        assert rep["plan"]["root"] == str(root)            # worktree마다 계획은 별개다
        assert {p: p.read_bytes() for p in base.rglob("*") if p.is_file()} == frozen   # 계획은 옮기지 않는다
        changed = base / ".records" / "alpha.txt"
        put(changed, frozen[changed] + b"\n")       # 다른 해시는 다른 계획이다
        changed_plan, code = doctor.migrate(VAULT, plan_only=True)
        assert code == 0 and changed_plan["review_id"] != rep["review_id"] and changed.exists()
        put(changed, frozen[changed])
        rep, code = doctor.migrate(VAULT)
        assert code == 0 and [(a["migration"], a["count"]) for a in rep["applied"]] == [(records, len(before))], rep
        # Mechanism §5: each move is in the migration ledger before it runs, and the manifest opens with every
        # record and closes with the result and the conflicts held (#317 review).
        moved = [e for e in core.ledger_read(em.events_path(VAULT)) if e.get("rule") == raw.CONSOLIDATE_RULE
                 and e["source"] in {m["from"] for m in plan["files"]}]
        assert [(e["kind"], e["source"], e["before"]) for e in moved] == [
            ("move", m["from"], m["hash"]) for m in plan["files"]], moved
        assert rep["applied"][0]["manifest"].endswith(".txt"), rep
        listing = (root / rep["applied"][0]["manifest"]).read_text(encoding="utf-8")
        assert all(f"`{m['from']}` → `{m['to']}`" in listing for m in plan["files"]), listing
        assert "## Results" in listing and "→ Deferred — " in listing, listing
        assert {i["check"]: i["level"] for i in doctor.vault(VAULT, cli.published_tools)[0]["items"]}[records] == "ok"
        assert [p for p in base.rglob("*") if p.is_file()] == [shadow]
        assert old_formats.scan(VAULT)["records"] == ["00_Scope/W1/_raw/.records/new.txt"]   # 보류한 사본은 남아 알린다
        for m in plan["files"]:
            dest = root / m["to"]
            assert dest.parent == cited and core.sha256_file(dest) == m["hash"]
        for name, text in before.items():
            assert raw.read_round(VAULT, f"00_Scope/W1/_raw/{name}.md#1")["text"] == text   # 옛 자리의 표기
        # 사본이 보류돼 남은 옛 자리의 표기는 루트의 같은 이름 기록으로 풀지 않는다 — 이름만 같은 다른 기록이다.
        # 풀면 그 좌표가 조용히 다른 라운드를 가리킨다. 사본이 없는 옛 자리의 표기는 그대로 루트로 풀린다(#455 감사)
        from osk import evidence
        held_ref, rooted = "00_Scope/W1/_raw/new.md#1", raw.read_round(VAULT, first["round_ref"])["text"]
        try:
            raw.read_round(VAULT, held_ref)
            raise AssertionError("a coordinate naming a held old-place copy resolved")
        except write.WriteError as e:
            assert "A legacy record remains at 00_Scope/W1/_raw/.records/new.txt" in e.violations[0], e.violations
        assert evidence.check(VAULT, held_ref) == f"Record not found: {held_ref}"
        assert evidence.check(VAULT, held_ref, records=raw.Records(VAULT)) == f"Record not found: {held_ref}"
        assert raw.canonical_ref(VAULT, held_ref) not in (first["round_ref"], raw.canonical_ref(VAULT, first["round_ref"]))
        assert raw.read_round(VAULT, "00_Scope/W1/_cited/new.md#1")["text"] == rooted
        assert target.read_bytes() == saved and D.verify_receipt(VAULT, historic)["status"] == "complete"
        assert raw.consolidate(VAULT)["count"] == 0
        shadow.unlink()
        assert old_formats.scan(VAULT)["records"] == []
        assert raw.read_round(VAULT, held_ref)["text"] == rooted and evidence.check(VAULT, held_ref) is None
        print("PASS hidden storage, old places unread and reported, byte identity, conflict/retry, provenance, "
              "consolidation")


if __name__ == "__main__":
    main()
