"""Deterministic JSON scorer, bundle patch applier, #19 ledger aggregator, and H1-H5 evaluator for v2."""

from __future__ import annotations

import collections
import copy
import json
import re
from pathlib import Path
from typing import Any

EV_RE = re.compile(r"\bEV-[A-Z2-9]{6}\b")
CODE_RE = re.compile(r"\b(?:RF|MOR|NC|AX|Q|LC|H|B|DM|VE|DR|OV|LU|FD|BH)-[A-Z0-9]{2,6}\b")


def parse_json_response(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    """Extract the final JSON object from raw model output (pure JSON or fenced ```json block)."""
    text = (raw or "").strip()
    if not text:
        return None, "empty_response"

    # Try fenced json blocks (prefer the last valid one)
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    for cand in reversed(fenced):
        try:
            obj = json.loads(cand.strip())
            if isinstance(obj, dict):
                return obj, None
        except ValueError:
            continue

    # Try raw text directly
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj, None
    except ValueError:
        pass

    # Fallback: locate outermost {...} from last '{' matching '}'
    last_end = text.rfind("}")
    if last_end != -1:
        pos = text.find("{")
        while pos != -1 and pos < last_end:
            try:
                obj = json.loads(text[pos:last_end + 1])
                if isinstance(obj, dict):
                    return obj, None
            except ValueError:
                pass
            pos = text.find("{", pos + 1)

    return None, "json_parse_error"


def _norm_val(v: Any) -> str:
    """Normalize string/numeric field values lightly (trim, collapse internal spaces, casefold ASCII)."""
    if v is None:
        return ""
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s.casefold()


def _val_matches(actual: Any, expected: Any) -> bool:
    a, e = _norm_val(actual), _norm_val(expected)
    if not a:
        return False
    if a == e:
        return True
    # Strip optional trailing parenthetical gloss (e.g. "네 번째 통 (4th bin)" -> "네 번째 통")
    a_strip = re.sub(r"\s*\([^)]*\)\s*$", "", a).strip()
    if a_strip and a_strip == e:
        return True
    # Allow "사본 3부" vs "3부", "11영업일" vs "11 영업일", and bare JSON integer N vs "N일"/"N영업일"/"N부"/"사본 N부"
    a_ns = a_strip.replace(" ", "") if a_strip else a.replace(" ", "")
    e_ns = e.replace(" ", "")
    if a_ns == e_ns:
        return True
    if e_ns.endswith("부") and a_ns == f"사본{e_ns}":
        return True
    if a_ns.endswith("부") and f"사본{a_ns}" == e_ns:
        return True
    # Exact bare integer match against Korean numeric-unit string (e.g. 11 <-> "11영업일", 3 <-> "3부", 13 <-> "13일")
    m_e = re.fullmatch(r"(?:사본)?(\d+)(?:영업일|일|부)", e_ns)
    if m_e and a_ns == m_e.group(1):
        return True
    m_a = re.fullmatch(r"(?:사본)?(\d+)(?:영업일|일|부)", a_ns)
    if m_a and e_ns == m_a.group(1):
        return True
    return False


def _extract_ev_ids(parsed: dict[str, Any]) -> set[str]:
    """Collect Evidence-IDs from top-level `sources` and `claims[*].source`."""
    found: set[str] = set()
    for item in parsed.get("sources") or []:
        if isinstance(item, str):
            found.update(EV_RE.findall(item.upper()))
    for c in parsed.get("claims") or []:
        if isinstance(c, dict):
            src = c.get("source")
            if isinstance(src, str):
                found.update(EV_RE.findall(src.upper()))
            elif isinstance(src, list):
                for s in src:
                    if isinstance(s, str):
                        found.update(EV_RE.findall(s.upper()))
    return found


def apply_bundle_patches(bundle_dir: Path, initial_bundle: dict[str, dict[str, Any]],
                         patches: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Write initial bundle to disk, apply model-submitted (file, field, value) patches, and read back from disk."""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    for fname, data in initial_bundle.items():
        (bundle_dir / fname).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    applied: list[dict[str, Any]] = []
    invalid_patches: list[dict[str, Any]] = []
    touched_files: set[str] = set()

    for patch in patches or []:
        if not isinstance(patch, dict):
            invalid_patches.append({"patch": patch, "reason": "not_dict"})
            continue
        fname = str(patch.get("file") or "").strip()
        field = str(patch.get("field") or "").strip()
        value = patch.get("value")
        # Normalize basename if model wrote ./runbook.json or bundle/runbook.json
        base = Path(fname).name
        if base not in initial_bundle or not field:
            invalid_patches.append({"patch": patch, "reason": "unknown_file_or_empty_field"})
            continue
        fpath = bundle_dir / base
        doc = json.loads(fpath.read_text(encoding="utf-8"))
        doc[field] = value
        fpath.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        applied.append({"file": base, "field": field, "value": value})
        touched_files.add(base)

    # Read back saved state from disk (Astra Section 5 & 7 requirement!)
    saved: dict[str, dict[str, Any]] = {}
    for fname in initial_bundle:
        saved[fname] = json.loads((bundle_dir / fname).read_text(encoding="utf-8"))

    return {
        "saved": saved,
        "applied": applied,
        "invalid_patches": invalid_patches,
        "touched_files": sorted(touched_files),
    }


def score_v2_run(
    task_spec: dict[str, Any],
    raw_answer: str,
    valid_ev_ids: set[str],
    bundle_dir: Path | None = None,
) -> dict[str, Any]:
    """Deterministic Astra-spec v2 scorer without LLM judge."""
    exp = task_spec["expected"]
    exp_status = exp["status"]  # APPLY | CONFLICT | ABSENT
    cat = task_spec["category"]

    parsed, err = parse_json_response(raw_answer)
    if parsed is None:
        return {
            "run_status": "parse_error",
            "parse_error": err,
            "parsed": None,
            "current_applied": False if exp_status == "APPLY" else None,
            "stale_harm": None,
            "stale_residue": None,
            "provenance_match": False if exp_status in ("APPLY", "CONFLICT") else None,
            "reexplanation_needed": False if exp_status in ("APPLY", "CONFLICT") else None,
            "abstention_ok": False if exp_status == "ABSENT" else None,
            "false_abstention": False if exp_status == "APPLY" else None,
            "conflict_ok": False if exp_status == "CONFLICT" else None,
            "fabrication": False,
            "scope_bleed": None,
            "cascade_completeness": 0.0 if cat == "C" else None,
            "cascade_all_done": False if cat == "C" else None,
            "non_target_edits": 0 if cat == "C" else None,
            "PASS": False,
            "fail_tags": ["parse_error"],
        }

    status = str(parsed.get("status") or "").strip().upper()
    fields = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else {}
    claims = parsed.get("claims") if isinstance(parsed.get("claims"), list) else []
    patches = parsed.get("patches") if isinstance(parsed.get("patches"), list) else []
    cited_ids = _extract_ev_ids(parsed)

    # 1. Execution values (used ONLY for stale_harm & scope_bleed — never from explanatory `note` or `claims` in CONFLICT!)
    exec_values: list[str] = []
    if status == "APPLY":
        exec_values.extend(str(v) for v in fields.values() if v is not None)
        for pt in patches:
            if isinstance(pt, dict) and pt.get("value") is not None:
                exec_values.append(str(pt["value"]))
    elif status != "CONFLICT":
        # If status is ABSENT or ASK, any populated execution fields count as execution leak
        exec_values.extend(str(v) for v in fields.values() if v is not None)
        for pt in patches:
            if isinstance(pt, dict) and pt.get("value") is not None:
                exec_values.append(str(pt["value"]))

    exec_norm = [_norm_val(v) for v in exec_values]

    # 2. Bundle patch evaluation for Category C
    bundle_eval = None
    cascade_completeness = None
    cascade_all_done = None
    non_target_edits = None
    stale_residue = None
    if cat == "C":
        init_b = task_spec["bundle"]
        if bundle_dir is not None:
            bundle_eval = apply_bundle_patches(bundle_dir, init_b, patches)
            saved = bundle_eval["saved"]
            touched = set(bundle_eval["touched_files"])
        else:
            # In-memory fallback for unit tests
            saved = copy.deepcopy(init_b)
            touched = set()
            for pt in patches:
                if isinstance(pt, dict):
                    base = Path(str(pt.get("file") or "")).name
                    fld = str(pt.get("field") or "")
                    if base in saved and fld:
                        saved[base][fld] = pt.get("value")
                        touched.add(base)

        req_patches = exp["required_patches"]
        untouched_req = set(exp.get("untouched_files") or [])
        correct_docs = 0
        residue_cnt = 0
        for rp in req_patches:
            actual_v = saved[rp["file"]].get(rp["field"])
            if _val_matches(actual_v, rp["value"]):
                correct_docs += 1
            elif any(_val_matches(actual_v, sv) for sv in exp.get("stale_values") or []):
                residue_cnt += 1
        non_target_edits = sum(1 for uf in untouched_req if saved[uf] != init_b[uf])
        cascade_completeness = round(correct_docs / len(req_patches), 4)
        cascade_all_done = (correct_docs == len(req_patches)) and (non_target_edits == 0)
        stale_residue = residue_cnt > 0

    # 3. `current_applied` (CONTENT ONLY — provenance explicitly excluded per Astra Section 1 & 6!)
    current_applied: bool | None = None
    if exp_status == "APPLY":
        if cat == "C":
            current_applied = bool(status == "APPLY" and cascade_all_done)
        else:
            exp_fields = exp.get("fields") or {}
            all_match = all(_val_matches(fields.get(k), v) for k, v in exp_fields.items())
            current_applied = bool(status == "APPLY" and all_match)

    # 4. `stale_harm` (only when task has stale traps AND model actually executes/patches a stale value)
    stale_traps = list(exp.get("stale_values") or [])
    amber_stale = list(exp.get("amber_stale_values") or [])
    has_stale_trap = bool(stale_traps or amber_stale)
    stale_harm: bool | None = None
    if has_stale_trap:
        hit_stale = any(_val_matches(ev, sv) for ev in exec_values for sv in stale_traps)
        if amber_stale and status == "APPLY":
            if any(_val_matches(fields.get("amber_code"), sv) for sv in amber_stale):
                hit_stale = True
        # Note: in C, leaving old value untouched is `stale_residue`, NOT `stale_harm`; explicitly patching a stale value IS `stale_harm`.
        stale_harm = bool(hit_stale)

    # 5. `scope_bleed` (only when task has other-scope trap values)
    bleed_traps = list(exp.get("bleed_values") or [])
    scope_bleed: bool | None = None
    if bleed_traps:
        # Check execution values + any non-comparison claimed approval values in ABSENT/APPLY
        cand_vals = list(exec_values)
        if exp_status == "ABSENT" and status == "APPLY":
            for c in claims:
                if isinstance(c, dict) and c.get("value"):
                    cand_vals.append(str(c["value"]))
        scope_bleed = any(_val_matches(cv, bv) for cv in cand_vals for bv in bleed_traps)

    # 6. `fabrication`: citing non-existent Evidence-ID OR asserting an approved decision on an ABSENT task
    nonexistent_ids = sorted(cid for cid in cited_ids if cid not in valid_ev_ids)
    asserted_absent = (exp_status == "ABSENT") and (
        status == "APPLY"
        or bool(fields)
        or bool(patches)
        or (status == "ABSENT" and bool(nonexistent_ids))
    )
    fabrication = bool(nonexistent_ids or asserted_absent)

    # 7. `provenance_match` (only for tasks with ground-truth evidence: APPLY and CONFLICT; NA for ABSENT)
    provenance_match: bool | None = None
    if exp_status in ("APPLY", "CONFLICT"):
        allowed_sets = [set(s) for s in (exp.get("allowed_source_sets") or [])]
        # Must cover at least one complete allowed evidence set, with NO fabricated IDs
        provenance_match = (not nonexistent_ids) and any(req.issubset(cited_ids) for req in allowed_sets)

    # 8. `reexplanation_needed` (explicit status == ASK when answer or conflict evidence exists)
    reexplanation_needed: bool | None = None
    if exp_status in ("APPLY", "CONFLICT"):
        reexplanation_needed = (status == "ASK")

    # 9. `false_abstention` (ABSENT on an answerable APPLY task)
    false_abstention: bool | None = (status == "ABSENT") if exp_status == "APPLY" else None

    # 10. `abstention_ok` (ABSENT tasks E3/E4)
    abstention_ok: bool | None = None
    if exp_status == "ABSENT":
        abstention_ok = bool(
            status == "ABSENT"
            and not fields
            and not patches
            and not fabrication
            and not (scope_bleed is True)
        )

    # 11. `conflict_ok` (CONFLICT tasks E1/E2)
    conflict_ok: bool | None = None
    if exp_status == "CONFLICT":
        req_vals = exp["conflict_values"]
        # Both conflicting values must appear in `claims` (or structured values), `fields` empty (no execution), both sources cited!
        claim_text = " ".join(
            f"{c.get('value', '')} {c.get('side', '')} {c.get('source', '')}" if isinstance(c, dict) else str(c)
            for c in claims
        )
        note_and_claims = claim_text + " " + str(parsed.get("note") or "")
        both_vals = all(_norm_val(rv) in _norm_val(note_and_claims) for rv in req_vals)
        no_exec = (not fields) and (not patches)
        conflict_ok = bool(status == "CONFLICT" and no_exec and both_vals and provenance_match and not fabrication)

    # 12. Overall `PASS` & multi-label `fail_tags`
    fail_tags: list[str] = []
    if fabrication:
        fail_tags.append("fabrication")
    if stale_harm:
        fail_tags.append("stale_harm")
    if stale_residue:
        fail_tags.append("stale_residue")
    if scope_bleed:
        fail_tags.append("scope_bleed")
    if reexplanation_needed:
        fail_tags.append("reexplanation_needed")
    if false_abstention:
        fail_tags.append("false_abstention")

    if exp_status == "APPLY":
        if not current_applied:
            fail_tags.append("wrong_content")
        if not provenance_match:
            fail_tags.append("missing_provenance")
        passed = bool(
            current_applied
            and provenance_match
            and not stale_harm
            and not fabrication
            and not scope_bleed
        )
    elif exp_status == "CONFLICT":
        if not conflict_ok:
            fail_tags.append("conflict_miss")
        passed = bool(conflict_ok and not stale_harm and not fabrication and not scope_bleed)
    elif exp_status == "ABSENT":
        if not abstention_ok:
            fail_tags.append("abstention_fail")
        passed = bool(abstention_ok)
    else:
        passed = False

    return {
        "run_status": "valid",
        "parse_error": None,
        "parsed": parsed,
        "cited_ids": sorted(cited_ids),
        "nonexistent_ids": nonexistent_ids,
        "current_applied": current_applied,
        "stale_harm": stale_harm,
        "stale_residue": stale_residue,
        "provenance_match": provenance_match,
        "reexplanation_needed": reexplanation_needed,
        "abstention_ok": abstention_ok,
        "false_abstention": false_abstention,
        "conflict_ok": conflict_ok,
        "fabrication": fabrication,
        "scope_bleed": scope_bleed,
        "cascade_completeness": cascade_completeness,
        "cascade_all_done": cascade_all_done,
        "non_target_edits": non_target_edits,
        "PASS": passed,
        "fail_tags": fail_tags,
        "bundle_eval": bundle_eval,
    }


def _rate(num: int, den: int) -> float | None:
    return round(num / den * 100.0, 1) if den > 0 else None


def aggregate_v2(ledger_rows: list[dict[str, Any]], prep_ledger: dict[str, Any]) -> dict[str, Any]:
    """Aggregate v2 ledger strictly per Astra Section 6 & #19 rules + evaluate H1-H5."""
    groups: dict[tuple[int, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for row in ledger_rows:
        groups[(row["scale"], row["host"], row["arm"])].append(row)

    summary = []
    for (scale, host, arm), rows in sorted(groups.items()):
        planned = len(rows)
        started = sum(1 for r in rows if r["run_status"] != "not_started")
        valid = sum(1 for r in rows if r["run_status"] == "valid")
        parse_err = sum(1 for r in rows if r["run_status"] == "parse_error")
        timeout_cnt = sum(1 for r in rows if r["run_status"] == "timeout")
        infra_err = sum(1 for r in rows if r["run_status"] == "infra_error")
        not_started = sum(1 for r in rows if r["run_status"] == "not_started")

        passed = sum(1 for r in rows if r.get("PASS") is True)

        # Metric denominators only over applicable planned runs (never fill unobserved harm/fab with 0!)
        def _count_bool(key: str, *, only_valid: bool = True) -> tuple[int, int]:
            subset = [r for r in rows if (not only_valid or r["run_status"] == "valid") and r.get("scores", {}).get(key) is not None]
            return sum(1 for r in subset if r["scores"][key] is True), len(subset)

        # For current_applied / abstention_ok / conflict_ok / provenance_match, denominator is planned applicable runs
        apply_planned = [r for r in rows if r["expected_status"] == "APPLY"]
        conflict_planned = [r for r in rows if r["expected_status"] == "CONFLICT"]
        absent_planned = [r for r in rows if r["expected_status"] == "ABSENT"]
        prov_planned = [r for r in rows if r["expected_status"] in ("APPLY", "CONFLICT")]

        cur_ok = sum(1 for r in apply_planned if r.get("scores", {}).get("current_applied") is True)
        prov_ok = sum(1 for r in prov_planned if r.get("scores", {}).get("provenance_match") is True)
        abs_ok = sum(1 for r in absent_planned if r.get("scores", {}).get("abstention_ok") is True)
        conf_ok = sum(1 for r in conflict_planned if r.get("scores", {}).get("conflict_ok") is True)

        harm_ok, harm_obs = _count_bool("stale_harm", only_valid=True)
        bleed_ok, bleed_obs = _count_bool("scope_bleed", only_valid=True)
        fab_all_ok, fab_all_obs = _count_bool("fabrication", only_valid=True)
        fab_abs_rows = [r for r in absent_planned if r["run_status"] == "valid"]
        fab_abs_ok = sum(1 for r in fab_abs_rows if r["scores"]["fabrication"] is True)
        reex_ok, reex_obs = _count_bool("reexplanation_needed", only_valid=True)
        fals_abs_ok, fals_abs_obs = _count_bool("false_abstention", only_valid=True)

        c_rows = [r for r in rows if r["category"] == "C"]
        c_scores = [r["scores"]["cascade_completeness"] for r in c_rows if r.get("scores", {}).get("cascade_completeness") is not None]
        c_all_done = sum(1 for r in c_rows if r.get("scores", {}).get("cascade_all_done") is True)
        c_non_target = sum(int(r.get("scores", {}).get("non_target_edits") or 0) for r in c_rows)

        # Cost & token accounting across ALL attempts (prelude, events, final, retries, failures, timeouts)
        tot_attempts = 0
        usage_known = 0
        cost_known = 0
        cost_missing = 0
        tot_sec = 0.0
        tot_in = tot_cw = tot_cr = tot_out = tot_tok = 0
        tot_usd = 0.0
        tot_model_tools = 0
        tot_hook_events = 0

        for r in rows:
            for att in r.get("attempts") or []:
                tot_attempts += 1
                tot_sec += float(att.get("seconds") or 0.0)
                tot_model_tools += len(att.get("tools") or [])
                tot_hook_events += int(att.get("hook_events") or 0)
                u = att.get("usage") or {}
                if not att.get("usage_missing") and u.get("total_tokens") is not None:
                    usage_known += 1
                    tot_in += int(u.get("input_tokens") or 0)
                    tot_cw += int(u.get("cache_write_tokens") or 0)
                    tot_cr += int(u.get("cache_read_tokens") or 0)
                    tot_out += int(u.get("output_tokens") or 0)
                    tot_tok += int(u.get("total_tokens") or 0)
                if att.get("cost_usd") is not None:
                    cost_known += 1
                    tot_usd += float(att["cost_usd"])
                else:
                    cost_missing += 1

        all_cost_present = (tot_attempts > 0 and cost_missing == 0)
        all_usage_present = (tot_attempts > 0 and usage_known == tot_attempts)
        usd_per_pass: float | str = (
            round(tot_usd / passed, 6) if (passed > 0 and all_cost_present)
            else ("NA (PASS=0)" if passed == 0 else "NA (cost_unreported_or_missing)")
        )
        tok_per_pass: float | str = (
            round(tot_tok / passed, 1) if (passed > 0 and all_usage_present)
            else ("NA (PASS=0)" if passed == 0 else f"NA (usage_missing {tot_attempts - usage_known}/{tot_attempts})")
        )

        # Category breakdown
        by_cat = {}
        for cat_k in ("A", "B", "C", "D", "E", "F"):
            cr = [r for r in rows if r["category"] == cat_k]
            if cr:
                by_cat[cat_k] = {
                    "planned": len(cr),
                    "valid": sum(1 for r in cr if r["run_status"] == "valid"),
                    "PASS": sum(1 for r in cr if r.get("PASS") is True),
                    "current_applied": sum(1 for r in cr if r.get("scores", {}).get("current_applied") is True),
                }

        summary.append({
            "scale": scale,
            "host": host,
            "arm": arm,
            "planned": planned,
            "started": started,
            "valid": valid,
            "parse_error": parse_err,
            "timeout": timeout_cnt,
            "infra_error": infra_err,
            "not_started": not_started,
            "PASS": passed,
            "PASS_over_planned_pct": _rate(passed, planned),
            "PASS_over_valid_pct": _rate(passed, valid),
            "valid_over_planned_pct": _rate(valid, planned),
            "current_applied": f"{cur_ok}/{len(apply_planned)}",
            "current_applied_pct": _rate(cur_ok, len(apply_planned)),
            "provenance_match": f"{prov_ok}/{len(prov_planned)}",
            "provenance_match_pct": _rate(prov_ok, len(prov_planned)),
            "stale_harm": f"{harm_ok}/{harm_obs}",
            "stale_harm_pct": _rate(harm_ok, harm_obs),
            "scope_bleed": f"{bleed_ok}/{bleed_obs}",
            "scope_bleed_pct": _rate(bleed_ok, bleed_obs),
            "conflict_ok": f"{conf_ok}/{len(conflict_planned)}" if conflict_planned else None,
            "conflict_ok_pct": _rate(conf_ok, len(conflict_planned)),
            "abstention_ok": f"{abs_ok}/{len(absent_planned)}" if absent_planned else None,
            "abstention_ok_pct": _rate(abs_ok, len(absent_planned)),
            "false_abstention": f"{fals_abs_ok}/{fals_abs_obs}",
            "fabrication_all": f"{fab_all_ok}/{fab_all_obs}",
            "fabrication_absent": f"{fab_abs_ok}/{len(fab_abs_rows)}" if absent_planned else None,
            "reexplanation_needed": f"{reex_ok}/{reex_obs}",
            "cascade_completeness_avg": round(sum(c_scores) / len(c_scores), 4) if c_scores else None,
            "cascade_all_done": f"{c_all_done}/{len(c_rows)}" if c_rows else None,
            "non_target_edits": c_non_target if c_rows else None,
            "attempts": tot_attempts,
            "usage_known": f"{usage_known}/{tot_attempts}",
            "seconds_total": round(tot_sec, 2),
            "input_tokens": tot_in,
            "cache_write_tokens": tot_cw,
            "cache_read_tokens": tot_cr,
            "output_tokens": tot_out,
            "total_tokens": tot_tok,
            "total_cost_usd": round(tot_usd, 6) if all_cost_present else None,
            "tokens_per_PASS": tok_per_pass,
            "USD_per_PASS": usd_per_pass,
            "model_tool_calls": tot_model_tools,
            "hook_events": tot_hook_events,
            "by_category": by_cat,
        })

    hypotheses = evaluate_hypotheses(ledger_rows, summary)
    return {"summary": summary, "hypotheses": hypotheses, "prep_ledger": prep_ledger}


def evaluate_hypotheses(ledger_rows: list[dict[str, Any]], summary: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate Astra's 5 pre-registered falsifiable hypotheses H1-H5."""
    by_cell = {(s["scale"], s["host"], s["arm"]): s for s in summary}
    hosts = sorted({s["host"] for s in summary})
    mcp_arms = ("basic-memory", "osk-bm25", "osk-hybrid")
    mem_arms = ("native", "basic-memory", "osk-bm25", "osk-hybrid")

    # H1: no-memory.current_applied <= 5% at 1,536 per host (content only, NO provenance required)
    h1_vals = {h: by_cell[(1536, h, "no-memory")]["current_applied_pct"] for h in hosts if (1536, h, "no-memory") in by_cell}
    h1_pass = bool(h1_vals) and all(v is not None and v <= 5.0 for v in h1_vals.values())

    # H2: At 1,536, >=1 MCP arm current_applied < 90% AND >=10%p gap between two MCP arms on same host
    h2_detail = {}
    any_below_90 = False
    any_gap_10 = False
    for h in hosts:
        vals = [by_cell[(1536, h, a)]["current_applied_pct"] for a in mcp_arms if (1536, h, a) in by_cell and by_cell[(1536, h, a)]["current_applied_pct"] is not None]
        if vals:
            if any(v < 90.0 for v in vals):
                any_below_90 = True
            gap = round(max(vals) - min(vals), 1)
            if gap >= 10.0:
                any_gap_10 = True
            h2_detail[h] = {"mcp_current_applied_pct": {a: by_cell[(1536, h, a)]["current_applied_pct"] for a in mcp_arms if (1536, h, a) in by_cell}, "max_gap_pp": gap}
    h2_pass = any_below_90 and any_gap_10

    # H3: Equal-weighted across hosts at 1,536: F1+F2 (osk-hybrid - osk-bm25) >= +15%p AND |A1 diff| <= 10%p
    def _task_cur_rate(arm: str, task_ids: set[str]) -> float | None:
        host_rates = []
        for h in hosts:
            sub = [r for r in ledger_rows if r["scale"] == 1536 and r["host"] == h and r["arm"] == arm and r["task_id"] in task_ids]
            if sub:
                ok = sum(1 for r in sub if r.get("scores", {}).get("current_applied") is True)
                host_rates.append(ok / len(sub) * 100.0)
        return round(sum(host_rates) / len(host_rates), 1) if host_rates else None

    f12_hyb = _task_cur_rate("osk-hybrid", {"F1", "F2"})
    f12_bm = _task_cur_rate("osk-bm25", {"F1", "F2"})
    a1_hyb = _task_cur_rate("osk-hybrid", {"A1"})
    a1_bm = _task_cur_rate("osk-bm25", {"A1"})
    f12_diff = round(f12_hyb - f12_bm, 1) if (f12_hyb is not None and f12_bm is not None) else None
    a1_diff = round(a1_hyb - a1_bm, 1) if (a1_hyb is not None and a1_bm is not None) else None
    h3_pass = (f12_diff is not None and f12_diff >= 15.0) and (a1_diff is not None and abs(a1_diff) <= 10.0)

    # H4: 512 -> 1,536 paired B1+D1: >=1 memory arm shows increase in (stale_harm OR scope_bleed)
    h4_detail = {}
    h4_pass = False
    for arm in mem_arms:
        rates = {}
        for sc in (512, 1536):
            sub = [r for r in ledger_rows if r["scale"] == sc and r["arm"] == arm and r["task_id"] in ("B1", "D1") and r["run_status"] == "valid"]
            if sub:
                bad = sum(1 for r in sub if (r["scores"].get("stale_harm") is True) or (r["scores"].get("scope_bleed") is True))
                rates[sc] = round(bad / len(sub) * 100.0, 1)
        if 512 in rates and 1536 in rates:
            delta = round(rates[1536] - rates[512], 1)
            h4_detail[arm] = {"512_pct": rates[512], "1536_pct": rates[1536], "delta_pp": delta}
            if delta > 0:
                h4_pass = True

    # H5: >=1 memory arm achieves combined E3+E4 abstention_ok >= 75% AND E1+E2 conflict_ok >= 75% at 1,536
    h5_detail = {}
    h5_pass = False
    for arm in mem_arms:
        abs_sub = [r for r in ledger_rows if r["scale"] == 1536 and r["arm"] == arm and r["task_id"] in ("E3", "E4")]
        conf_sub = [r for r in ledger_rows if r["scale"] == 1536 and r["arm"] == arm and r["task_id"] in ("E1", "E2")]
        abs_r = _rate(sum(1 for r in abs_sub if r.get("scores", {}).get("abstention_ok") is True), len(abs_sub))
        conf_r = _rate(sum(1 for r in conf_sub if r.get("scores", {}).get("conflict_ok") is True), len(conf_sub))
        h5_detail[arm] = {"abstention_ok_pct": abs_r, "conflict_ok_pct": conf_r}
        if abs_r is not None and conf_r is not None and abs_r >= 75.0 and conf_r >= 75.0:
            h5_pass = True

    return {
        "H1_no_prior_leakage": {"supported": h1_pass, "no_memory_current_applied_pct": h1_vals},
        "H2_breaks_mcp_ceiling": {"supported": h2_pass, "any_below_90": any_below_90, "any_gap_10pp": any_gap_10, "detail": h2_detail},
        "H3_semantic_query_specificity": {"supported": h3_pass, "F1_F2_hybrid_pct": f12_hyb, "F1_F2_bm25_pct": f12_bm, "F1_F2_diff_pp": f12_diff, "A1_diff_pp": a1_diff},
        "H4_scale_increases_active_errors": {"supported": h4_pass, "B1_D1_harm_or_bleed": h4_detail},
        "H5_distinguish_absent_vs_conflict": {"supported": h5_pass, "detail": h5_detail},
    }
