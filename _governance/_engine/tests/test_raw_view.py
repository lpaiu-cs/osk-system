"""Bounded selection/search and source identity; run directly, no live vault."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
from pathlib import Path
import sys
import tempfile


def main():
    with tempfile.TemporaryDirectory(prefix="osk-raw-view-") as folder:
        os.environ["OSK_VAULT_ROOT"] = folder
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from osk import core, distillation, graph, raw, raw_view, validate
        from osk.vault import Vault
        VAULT = Vault.open()
        validate.make_mini_vault(VAULT, folder)
        import mcp_server

        user = json.dumps({"content": [{"type": "text", "text": "Keep the cache rule and its limitation."}]})
        events = [
            {"type": "reasoning", "encrypted_content": "opaque-secret" * 100000},
            {"type": "function_call", "arguments": "routine args " * 50000},
            {"type": "function_call_output", "output": "padding " * 20000 + "CACHE_LIMIT was 16; measured on cold boot."},
            {"type": "function_call_output", "output": json.dumps({"encrypted_content": "opaque-secret", "result": "CACHE_LIMIT corrected to 8 after retest."})},
            {"type": "function_call", "call_id": "remote-check-77", "arguments": "read remote checksum"},
            {"type": "function_call_output", "call_id": "remote-check-77", "output": "abcdef0123456789"},
            {"type": "message", "role": "assistant", "phase": "commentary", "content": [{"text": "Retesting the cache."}]},
            {"type": "message", "role": "assistant", "phase": "final_answer", "content": [{"text": "Keep cache rule; confirm CACHE_LIMIT in the retest evidence."}]},
        ]
        agent = "\n\n".join(json.dumps(x) for x in events)
        first = raw.append_rounds(VAULT, "reading-test", "evidence", [{"user": user, "agent": agent}], "00_Scope/W1")
        ref = first["round_refs"][0]
        path = VAULT.root / first["path"]
        before = path.read_bytes()
        view = mcp_server.read_cited(ref, max_chars=100000)
        assert view["ok"] and view["view"] == "review", view
        assert view["chars"] > 1000000 and len(view["text"]) <= 6000
        assert "Keep the cache rule" in view["text"] and "confirm CACHE_LIMIT" in view["text"]
        # Later corrections win space, but the selected question and answer still read in order.
        assert view["text"].index("Retesting the cache.") < view["text"].index("confirm CACHE_LIMIT")
        parts = raw_view.project("### user\nFirst paragraph\n\nSecond paragraph\n### assistant\nReply")
        assert parts["text"].index("First paragraph") < parts["text"].index("Second paragraph") < parts["text"].index("Reply")
        assert "opaque-secret" not in view["text"] and "routine args" not in view["text"]
        assert "was 16" not in view["text"] and view["selection_only"]
        hits = mcp_server.read_cited(ref, query="CACHE_LIMIT")
        assert "was 16" in hits["text"] and "corrected to 8" in hits["text"], hits
        assert "opaque-secret" not in hits["text"] and len(hits["text"]) <= 6000
        command = mcp_server.read_cited(ref, query="remote checksum")
        assert "call remote-check-77" in command["text"]
        assert "abcdef0123456789" in mcp_server.read_cited(ref, query="remote-check-77")["text"]
        assert hits["hash"] == view["hash"] == distillation._source(VAULT, ref, graph.Index(VAULT))["hash"]
        assert path.read_bytes() == before, "reading must not rewrite immutable evidence"
        assert "opaque-secret" in raw.read_round(VAULT, ref, 3000000)["text"], "legacy full view changed"
        raw.append_rounds(VAULT, "reading-test", "evidence", [{"user": "next", "agent": "next answer"}], "00_Scope/W1")
        assert raw.read_round(VAULT, ref, view="review")["hash"] == view["hash"], "append changed source identity"
        for bad in (dict(query=""), dict(query="x" * 201), dict(view="full", query="cache")):
            assert not mcp_server.read_cited(ref, **bad)["ok"], bad
        assert not mcp_server.read_cited(first["path"], query="cache")["ok"]

        # Claude content arrays and unlabelled final answers remain useful;
        # thinking never becomes visible evidence, including inside search results.
        claude = ('### user\nActual question\n### agent\n### assistant\n'
                  + json.dumps([{"type": "thinking", "thinking": "private thought"},
                                {"type": "text", "text": "Last visible conclusion"}])
                  + '\n### user\n' + json.dumps([{"type": "tool_result", "content": "counterexample FOUND"}]))
        visible = raw_view.project(claude)
        assert "Actual question" in visible["text"] and "Last visible conclusion" in visible["text"]
        assert "private thought" not in visible["text"] and "counterexample" not in visible["text"]
        assert "counterexample FOUND" in raw_view.project(claude, query="counterexample found")["text"]
        assert raw_view.project(claude, query="private thought")["selected_events"] == 0
        native = "### user\n" + json.dumps({"native_trigger": "heartbeat", "previous_input": "old request"})
        triggered = raw_view.project(native)["text"]
        assert "native_trigger_context" in triggered and "· user]" not in triggered
        # Long plain material cannot masquerade as complete; explicit queries find
        # evidence in its middle without an instruction to page over all of it.
        plain = "begin " + "padding " * 10000 + "MIDDLE_FINDING measured" + "padding " * 10000 + " end"
        clipped = raw_view.project(plain, 200)
        assert clipped["truncated"] and len(clipped["text"]) <= 200
        assert "MIDDLE_FINDING measured" in raw_view.project(plain, query="MIDDLE_FINDING")["text"]
        assert not raw_view.project(plain, query="absent")["text"]

        # Plain dialogue can start with JSON-looking tokens. Never split a
        # number/boolean/object prefix from the condition it qualifies.
        for statement, query in (
                ("16 workers are sufficient.", "16 workers"),
                ("0.05 seconds is the measured ceiling.", "0.05 ceiling"),
                ("-2 is the lower bound.", "-2 bound"),
                ("true means enabled.", "true enabled"),
                ('"16 workers" is a quotation.', "16 workers quotation"),
                ('{"workers": 16}', "workers 16"),
                ('[{"workers": 16}]', "workers 16"),
                ('{"type": "message", "content": "example"} is literal prose.', "message literal prose")):
            chunk = "### user\n\n" + statement + "\n\n### agent\n\n### assistant\n\n" + statement
            for result in (raw_view.project(chunk), raw_view.project(chunk, query=query)):
                assert result["selected_events"] == 2 and statement in result["text"], result

        reference = {"type": "tool_evidence_ref", "native_result": "claude:user1:answer1",
                     "hash_scheme": "dialogue-tool-manifest-v1", "sha256": "a" * 64,
                     "calls": 1, "results": 1, "tools": ["Read"]}
        claude_ref = '### user\n\nQuestion\n\n### agent\n\n### assistant\n\n' + json.dumps([
            {"type": "text", "text": "Read result needs verification."}]) + "\n\n" + json.dumps(reference)
        shown = raw_view.project(claude_ref)
        assert "native_evidence_reference" in shown["text"] and "claude:user1:answer1" in shown["text"], shown
        assert "Read result needs verification." in shown["text"]

        # A review range read splits each turn: the user's words and the response have their own
        # budgets, one item may fill its side, and neither lends to the other (#219).
        long_user, long_answer = "ASK " + "u" * 4000 + " END", "SAY " + "a" * 4000 + " FIN"
        pair = "### user\n\n" + long_user + "\n\n### agent\n\n### assistant\n\n" + long_answer
        split = raw_view.project(pair, sides=(1500, 1500))
        user_part, agent_part = split["text"].split("\n\n")
        assert user_part.startswith("[event 1 · user]") and 1200 < len(user_part) <= 1500, len(user_part)
        assert "ASK" in user_part and "END" in user_part, "a clipped side keeps both boundaries"
        assert 1200 < len(agent_part) <= 1500 and "FIN" in agent_part, len(agent_part)
        assert split["budget_sides"] == {"user": 1500, "agent": 1500} and split["budget_chars"] == 3000
        short = raw_view.project("### user\n\nbrief\n\n### agent\n\n### assistant\n\n" + long_answer,
                                 sides=(1500, 1500))
        assert len(short["text"]) <= 1500 + len("[event 1 · user]\nbrief") + 2, "an unused user side lends nothing"
        # A single read shares one budget instead (#442): a short request leaves its half to the
        # answer, so a long answer is shown whole — its middle is where the results are. The cap
        # of 1200 per item used to cut it while four fifths of the budget went unused.
        report = "SAY " + "a" * 1500 + " MIDDLE_RESULT " + "a" * 1500 + " FIN"
        asked = "### user\n\nbrief\n\n### agent\n\n### assistant\n\n" + report
        whole = raw_view.project(asked)
        assert report in whole["text"] and not whole["truncated"], whole["clipped_events"]
        # When both are long, each keeps half and both of its boundaries.
        both = raw_view.project(pair)
        user_part, agent_part = both["text"].split("\n\n")
        assert both["clipped_events"] == 2 and len(both["text"]) <= 6000 and "budget_sides" not in both
        assert 2900 < len(user_part) <= 3000 and "ASK" in user_part and "END" in user_part, len(user_part)
        assert 2900 < len(agent_part) <= 3000 and "SAY" in agent_part and "FIN" in agent_part, len(agent_part)
        # A long request does not push a short answer out: an item that fits is never dropped for room.
        pushed = raw_view.project("### user\n\n" + "q" * 9000 + "\n\n### agent\n\n### assistant\n\nOK")
        assert pushed["text"].endswith("]\nOK") and "budget" not in pushed["omitted_events"], pushed["omitted_events"]
        # A query still shows each hit within its own window.
        hit = raw_view.project(asked, query="MIDDLE_RESULT")
        assert "MIDDLE_RESULT" in hit["text"] and len(hit["text"]) <= 1300, len(hit["text"])
        # A reviewer reads the last message; what the agent said before it is left out, but counted and
        # searchable (#534). A long turn keeps it in the room that is left: its last message drops attempts.
        final = "RESULT first paragraph\n\nRESULT second paragraph"
        turn = lambda *before: "### user\n\nask\n\n### agent\n\n" + "\n\n".join([*before, final])  # noqa: E731
        usual = raw_view.project(turn("Checking.", "TRIED and dropped"), last_reply=final)
        assert final in usual["text"] and "TRIED" not in usual["text"], usual["text"]
        assert usual["omitted_events"] == {"in_between": 2} and "in_between" in usual["reading_note"], usual
        assert not usual["truncated"], "leaving progress reports out is not a cut"
        assert "TRIED" in raw_view.project(turn("TRIED and dropped"), query="TRIED", last_reply=final)["text"]
        working = raw_view.project(turn("s" * raw_view.LONG_BETWEEN, "TRIED and dropped"), last_reply=final)
        assert final in working["text"] and "TRIED" in working["text"] and not working["omitted_events"].get("in_between"), working
        # Messages that are events of their own need no boundary; a labelled final answer wins over later text.
        labelled = "### user\n\nask\n\n### agent\n\n" + "\n\n".join(json.dumps(
            {"type": "message", "role": "assistant", "phase": phase, "content": [{"text": text}]})
            for phase, text in (("commentary", "TRIED"), ("final_answer", "RESULT")))
        for chunk, last in ((labelled, ""), (labelled.replace("final_answer", "commentary"), "")):
            only = raw_view.project(chunk, last_reply=last)
            assert "RESULT" in only["text"] and "TRIED" not in only["text"], only["text"]
        # A one-character answer also occurs inside the evidence reference behind it.
        ref = json.dumps({"type": "tool_evidence_ref", "native_result": "antigravity:s:1", "calls": 1, "results": 1})
        brief = raw_view.project("### user\n\nask\n\n### agent\n\nChecking.\n\n1 \n\n" + ref, last_reply="1")
        assert "]\n1\n" in brief["text"] and ref in brief["text"] and brief["omitted_events"] == {"in_between": 1}, brief
        # A stored record says nothing about where messages end: nothing is left out.
        assert "TRIED" in raw_view.project(turn("TRIED and dropped"))["text"]
        for bad in ((100, 1500), (1500,), (1500, 7000)):
            try:
                raw_view.project(pair, sides=bad)
            except ValueError:
                continue
            raise AssertionError(f"sides {bad} accepted")
        print("raw reading checks passed: bounded view/search, correction, opaque omission, unchanged provenance")


if __name__ == "__main__":
    main()
