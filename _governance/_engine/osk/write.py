"""osk.write — 노드 쓰기의 **단일 통로**.

구현 근거: Mechanism §6-2 3항(표면은 계약 검증의 강제 지점), 시행령 §1(노드
계약)·§11(실패는 보류·보고), 헌법 8조(참조 위상)·12조 2항(충돌 후보 기록).

MCP 도구와 CLI가 **같은 이 통로**를 쓴다 — 쓰기 경로가 둘로 갈라지면 한쪽만
계약을 지키게 된다.

통로의 부분은 제 모듈에 산다: 파일 해석과 직렬화는 `nodefile`, 군집의 자리 규칙과
신설 관문은 `cluster_gate`, 쓰기 전 검사는 `node_checks`, 이동은 `node_moves`다. 여기에는
생성·갱신·충돌 후보 기록이 남는다. 표면 검사(`validate.SURFACE_MODULES`)는 이 모두를 본다.

이 모듈은 승인 기록부와 보존 기록(서명·pin)에 **결코 쓰지 않는다**(Mechanism §6-2 2항·§3 9항·§6).
보호영역의 승인·반려는 사용자 전속(대화형 단말)이며, 표면 쓰기는 언제나
작업본에 반영될 뿐이다(§6-2 8항) — 검증기의 표면 세그먼트가 이를 AST로
강제한다.

동시성 (설계 rev.3 §4):
- v1은 **전역 단일 쓰기 잠금**이다. 노드 단위 잠금을 경로로 키잡으면 move와
  update가 같은 노드에 다른 잠금을 잡아 상호 배제가 깨지고, 이동 뒤 구 경로에
  파일이 부활해 쓰기 통로가 스스로 id 중복을 만든다. 쓰기 1회의 비-토큰 비용이
  40ms 미만이라 경합은 무시 가능하다 — 세분화는 경합이 실측될 때의 최적화다.
- **이름→파일 해석은 잠금 안에서 라이브 파일시스템으로** 한다(캐시 색인으로
  해석하면 낡은 경로에 작용한다).
- 잠금 안 재판독에서 부재·파손이면 거부한다 — 델타가 파손 파일을 "복구"하지
  않는다.

CAS (Mechanism §6-2 4항): `expect_hash`는 **본문 전체 치환**에 결속한다 —
보지 않은 상태를 덮지 않게 한다. 부분 변경(엣지 델타·summary)에는 요구하지
않는다. 거부 응답에 현재 해시를 담지 않는다 — 담으면 관측 증명이 연극이 된다.
"""
from __future__ import annotations
import os, re, unicodedata
from pathlib import Path

from .core import (ID_RE, TargetChangedError, ledger_append, ledger_read, mutation_lock, new_node_id, now_kst,
                   posix_rel, resolve_in_root, sha256_bytes, sha256_file)
from . import (approvals, cluster_gate, contract, evictions, evidence, graph, node_checks, nodefile, prose, raw, rechecks,
               workspaces, placement, provenance)
from .contract import as_list, stored_edges
from .errors import WriteError
from .naming import name_collision, portable_name_key, title_errors
from .prose import norm_body, norm_newlines, space_numeric_tags
# 결속·라우팅은 `routing`에 산다. 위층과 시험이 `write.<이름>`으로 부르는 동안 이 이름들을 남긴다.
from .routing import (ALIAS_DEPTH, EPHEMERAL_SESSION_RE, alias_session, bind_after_write, bind_session,
                      bindings, bound_scopes, canonical_session, ephemeral_session_errors, repo_session,
                      resolve_landing, resolve_session, routing_errors, set_primary, unbind_session)
from .vault import Vault

CANDIDATE_TYPES = ("contradiction", "duplication", "competition",
                   "delegation-overlap")   # Mechanism §4 3항 (lineage-fork 폐지)


# ── 도구 ─────────────────────────────────────────────────────────────────

def create_node(vault: Vault, title: str, summary: str, body: str, drafter: str,
                session: str | None = None, space: str | None = None,
                edges: dict | None = None, settle: str | None = None) -> dict:
    """Create an ordinary node under the shared mutation lock, then hang it in its place."""
    with mutation_lock(vault):
        idx = graph.Index(vault)             # 생성과 자리 걸기가 이 한 벌을 쓴다
        return _place(vault, create_node_locked(vault, title, summary, body, drafter, session,
                                          space, edges, settle, _idx=idx), idx)


def _append_hub_link(body: str, title: str) -> str:
    """허브 본문에 하위 링크를 더한다. 끝부분에 `# 관측` 절이 있으면 그 앞에
    넣어 관측 줄 형식 검사에 걸리지 않게 한다(#424). 이행 전의 옛 제목 `## 근거`로 열린 절도 같은
    자리로 본다 — 그 안에 넣은 링크는 제목 이행 뒤 관측 절의 형식 위반이 되고 Link에서도 빠진다."""
    span = rechecks.evidence_span(body, rechecks.MIGRATION_HEADS)
    link = f"- [[{title}]]"
    if span is None:
        head = body.rstrip()
        return f"{head}\n\n{link}\n" if head else f"{link}\n"
    head, tail = body[:span[0]].rstrip(), body[span[0]:].rstrip()
    return f"{head}\n\n{link}\n\n{tail}\n" if head else f"{link}\n\n{tail}\n"


def node_placement(vault: Vault, p: Path, idx, *, repair: bool = False, selected: dict | None = None) -> dict:
    """Current navigation is separate from the immutable selected source/target."""
    top = vault.root.joinpath(*p.relative_to(vault.root).parts[:2])
    child = p
    directory = p.parent.parent if placement.is_hub(p) else p.parent
    current_hubs = []
    while len(directory.relative_to(vault.root).parts) >= 2:
        hp = placement.hub_file(directory)
        if hp is None:
            raise WriteError("current placement hub missing; pending")
        hn = contract.parse(hp)
        # 선택한 허브는 그 군집(폴더)으로 가린다 — 확장자 표기가 바뀐 허브도 저장한 id와 대조한다.
        if (selected and posix_rel(p, vault.root) == selected["target"]["path"]
                and directory == vault.root / Path(selected["hub"]["path"]).parent
                and hn.id != selected["hub"]["id"]):
            raise WriteError("hub identity changed; pending")
        if child not in {nodefile.live_locate(vault, ref, idx) for ref in hn.wikilinks()}:
            if not repair:
                raise WriteError("selected hub does not link to target; pending")
            # 이름으로 부른다 — id 핸들은 색인 전수 판독을 부른다(`live_locate`). 같은 잠금 안의 색인을 잇는다.
            update_node_locked(vault, hp.stem,
                body=_append_hub_link(hn.body, child.stem),
                expect_hash=sha256_file(hp), _idx=idx)
        current_hubs.append({"id": hn.id, "path": posix_rel(hp, vault.root), "hash": sha256_file(hp)})
        if directory == top:
            break
        child, directory = hp, directory.parent
    if not current_hubs:
        raise WriteError("current placement has no parent hub; pending")
    return {"status": "complete", "target_path": posix_rel(p, vault.root), "hubs": current_hubs}


def _place(vault: Vault, out: dict, idx) -> dict:
    """새 노드를 같은 작업 안에서 자리에 건다(시행령 §3 8항) — 착지 군집의 허브부터 최상위
    허브까지 각 층이 아래 고리를 Link로 가리키게 한다. 증류와 같은 배선이며, 허브 본문 끝에
    `- [[제목]]` 줄을 더한다. 갈래 안의 정리는 조직 검토가 맡는다. 노드를 먼저 세웠으므로 허브
    쓰기가 실패하면 노드는 그대로 두고, 아직 아래 고리를 가리키지 않는 허브를 `hub_links`로
    알린다. 최상위 허브는 이을 위가 없고, Workbench는 자체 계약이라 걸지 않는다. 증류 쓰기는
    `create_node_locked`를 직접 부르고 자기 배선을 한다."""
    if not out.get("ok"):
        return out
    path = vault.root / out["path"]
    if (placement.space_of(vault, path)[0] not in ("scope", "domain", "person")
            or placement.is_hub(path) and len(path.parent.relative_to(vault.root).parts) <= 2):
        return out
    try:
        placed = node_placement(vault, path, idx, repair=True)
        out["placed"] = [Path(h["path"]).stem for h in placed["hubs"]]
    except (WriteError, OSError, ValueError) as e:
        out["hub_links"] = _unwired(vault, path, idx)
        out["placement_error"] = list(dict.fromkeys([str(e), *getattr(e, "violations", [])]))
    return out


def _unwired(vault: Vault, path: Path, idx) -> list[dict]:
    """아래 고리를 Link로 가리키지 않는 허브 — `move_nodes`의 `hub_links`와 같은 꼴이다. 허브
    없는 층에서 멈춘다. 그 자리는 검증기가 hubless로 알린다."""
    out, child = [], path
    d = path.parent.parent if placement.is_hub(path) else path.parent
    while len(d.relative_to(vault.root).parts) >= 2 and (hub := placement.hub_file(d)) is not None:
        try:
            linked = child in {nodefile.live_locate(vault, r, idx) for r in contract.parse(hub).wikilinks()}
        except (WriteError, OSError, ValueError):
            linked = False
        if not linked:
            out.append({"hub": hub.stem, "add": [child.stem]})
        child, d = hub, d.parent
    return out


def _title_unique_errors(dest_dir: Path | None, title: str, idx) -> list[str]:
    """전역 유일성과 이식성 키 충돌 검사 — 위반 문구 목록을 돌려준다."""
    if title in idx.names:
        return [f"같은 이름의 노드가 이미 있다: {title} — 생성하면 중복 후보가 된다"]
    pkey = portable_name_key(title)
    gclash = next((s for s in idx.names if portable_name_key(s) == pkey), None)
    if gclash is not None:
        return [f"이식성 기준으로 같은 이름의 노드가 이미 있다: {gclash} — "
                f"대소문자나 유니코드 정규화만 다른 이름은 NTFS·APFS에서 같은 "
                f"경로가 된다. 한 군집으로 모이면 한쪽이 덮인다"]
    if dest_dir is not None and dest_dir.is_dir():
        clash = name_collision(dest_dir, title)
        if clash is not None:
            return [f"같은 군집에 이미 있는 이름이다: {clash} — 대소문자나 유니코드 "
                    f"정규화만 다른 이름은 NTFS·APFS에서 **같은 경로**가 되어 그 기기의 "
                    f"체크아웃에서 충돌한다(한쪽만 남는다)"]
    return []


def _check_title_unique(dest_dir: Path, title: str, idx) -> None:
    errs = _title_unique_errors(dest_dir, title, idx)
    if errs:
        raise WriteError(errs[0])


def _obs_notes(date_adjusted: list[dict], obs_norm: list[dict]) -> dict:
    out: dict = {}
    if date_adjusted:
        out["observation_dates_adjusted"] = date_adjusted
    if obs_norm:
        out["observation_normalized"] = obs_norm
    return out


def _sync_update_body(vault: Vault, n, name: str, body: str | None, old_text: str | None,
                      new_text: str | None, *, allow_legacy_3col: bool = False,
                      idx=None) -> tuple[str | None, list[dict], list[dict]]:
    if old_text is not None:
        body = _anchored_body(n, name, old_text, new_text)
    if body is None:
        return None, [], []
    synced, adjusted = evidence.sync_round_dates(vault, norm_newlines(body), previous_body=n.body)
    obs_norm: list[dict] = []
    if not allow_legacy_3col:
        synced, obs_norm = evidence.normalize_observations(vault, synced, previous_body=n.body, idx=idx)
    return synced, adjusted, obs_norm


def _clean_summary(summary, raw_summary: bool = False):
    return summary.strip() if isinstance(summary, str) and not raw_summary else summary


def _clean_drafter(drafter, raw_drafter: bool = False):
    """앞뒤 공백과 대문자를 무손실 정규화한다(#455) — 예: `GPT-5` → `gpt-5`."""
    return drafter.strip().lower() if isinstance(drafter, str) and not raw_drafter else drafter


def _apply_summary(meta: dict, summary, raw_summary: bool = False) -> tuple[bool, str | None]:
    cleaned = _clean_summary(summary, raw_summary)
    if cleaned is not None and str(meta.get("summary")) != cleaned:
        prev = str(meta.get("summary"))
        meta["summary"] = cleaned
        return True, prev
    return False, None


def _missing_dest_msg(vault: Vault, session: str | None) -> str:
    bound_set = bindings(vault, session)["scopes"]
    tail = ("이 세션은 일회성 작업 폴더라 결속하지 않는다 — 쓸 때마다 space를 준다"
            if workspaces.is_one_off(vault, session) else
            (f"이 프로젝트의 결속은 {', '.join(bound_set)}이지만 주된 scope가 없다 — "
             f"쓸 때마다 space를 준다. 주된 scope의 지정은 대화 검토나 사용자가 한다"
             if bound_set else
             "session(훅이 준 프로젝트 키)도 함께 주면 그 scope가 결속에 더해진다. "
             "주된 scope는 대화 검토의 소속 판정이나 사용자가 지정한다"))
    return (f"착지가 정해지지 않았다 — space를 지정하라. "
            f"지금 쓸 수 있는 군집: {', '.join(cluster_gate.cluster_names(vault)) or '없음'}. {tail}")


def _has_md_file(dest_dir: Path) -> bool:
    """대소문자 구분 파일시스템의 `.MD` 허브·노드도 함께 인식한다(Mechanism §1 4항)."""
    if placement.hub_file(dest_dir) is not None:
        return True
    try:
        with os.scandir(dest_dir) as it:
            return any(placement.is_md(e.name) and e.is_file() for e in it)
    except OSError:
        return False


def _empty_cluster_err(dest_dir: Path) -> str:
    return (f"`{dest_dir.name}` 군집이 비어 있다. 먼저 군집과 동명의 "
            f"허브 노드 `{dest_dir.name}`을(를) 만들어 이 군집이 무엇인지 "
            f"서술하고(summary에는 '하위 군집' 같은 상투어 대신 하위 주제어를 적는다), 그 다음 이 노드를 만들어 허브에서 닿게 하라 "
            f"(헌법 3조 8항 · 시행령 §3 6항)")


def _check_cluster_entry(vault: Vault, dest: str, dest_dir: Path, title: str, idx) -> tuple[Path, tuple, list[str]]:
    path = dest_dir / f"{title}.md"
    kind = placement.space_of(vault, path)
    errs: list[str] = []
    try:
        cluster_gate.require_node_cluster(kind, dest)
    except WriteError as e:
        errs.extend(e.violations)
    if (title != dest_dir.name and "Workbench" not in dest_dir.parts
            and not _has_md_file(dest_dir)):
        errs.append(_empty_cluster_err(dest_dir))
    errs.extend(_title_unique_errors(dest_dir, title, idx))
    return path, kind, errs


def _build_create_meta(vault: Vault, summary: str, drafter: str, edges: dict | None, idx, *,
                       _identity=None, _legacy_raw: bool = False,
                       _raw_summary: bool = False, _raw_drafter: bool = False) -> dict:
    now = _identity["created"] if _identity else now_kst()
    meta = {"id": _identity["id"] if _identity else new_node_id(),
            "created": now, "updated": now, "author": "agent",
            "drafter": _clean_drafter(drafter, _raw_drafter),
            "summary": _clean_summary(summary, _raw_summary)}
    for pred, tg in (edges or {}).items():
        if pred not in contract.PREDICATES:
            continue
        clean = [t for t in as_list(tg) if isinstance(t, str) and t.strip()]
        if clean:
            meta[pred] = _as_links(vault, pred, _merge_edges(vault, [], clean, idx), legacy_raw=_legacy_raw)
    return meta


def _check_create_dest(
    vault: Vault, title: str, title_errs: list[str], session: str | None, space: str | None, idx,
) -> tuple[str | None, Path | None, Path, tuple | None, bool, list[str], str | None]:
    bound = resolve_session(vault, session)
    dest = space or (f"{vault.scope}/{bound}" if bound else None)
    errs: list[str] = []
    dest_dir, path, kind, primary, dir_valid = None, None, None, None, False
    if not dest:
        primary = _missing_dest_msg(vault, session)
        errs.append(primary)
    else:
        dest_dir = resolve_in_root(vault, dest)
        if dest_dir is not None and dest_dir.is_dir():
            dir_valid = True
            path, kind, dest_errs = _check_cluster_entry(vault, dest, dest_dir, title, idx)
            errs.extend(dest_errs)
        else:
            top_level, new_errs, new_primary = cluster_gate.validate_new_cluster(vault, dest, dest_dir)
            dir_valid = dest_dir is not None and not new_errs
            errs.extend(new_errs)
            primary = primary or new_primary
            if not new_errs and not top_level and title != dest_dir.name and "Workbench" not in dest_dir.parts:
                errs.append(_empty_cluster_err(dest_dir))
            errs.extend(_title_unique_errors(None, title, idx))
    safe_stem = title if not title_errs else "placeholder"
    base_dir = dest_dir if dest_dir is not None else vault.root / vault.scope / "_check"
    check_path = path if (path is not None and not title_errs) else base_dir / f"{safe_stem}.md"
    return dest, dest_dir, check_path, kind, dir_valid, errs, primary


def _collect_create_validation(
    vault: Vault, title: str, summary: str, body: str, drafter: str,
    session: str | None, space: str | None, edges: dict | None, settle: str | None, idx, *,
    _identity=None, _legacy_raw=False, _raw_summary=False, _raw_drafter=False,
    _extra_errs: list[str] | None = None, _pre_check=None, _allow_legacy_3col: bool = False,
) -> tuple[str | None, Path | None, Path, tuple | None, dict, str, list[dict], bytes, list[str], str | None]:
    errs: list[str] = list(_extra_errs or ())
    primary: str | None = None
    if settle is not None:
        try:
            evictions.require_evict(vault, settle)
        except WriteError as e:
            primary = str(e)
            errs.extend(e.violations)
    title_errs = title_errors(title)
    errs.extend(node_checks.check_edges(vault, edges, idx) + title_errs
                + ephemeral_session_errors(session) + routing_errors(vault, session))
    dest, dest_dir, check_path, kind, dir_valid, dest_errs, dest_primary = _check_create_dest(
        vault, title, title_errs, session, space, idx)
    errs.extend(dest_errs)
    primary = primary or dest_primary
    synced_body, date_adjusted = evidence.sync_round_dates(vault, norm_newlines(body))
    obs_norm: list[dict] = []
    if not _allow_legacy_3col:
        synced_body, obs_norm = evidence.normalize_observations(vault, synced_body, idx=idx)
    meta = _build_create_meta(vault, summary, drafter, edges, idx, _identity=_identity,
                              _legacy_raw=_legacy_raw, _raw_summary=_raw_summary, _raw_drafter=_raw_drafter)
    data, render_errs = node_checks.validate_render(
        vault, check_path, meta, synced_body, idx, _allow_legacy_3col=_allow_legacy_3col)
    errs.extend(render_errs)
    if _pre_check is not None:
        errs.extend(_pre_check(check_path, data, dir_valid=dir_valid, stem_valid=not title_errs))
    if settle is not None and not norm_body(contract.parse_bytes(check_path, data).body):
        msg = "보존할 본문이 없다 — 쓰지도 처분하지도 않았다"
        primary = primary or msg
        errs.append(msg)
    return dest, dest_dir, check_path, kind, meta, synced_body, date_adjusted, obs_norm, data, list(dict.fromkeys(errs)), primary


def _create_node_bytes(vault: Vault, path: Path, data: bytes) -> None:
    """생성 전용 쓰기 — 기존 파일을 덮지 않고, 사라지거나 빈 디렉터리로 바뀐 군집도 쓰기 직전에 다시 확인한다."""
    provenance.finish_revert(vault)
    if not path.parent.is_dir():
        raise WriteError(f"군집 디렉터리가 사라졌다 — 쓰지 않았다: {posix_rel(path.parent, vault.root)}")
    if path.stem != path.parent.name and "Workbench" not in path.parent.parts and not _has_md_file(path.parent):
        raise WriteError(_empty_cluster_err(path.parent))
    if path.exists():
        raise WriteError(f"같은 경로에 이미 파일이 생겼다 — 쓰지 않았다: {posix_rel(path, vault.root)}")
    if nodefile.write_file is nodefile.atomic_write:
        try:
            nodefile.atomic_create(path, data, create_parents=False)
        except FileExistsError as exc:
            raise WriteError(f"같은 경로에 이미 파일이 생겼다 — 쓰지 않았다: {posix_rel(path, vault.root)}") from exc
        except FileNotFoundError as exc:
            raise WriteError(f"군집 디렉터리가 사라졌다 — 쓰지 않았다: {posix_rel(path.parent, vault.root)}") from exc
    else:
        nodefile.write_file(path, data)


def create_node_locked(vault: Vault, title: str, summary: str, body: str, drafter: str,
                session: str | None = None, space: str | None = None,
                edges: dict | None = None, settle: str | None = None, *, _before_write=None,
                _identity=None, _legacy_raw=False, _raw_summary=False, _raw_drafter=False,
                _idx=None, _extra_errs: list[str] | None = None, _pre_check=None,
                _allow_legacy_3col: bool = False) -> dict:
    """노드 생성. id·시각은 **서버 전속**이고 author는 `agent` 고정이다(D5).
    space가 없으면 세션 라우팅으로 착지를 정하고, 라우팅이 없으면 space를
    요구한 뒤 성공 시 그 scope로 세션을 확정한다. 위반은 첫 오류에서 멈추지 않고 일괄 반환한다(#455)."""
    idx = graph.Index(vault) if _idx is None else _idx
    nodefile.require_complete(idx)
    dest, dest_dir, path, kind, meta, body, date_adjusted, obs_norm, data, errs, primary = _collect_create_validation(
        vault, title, summary, body, drafter, session, space, edges, settle, idx,
        _identity=_identity, _legacy_raw=_legacy_raw, _raw_summary=_raw_summary,
        _raw_drafter=_raw_drafter, _extra_errs=_extra_errs, _pre_check=_pre_check,
        _allow_legacy_3col=_allow_legacy_3col)
    if errs:
        raise WriteError(primary or "계약·위상 위반 — 쓰지 않았다", errs)
    recreated = False
    if dest_dir is None or not dest_dir.is_dir():
        dest_dir = cluster_gate.new_cluster_gate(vault, dest, dest_dir, "이 쓰기가")
        recreated = True
    if kind is None or recreated:
        path, kind, post_errs = _check_cluster_entry(vault, dest, dest_dir, title, idx)
        if post_errs:
            raise WriteError(post_errs[0] if len(post_errs) == 1 else "계약·위상 위반 — 쓰지 않았다", post_errs)
        data, render_errs = node_checks.validate_render(
            vault, path, meta, body, idx, _allow_legacy_3col=_allow_legacy_3col)
        if render_errs:
            raise WriteError("계약·위상 위반 — 쓰지 않았다", render_errs)

    if _before_write is not None:
        _before_write(path, data)
    _baseline(vault, idx)
    _create_node_bytes(vault, path, data)
    idx.register_new(path, kind)
    bound_now, receipt = None, {}
    if session and kind[0] == "scope":
        if bind_after_write(vault, receipt, session, kind[1]):
            bound_now = kind[1]
    result = {"ok": True, "name": title,
            "path": posix_rel(path, vault.root), "id": meta["id"],
            "new_hash": sha256_bytes(data),
            "bound_scope": bound_now, **receipt, **_obs_notes(date_adjusted, obs_norm),
            **node_checks.reference_feedback(vault, path, meta, body, idx)}
    result.update(rechecks.after_write(vault, idx, path, meta))
    return evictions.after_node_write(vault, result, settle, "node", title)


def _baseline(vault: Vault, idx) -> None:
    """재검토 기준선(`rechecks.ensure_baseline`). 적지 못해도 쓰기를 막지 않는다 —
    그 근거들이 후보로 남을 뿐이다."""
    try:
        rechecks.ensure_baseline(vault, idx)
    except Exception:      # 격리: 기준선을 못 적어도 쓰기는 간다 — 그 근거들이 후보로 남을 뿐이다
        pass


# 파손 파일에 대한 생성 관문은 **두지 않는다.**
#
# v3.7.2까지는 `_existing_ids` 안에 그런 관문이 있었고 근거는 id였다 — "그
# 파일의 id를 모르면 새 id가 겹치지 않는다고 증명할 수 없다". 근거는 §4-1이
# 지웠지만 관문 자체는 다른 일을 하고 있었다: 파손 파일이 오래 남지 못하게
# 하는 **강제 함수**. 그것을 제자리에 다시 세우려 했으나 값이 맞지 않는다 —
# "파손이 있는가"를 물으려면 `idx.broken`을 봐야 하고, 그것은 전수 판독을
# 강제한다. §4-1이 없앤 6.4초를 관문 하나에 도로 내는 셈이다.
#
# 대신 알림에 기댄다. `overview`가 이미 `broken`을 싣고, 그 자리에서는 색인이
# 이미 파싱돼 있어 **무료**다. 노드를 쓰기 전에 불리므로 쓰는 세션은 본다. 검색만 하는 세션은 모른다(#200).
#
# 관문을 되살리고 싶어지면 조건은 하나다: **전수 판독이 이미 일어난 자리**에
# 두어야 한다. 쓰기 통로는 그런 자리가 아니다.


def edge_key(vault: Vault, target: str, idx, records: "raw.Records | None" = None) -> tuple[str, str]:
    """노드는 해석된 제목과 절 앵커, 비노드 근거는 전체 경로와 앵커로 구별한다.
    id·제목·경로 어느 표기든 같은 노드의 같은 범위면 같은 키다. 해석되지 않는 이름만 표기
    규칙(`contract.target_stem`)으로 접는다 — 제목에 든 `.md`를 떼지 않기 위해서다.
    키를 여럿 짓는 읽기는 `records`를 건네 기록 좌표를 한 색인 위에서 찾는다."""
    s = raw.canonical_ref(vault, target, records).strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2]
    path, sep, anchor = s.split("|", 1)[0].strip().partition("#")
    path = path.strip().replace("\\", "/")
    if "/" in path or sep:
        kind = idx.resolve(path, records)[0]
        if kind == "external":
            # URL은 확장자까지 주소다 — `…/Makefile`과 `…/Makefile.md`는 다른 근거다.
            # `.md` 생략은 vault 안 경로의 표기 규칙이다(`resolve`가 `p`와 `p.md`를 본다).
            return path, anchor
        if kind != "node":
            return path.removesuffix(".md"), anchor
    hit = idx.locate(path) if path else None
    if hit and placement.is_node_home(hit[1]):
        return hit[0].stem, anchor.strip()
    return contract.target_stem(path), anchor.strip()


def _id_title(s: str, idx) -> str | None:
    """id 맨값이 가리키는 노드의 제목. 해석되지 않거나 모호하면 None."""
    if re.match(ID_RE, s) and s not in idx.dup_ids and s in idx.by_id:
        return idx.by_id[s][0].stem
    return None


def _titled(t, idx):
    """새로 받은 노드 대상의 id 맨값을 제목 위키링크로 적는다(Mechanism §8 2항).
    해석되지 않거나 모호한 id는 받은 그대로 둔다 — dangling·모호로 보고된다."""
    title = _id_title(str(t).strip(), idx)
    return f"[[{title}]]" if title else t


def _merge_edges(vault: Vault, cur: list[str], add, idx) -> list[str]:
    """저장 목록 `cur` 뒤에 `add` 가운데 아직 없는 근거(`edge_key`)만 잇는다.

    엣지를 더하는 자리는 모두 이 한 벌을 지난다 — 생성, 갱신의 추가, 그리고 그 둘을
    부르는 증류. 구판은 갱신의 추가만 새 대상을 걸렀다. 그래서 생성은 받은 만큼
    적었다(distill의 `sources`와 `edges`가 같은 라운드를 줄 때). 같은 기록의
    **다른 라운드**는 앵커가 달라 다른 근거로 남는다.

    `cur`는 키로 줄이지 않는다. 키는 "이미 있는가"를 묻는 데만 쓴다. 저장 목록을
    키로 줄이면 해석 규칙이 달라진 자리마다 저장된 근거를 조용히
    지우게 된다. 저장 목록의 되풀이는 바이트가 같을 때만 접는다(`update_node_locked`)."""
    seen = {edge_key(vault, t, idx) for t in cur}
    out = list(cur)
    for t in as_list(add):
        t = _titled(t, idx)
        k = edge_key(vault, t, idx)
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def _as_links(vault: Vault, pred: str, targets, *, legacy_raw: bool = False) -> str | list:
    """입력 대상을 저장 표기로 접는다 — 맨값은 위키링크로 감싸고, 이미
    위키링크면 그대로 둔다. raw 좌표와 `derived-from`의 id는 감싸지 않는다.

    v3.7.3부터 노드 근거의 정본 표기는 **제목 위키링크**이므로, 제목을 맨값으로
    받으면 여기서 `[[제목]]`이 된다. id 맨값을 그대로 두는 것은 **구형 표기의
    호환**이다(§8 2항 — 계속 해석한다).

    이 함수는 id를 제목으로 바꾸지 않는다. `add_edges`·`remove_edges` 경로에서
    **이미 저장된 간선까지** 다시 접는 자리라, 바꾸면 호출자가 요청하지 않은
    간선이 바뀐다. 새로 받은 id는 `_merge_edges`가 `_titled`로 먼저 제목으로
    적는다."""
    out = []
    for t in as_list(targets):
        s = str(t).strip()
        if (not legacy_raw and pred == "derived-from" and placement.is_record_ref(s)
                and not re.match(r"^(?:\[\[\s*)?https?://", s)):
            out.append(s)       # 이행 전에 남은 비노드 대상 — 고쳐 적지 않는다(`osk doctor --migrate`가 옮긴다)
        elif s.startswith("[[") or (pred == "derived-from" and re.match(ID_RE, s)):
            out.append(s)
        else:
            out.append(f"[[{s}]]")
    return out[0] if len(out) == 1 else out


def _anchor_arg_errors(body: str | None, old_text: str | None, new_text: str | None) -> tuple:
    """앵커 편집의 인자 검사 — `(old_text, new_text, errs, primary_msg)`를 돌려준다."""
    errs: list[str] = []
    primary: str | None = None
    if (old_text is None) != (new_text is None):
        primary = "앵커 편집은 `old_text`와 `new_text`를 함께 받는다 — 쓰지 않았다"
        errs.append("지울 때는 `new_text`에 빈 문자열을 준다. 한쪽만으로는 무엇을 무엇으로 바꾸는지 정해지지 않는다.")
        return None, None, errs, primary
    if old_text is not None:
        if body is not None:
            primary = primary or "`body`와 앵커 편집은 함께 쓸 수 없다 — 쓰지 않았다"
            errs.append("`body`는 전문 치환이고 앵커는 부분 편집이다. 둘을 함께 주면 어느 쪽이 이겼는지 응답으로 구분되지 않는다. 하나만 보내라.")
        old_text = norm_newlines(old_text)
        new_text = norm_newlines(new_text or "")
        if not old_text:
            primary = primary or "`old_text`가 비어 있다 — 쓰지 않았다"
            errs.append("빈 앵커는 본문의 모든 자리에 맞으므로 고칠 자리를 가리키지 못한다. 바꿀 대목을 그대로 넣어라.")
        elif old_text == new_text:
            primary = primary or "`old_text`와 `new_text`가 같다 — 쓰지 않았다"
            errs.append("바뀌는 것이 없다. 고칠 내용을 `new_text`에 담아라.")
    return old_text, new_text, errs, primary


def _anchor_args(body: str | None, old_text: str | None, new_text: str | None) -> tuple:
    old_text, new_text, errs, primary = _anchor_arg_errors(body, old_text, new_text)
    if errs:
        raise WriteError(primary or errs[0], errs)
    return old_text, new_text


def _clean_edge_map(edges: dict | None) -> dict | None:
    if not edges:
        return None
    out = {}
    for pred, tg in edges.items():
        if pred not in contract.PREDICATES:
            continue
        clean = [t for t in as_list(tg) if isinstance(t, str) and t.strip()]
        if clean:
            out[pred] = clean
    return out or None


def _locate_update_node(
    vault: Vault, name: str, idx, errs: list[str], primary: str | None,
) -> tuple[Path, contract.Node, bytes, str]:
    try:
        path = nodefile.live_locate(vault, name, idx)
    except WriteError as e:
        raise WriteError(primary or str(e), list(dict.fromkeys(errs + e.violations)), **e.extra) from e
    if path is None or not path.is_file():
        msg = f"노드 없음: {name}"
        raise WriteError(primary or msg, list(dict.fromkeys(errs + [msg])))
    try:
        cluster_gate.reject_governance(placement.space_of(vault, path))
    except WriteError as e:
        raise WriteError(primary or str(e), list(dict.fromkeys(errs + e.violations)), **e.extra) from e
    try:
        orig_bytes = path.read_bytes()
        n = contract.parse_bytes(path, orig_bytes)
    except (OSError, ValueError) as e:
        msg = f"파손된 노드다 — 수동 확인이 먼저다: {name} ({e})"
        raise WriteError(primary or msg, list(dict.fromkeys(errs + [msg]))) from e
    return path, n, orig_bytes, sha256_bytes(orig_bytes)


def _prepare_update_checks(
    vault: Vault, name: str, body: str | None, expect_hash: str | None,
    add_edges: dict | None, remove_edges: dict | None,
    old_text: str | None, new_text: str | None, settle: str | None, _idx,
    _extra_errs: list[str] | None = None,
) -> tuple:
    old_text, new_text, arg_errs, primary = _anchor_arg_errors(body, old_text, new_text)
    errs: list[str] = list(_extra_errs or ()) + arg_errs
    extra: dict = {}
    idx = graph.Index(vault) if _idx is None else _idx
    nodefile.require_complete(idx)
    if settle is not None:
        try:
            evictions.require_evict(vault, settle)
        except WriteError as e:
            primary = primary or str(e)
            errs.extend(e.violations)
    errs.extend(node_checks.check_edges(vault, add_edges, idx))
    errs.extend(node_checks.check_edges(vault, remove_edges, idx, adding=False))
    path, n, orig_bytes, orig_hash = _locate_update_node(vault, name, idx, errs, primary)
    if settle is not None:
        try:
            evictions.require_target(path.stem, idx)
        except WriteError as e:
            primary = primary or str(e)
            errs.extend(e.violations)
    try:
        node_checks.cas(path, expect_hash, body is not None, current_hash=orig_hash)
    except WriteError as e:
        primary = primary or str(e)
        errs.extend(e.violations)
    return idx, path, n, orig_bytes, orig_hash, old_text, new_text, bool(arg_errs), errs, primary, extra


def _sync_update_candidate(
    vault: Vault, n: contract.Node, name: str, body: str | None,
    old_text: str | None, new_text: str | None, has_arg_errs: bool,
    errs: list[str], primary: str | None, extra: dict,
    *, allow_legacy_3col: bool = False, idx=None,
) -> tuple[str | None, list[dict], list[dict], str | None, bool]:
    if has_arg_errs:
        cand = body if body is not None else None
        return cand, [], [], primary, False
    try:
        synced, adjusted, obs_norm = _sync_update_body(
            vault, n, name, body, old_text, new_text, allow_legacy_3col=allow_legacy_3col, idx=idx)
        return synced, adjusted, obs_norm, primary, True
    except WriteError as e:
        errs.extend(e.violations)
        extra.update(e.extra)
        return None, [], [], primary or str(e), False


def _recheck_claims(vault: Vault, idx, path: Path, n, rechecked, *, pre_bytes: bytes | None = None) -> tuple:
    """근거 재검토(Mechanism §4-1)의 쓰기 전 상태 — `(쌍, 읽었어야 할 본문의 상태, 이미 끝난 쌍, 이 호출이
    닫는 쌍, 닫을 쌍이 없는 항목의 알림)`."""
    # 근거 재검토(Mechanism §4-1) — 쓰기 전의 쌍과 완료 상태, 이 호출이 `rechecked`에 적은 근거.
    # 잴 수 있는 쌍이 아닌 항목은 쓰기를 막지 않고 응답에 비춘다(헌법 1조 3항).
    _baseline(vault, idx)
    rc_before = rechecks.pairs(idx, n.meta)
    rc_pre = rechecks.state(pre_bytes if pre_bytes is not None else path.read_bytes())  # 검토자가 읽었어야 할 노드의 본문
    rc_prior = rechecks.complete_keys(vault, idx, path, n.meta) if rc_before else set()
    rc_again, rc_stray = set(), []
    for ref in as_list(rechecked or []):       # 주지 않은 인자(None)는 적은 것이 없다는 뜻이다
        t = rechecks.target(str(ref), idx)
        if t and t[0] in rc_before and t[1] is not None:
            rc_again.add(t[0])
        else:
            rc_stray.append(str(ref))
    rc_note = {"recheck_unmatched": {"targets": rc_stray, "why": (
        "이 노드의 derived-from에 상태를 잴 수 있는 근거로 없다 — 닫을 쌍이 없다")}} if rc_stray else {}
    return rc_before, rc_pre, rc_prior, rc_again, rc_note


def _anchored_body(n, name: str, old_text: str, new_text: str) -> str:
    """앵커 편집을 적용한 본문. 앵커는 본문에 꼭 한 곳 맞아야 한다."""
    # **유일성이 안전 계약의 전부다.** 여러 곳에 맞으면 어디를 고칠지
    # 호출자가 정한 바가 없고, 아무 곳이나 고르는 것은 조용히 틀린
    # 자리를 고치는 길이다. 하네스 `Edit` 실측에서 유일성 위반은
    # 5,454건 중 5건(0.09%)이라 이 계약은 실무에서 거의 공짜다.
    hits, windows = nodefile.anchor_windows(n.body, old_text)
    if hits == 0 and (spaced := space_numeric_tags(old_text)) != old_text:
        # 저장본은 태그 방어로 `#숫자` 뒤를 띄웠다(`norm_body`). 호출자가 방금 쓴 글 그대로의
        # 앵커도 같은 변환으로 맞춘다(#292). 원문부터 보는 것은 조각이 코드 구획 한가운데서
        # 시작하면 변환의 구획 판정이 틀릴 수 있어서다.
        old_text = spaced
        hits, windows = nodefile.anchor_windows(n.body, spaced)
    if hits != 1:
        raise WriteError(
            ("앵커가 본문에 없다 — 쓰지 않았다" if hits == 0 else
             f"앵커가 본문에 {hits}곳 맞는다 — 쓰지 않았다"),
            ([f"`old_text`가 `{name}`의 본문에 나오지 않는다. 노드가 "
              f"그 사이 바뀌었을 수 있다 — `read_node`로 지금 본문을 "
              f"보고 그대로 복사해 넣어라. 공백·줄바꿈까지 일치해야 한다. "
              f"큰 노드는 `read_node(view=고칠 문장)`이 그 자리를 앞뒤 문단째 준다."]
             if hits == 0 else
             [f"어느 자리를 고칠지 정해지지 않는다. 앞뒤 줄을 함께 "
              f"넣어 앵커를 **유일하게** 만들어라. 맞는 자리의 앞뒤 문단은 "
              f"`views`를 `read_node(view=…)`로 읽는다."]),
            **({"views": [f"{a}:{b}" for a, b in windows]} if hits else {}))
    body = n.body.replace(old_text, new_text, 1)
    return body


def _edit_edges(vault: Vault, meta: dict, add_edges: dict | None, remove_edges: dict | None, idx,
                _legacy_raw: bool) -> bool:
    """엣지의 제거와 추가를 `meta`에 적용한다. 저장할 것이 달라졌으면 True."""
    changed = False
    # 두 루프 모두 **누적된 `meta`**에서 현재값을 읽는다. 구판은 각자
    # `n.edges(pred)`로 **원본**을 다시 읽었고, 그래서 같은 술어에 add와
    # remove를 함께 주면 remove가 "add가 없었던 것처럼" 계산한 값으로
    # meta를 덮었다 — 원본에 지울 것 하나뿐이었으면 술어를 통째로 `pop`해
    # **방금 추가한 근거까지 사라졌다.** 그러면서 `ok: true`를 냈다.
    #
    # "근거를 A에서 B로 바꾼다"는 드문 호출이 아니라 이관·오타 수정·근거
    # 갱신의 자연스러운 표현이다. 실제로 v3.7.3 이관에서 두 번 걸렸고,
    # 두 번째는 이 결함을 재현해 기록한 직후였다 — 알고도 피해지지 않았다.
    #
    # 제거가 먼저다. id와 제목은 같은 근거이므로(`edge_key`), 저장된 id 표기를
    # 빼고 제목으로 다시 대는 호출이 뒤의 제거에 지워지지 않는다. 같은 근거를
    # 함께 빼고 대면 남는다 — 근거를 조용히 잃지 않는다.
    for pred, tg in (remove_edges or {}).items():
        drop = {edge_key(vault, t, idx) for t in as_list(tg)}
        cur = stored_edges(meta.get(pred))
        keep = [t for t in cur if edge_key(vault, t, idx) not in drop]
        if len(keep) != len(cur):
            changed = True
            if keep:
                meta[pred] = _as_links(vault, pred, keep, legacy_raw=_legacy_raw)
            else:
                meta.pop(pred, None)
    for pred, tg in (add_edges or {}).items():
        cur = stored_edges(meta.get(pred))            # 저장 표기 그대로
        merged = _merge_edges(vault, cur, tg, idx)  # 한 호출 안의 중복도 한 번만 앉는다
        if len(merged) != len(cur):
            meta[pred] = _as_links(vault, pred, merged, legacy_raw=_legacy_raw)
            changed = True
    # 저장 목록에서 바이트가 같은 되풀이는 이 쓰기에서 접는다 — 위의 추가·제거가 옛
    # 표기를 정규 표기로 다시 적어 겹친 것까지. 접기만으로는 쓰지 않는다(`changed` 불변).
    # ponytail: 바이트 비교만 한다(해소가 없어 공짜이고 실패하지 않는다). 키로 접으면
    # raw 근거마다 해소 비용(Windows 실측 ~7 ms)을 내고, 키가 거친 자리에서 서로 다른
    # 근거를 지운다.
    for pred in contract.PREDICATES:
        cur = stored_edges(meta.get(pred))
        if len(set(cur)) != len(cur):
            meta[pred] = list(dict.fromkeys(cur))
    return changed


def update_node(vault: Vault, name: str, body: str | None = None,
                expect_hash: str | None = None, summary: str | None = None,
                add_edges: dict | None = None, remove_edges: dict | None = None,
                old_text: str | None = None, new_text: str | None = None,
                settle: str | None = None, rechecked: list | None = None, *,
                _seen: dict | None = None) -> dict:
    """Apply an ordinary node update under the shared mutation lock.

    `rechecked` names the `derived-from` targets whose recheck this call completes.
    `_seen` is the surface's record of the bodies its caller read (node id →
    `rechecks.state`); a recorded read must still match for a recheck to close
    (Mechanism §4-1)."""
    with mutation_lock(vault):
        return update_node_locked(vault, name, body, expect_hash, summary, add_edges,
                                   remove_edges, old_text, new_text, settle, rechecked,
                                   _seen=_seen)


def _no_change_response(vault: Vault, name: str, path: Path, n: contract.Node, idx,
                        add_edges, remove_edges, date_note: dict, rc_note: dict,
                        rc_before, rc_pre, rc_prior, rc_again, _seen) -> dict:
    res = {"ok": True, "no_change": True, "name": name,
           "path": posix_rel(path, vault.root), "id": n.id,
           "new_hash": sha256_file(path), **date_note,
           **_edge_echo(n, add_edges, remove_edges),
           **node_checks.reference_feedback(vault, path, n.meta, n.body, idx, n), **rc_note}
    if rc_again:
        res.update(rechecks.after_write(vault, idx, path, n.meta, before=rc_before.keys(),
                                        prior=rc_prior, rechecked=rc_again,
                                        changed=False, pre=rc_pre, seen=_seen))
    return res


def _strip_extra_meta(meta: dict, errs: list[str], primary: str | None) -> tuple[dict, str | None]:
    extra_keys = [k for k in meta if k not in contract.ORDER and k not in contract.PREDICATES]
    if not extra_keys:
        return meta, primary
    primary = primary or f"계약 밖 필드가 있는 노드다 — 표면으로 고칠 수 없다: {extra_keys}"
    errs.extend(f"계약 외 필드: {k}" for k in extra_keys)
    return {k: v for k, v in meta.items() if k in contract.ORDER or k in contract.PREDICATES}, primary


def _finalize_update_meta(
    vault: Vault, path: Path, n: contract.Node, idx,
    synced_body: str | None, summary, add_edges, remove_edges,
    _legacy_raw: bool, _raw_summary: bool, errs: list[str], primary: str | None,
) -> tuple[dict, dict, str, bool, str | None, bool, str | None]:
    meta = dict(n.meta)
    changed, replaced_summary = _apply_summary(meta, summary, _raw_summary)
    if _edit_edges(vault, meta, _clean_edge_map(add_edges), _clean_edge_map(remove_edges), idx, _legacy_raw):
        changed = True
    new_body = n.body if synced_body is None else synced_body
    if synced_body is not None and norm_body(synced_body) != norm_body(n.body):
        changed = True
    val_meta, primary = _strip_extra_meta(meta, errs, primary)
    only_conflicts = (synced_body is None and summary is None
                      and not (add_edges or {}).keys() - {"conflicts"}
                      and not (remove_edges or {}).keys() - {"conflicts"}
                      and bool(add_edges or remove_edges))
    return meta, val_meta, new_body, changed, replaced_summary, only_conflicts, primary


def _validate_update_bytes(
    vault: Vault, path: Path, n: contract.Node, idx, val_meta: dict, new_body: str,
    settle: str | None, _pre_check, errs: list[str], primary: str | None,
    *, body_valid: bool = True, _allow_legacy_3col: bool = False,
) -> tuple[bytes, str | None]:
    data, render_errs = node_checks.validate_render(
        vault, path, val_meta, new_body, idx, n.body, _allow_legacy_3col=_allow_legacy_3col)
    errs.extend(render_errs)
    if _pre_check is not None:
        errs.extend(_pre_check(path, data, body_valid=body_valid))
    if settle is not None:
        saved_body = norm_body(contract.parse_bytes(path, data).body)
        if not saved_body or saved_body == norm_body(n.body):
            primary = primary or "보존할 본문이 없거나 변경되지 않았다 — 쓰지도 처분하지도 않았다"
            errs.append("settle은 이 호출이 보존한 evict의 rid다. 이미 노드에 보존된 내용이면 본문을 확인한 뒤 CLI tidy settle로 기록하라.")
    return data, primary


def _commit_update_bytes(
    vault: Vault, idx, path: Path, n: contract.Node, orig_bytes: bytes, orig_hash: str,
    rechecked, data: bytes, _before_write,
) -> tuple:
    """최초 원본 스냅숏 `(orig_bytes, orig_hash)`를 저널 준비·재검토·최종 교체까지 일관되게 대조한다."""
    provenance.finish_revert(vault)
    if not path.is_file() or sha256_file(path) != orig_hash:
        raise WriteError("target changed before write; pending")
    if _before_write is not None:
        _before_write(path, data)
    rc = _recheck_claims(vault, idx, path, n, rechecked, pre_bytes=orig_bytes)
    if nodefile.write_file is nodefile.atomic_write:
        try:
            nodefile.atomic_write(path, data, expect_hash=orig_hash)
        except TargetChangedError as exc:
            raise WriteError("target changed before write; pending") from exc
    else:
        if not path.is_file() or sha256_file(path) != orig_hash:
            raise WriteError("target changed before write; pending")
        nodefile.write_file(path, data)
    return rc


def update_node_locked(vault: Vault, name: str, body: str | None = None,
                expect_hash: str | None = None, summary: str | None = None,
                add_edges: dict | None = None,
                remove_edges: dict | None = None,
                old_text: str | None = None,
                new_text: str | None = None, settle: str | None = None,
                rechecked: list | None = None, *, _before_write=None,
                _stamp=None, _legacy_raw=False, _raw_summary=False, _seen=None, _idx=None,
                _extra_errs: list[str] | None = None, _pre_check=None,
                _allow_legacy_3col: bool = False) -> dict:
    """본문·summary·엣지 수정. 엣지는 **델타**이며 위반은 첫 오류에서 멈추지 않고 일괄 반환한다(#455)."""
    idx, path, n, orig_bytes, orig_hash, old_text, new_text, has_arg_errs, errs, primary, extra = _prepare_update_checks(
        vault, name, body, expect_hash, add_edges, remove_edges, old_text, new_text, settle, _idx, _extra_errs)
    synced_body, date_adjusted, obs_norm, primary, body_valid = _sync_update_candidate(
        vault, n, name, body, old_text, new_text, has_arg_errs, errs, primary, extra,
        allow_legacy_3col=_allow_legacy_3col, idx=idx)
    date_note = _obs_notes(date_adjusted, obs_norm)
    meta, val_meta, new_body, changed, replaced_summary, only_conflicts, primary = _finalize_update_meta(
        vault, path, n, idx, synced_body, summary, add_edges, remove_edges,
        _legacy_raw, _raw_summary, errs, primary)
    allow_noop = not errs and not changed and settle is None and _before_write is None and _pre_check is None
    if allow_noop:
        rc_before, rc_pre, rc_prior, rc_again, rc_note = _recheck_claims(
            vault, idx, path, n, rechecked, pre_bytes=orig_bytes)
        return _no_change_response(vault, name, path, n, idx, add_edges, remove_edges,
                                   date_note, rc_note, rc_before, rc_pre, rc_prior, rc_again, _seen)
    if not only_conflicts:
        meta["updated"] = val_meta["updated"] = _stamp or now_kst()
    data, primary = _validate_update_bytes(
        vault, path, n, idx, val_meta, new_body, settle, _pre_check, errs, primary,
        body_valid=body_valid, _allow_legacy_3col=_allow_legacy_3col)
    if errs:
        raise WriteError(primary or "계약·위상 위반 — 쓰지 않았다", list(dict.fromkeys(errs)), **extra)
    rc_before, rc_pre, rc_prior, rc_again, rc_note = _commit_update_bytes(
        vault, idx, path, n, orig_bytes, orig_hash, rechecked, data, _before_write)
    out = {"ok": True, "name": name, "path": posix_rel(path, vault.root),
           "id": n.id, "new_hash": sha256_bytes(data),
           "updated_kept": only_conflicts, **date_note,
           **_edge_echo(contract.Node(path=path, meta=meta, body=new_body), add_edges, remove_edges),
           **node_checks.reference_feedback(vault, path, meta, new_body, idx, n), **rc_note}
    out.update(rechecks.after_write(vault, idx, path, meta, before=rc_before.keys(),
                                    prior=rc_prior, rechecked=rc_again, pre=rc_pre, seen=_seen))
    if _seen is not None and _seen.get(n.id) == rc_pre:
        _seen[n.id] = rechecks.state(data)
    if synced_body is not None:
        out.update(_body_feedback(n, norm_body(new_body), old_text, summary))
    if replaced_summary is not None:
        out["replaced_summary"] = replaced_summary
    return evictions.after_node_write(vault, out, settle, "merged", path.stem)


def _edge_echo(node, add_edges, remove_edges) -> dict:
    """`update_node` 응답의 연결 목록 — 연결을 건드린 호출에만 싣는다. 본문만 고친 호출에
    바꾸지 않은 목록을 되울리면 응답이 대화에 남아 턴마다 다시 읽힌다. 보존(`distill`)이
    다는 출처도 `add_edges`로 들어오므로 여기에 걸린다."""
    return {"edges": node_checks.edge_report(node)} if add_edges or remove_edges else {}


def _claim_text(body: str) -> str:
    span = rechecks.evidence_span(body)
    return (body[:span[0]] if span else body).strip()


def _body_feedback(node: contract.Node, saved: str, old_text: str | None, summary: str | None) -> dict:
    out = {}
    if old_text is None:
        # 전문 치환은 긴 글을 다시 쓰다 흘릴 수 있다. 앵커 편집은 지울 글을 호출자가 직접 적었다.
        dropped = _dropped(node.body, saved)
        if dropped:
            out["dropped"] = dropped
    if summary is None:
        before, after = _claim_text(node.body), _claim_text(saved)
        if before != after and not set(prose.segment_texts(before)).issubset(prose.segment_texts(after)):
            out["review_summary"] = {
                "summary": node.meta["summary"],
                "note": "검색에 표시되는 요약이다. 바뀐 결정과 다르면 new_hash를 expect_hash로 주어 summary를 갱신하라.",
            }
    return out


def _dropped(old_body: str, new_body: str) -> list[str]:
    """옛 본문의 단위(문단·목록 항목·제목) 가운데 새 본문에 글자 그대로 없는 것.
    고쳐 쓴 단위도 옛 판이 나온다 — 고친 것인지 흘린 것인지는 읽는 쪽이 가른다.
    많으면 앞의 10개를 300자까지만 싣고 나머지는 개수로 알린다."""
    gone = [t for t in prose.segment_texts(old_body) if t not in new_body]
    shown = [t if len(t) <= 300 else t[:299] + "…" for t in gone[:10]]
    return shown + ([f"… 외 {len(gone) - 10}개"] if len(gone) > 10 else [])


def record_candidate(vault: Vault, type: str, nodes: list[str], reason: str = "") -> dict:
    """충돌 후보 상정 (헌법 12조 2항). 같은 근거(basis)의 후보·각하가 이미
    있으면 append하지 않고 기존 기록을 돌려준다 — 12조 2항 후단의 중복 금지와
    12조 3항의 각하 억제가 여기서 함께 닫힌다. 각하는 `osk case dismiss`가 한다."""
    with mutation_lock(vault):
        if type not in CANDIDATE_TYPES:
            raise WriteError(f"미정의 충돌 유형: {type} (Mechanism §4 3항)")
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        parties = []
        for nm in nodes:
            # `live_locate`를 쓴다 — 동명·동 id면 **고르지 않고 거부**한다
            # (Mechanism §2 1항). 구판은 `idx.nodes.get`으로 뒤에 오는 쪽을
            # 조용히 골라, 쓰기 통로가 거부하는 모호성을 이 통로가 사건부에
            # 박제했다. id 핸들도 여기서 함께 해석된다.
            p = nodefile.live_locate(vault, nm, idx)
            if p is None or not p.is_file():
                raise WriteError(f"당사자 노드 없음: {nm} — 근거가 성립하지 않는다")
            try:
                parties.append((idx.node(p).id, sha256_file(p)))
            except (OSError, ValueError) as e:
                raise WriteError(f"당사자 판독 실패: {nm} ({e})")
        # 같은 노드를 제목과 id로 두 번 줘도 근거 키는 하나여야 한다 — 안 그러면
        # 같은 쌍의 후보가 다른 `basis`로 두 번 앉아 중복 억제가 빗나간다.
        parties = sorted(set(parties))
        if len({i for i, _ in parties}) < 2:
            raise WriteError(
                "충돌은 **서로 다른** 둘 이상의 당사자를 요한다 — 자기 자신과의"
                " 충돌은 성립하지 않는다")
        basis = _basis(type, parties)
        recs = ledger_read(vault.candidates)
        same = [r for r in recs if r.get("basis") == basis and r.get("basis_version") == 1]
        if same:
            # 처분(각하·입건)이 있으면 그것을 알린다 — 후보만 알리면 각하된 근거를 다시 묻게 된다
            r = next((x for x in same if x.get("kind") in ("dismiss", "docket")), same[0])
            return {"ok": True, "deduped": True, "rid": r.get("rid"),
                    "kind": r.get("kind"), "basis": basis,
                    **({"case_no": r["case_no"]} if r.get("case_no") else {}),
                    "note": "같은 근거의 기록이 이미 있다 (헌법 12조 2·3항)"}
        rec = ledger_append(vault.candidates, {
            "kind": "candidate", "basis": basis, "basis_version": 1,
            "type": type, "nodes": [i for i, _ in parties], "reason": reason})
        return {"ok": True, "deduped": False, "rid": rec["rid"],
                "basis": basis, "note": "사용자 심의 대상으로 상정됐다"}


def _basis(type: str, parties: list[tuple[str, str]]) -> str:
    """정렬된 당사자 id + 유형 + 검사 당시 상태 해시 (Mechanism §4 2항).
    상태 해시가 '무엇이 달라지면 다시 물어도 되는가'의 답이다 — 없으면 각하가
    영구 봉인이 된다."""
    key = "v1|" + type + "|" + ",".join(sorted(f"{i}@{h}" for i, h in parties))
    return sha256_bytes(key.encode())
