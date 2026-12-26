"""#525 — 기존 이행·수리 장부의 미리 보기, 이동 기록과 보류를 임시 저장소에서 검증한다."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import textwrap
import unittest

import test_growth


def run_case(source):
    test_growth.GrowthTests().check_case(r"""
from osk import doctor, migration_ledger as ml
events = ml.events_path(VAULT)
events.parent.mkdir(parents=True, exist_ok=True)

def ledger(prefix, title, suffix='', complete=True):
    path = events.parent / f'{prefix}-2026-10-01{suffix}.md'
    body = f'# {title} — 2026-10-01\r\n\r\n## 대상\r\n'
    if complete:
        body += '\r\n## 결과\r\n\r\n- 완료'
    path.write_bytes(body.encode())
    return path

def rel(path):
    return path.relative_to(VAULT.root).as_posix()
""" + textwrap.dedent(source))


class MigrationLedgerTests(unittest.TestCase):
    def test_doctor_commands_preview_without_writes_and_apply_once(self):
        run_case(r"""
            import contextlib, io
            from unittest.mock import patch

            def command(*args):
                with patch.object(cli, '_emit') as emit, contextlib.redirect_stderr(io.StringIO()):
                    try:
                        cli.main(['doctor', *args])
                    except SystemExit as exc:
                        return exc.code, emit.call_args.args[0] if emit.called else None
                    return 0, emit.call_args.args[0]

            def files():
                return {p: p.read_bytes() for p in VAULT.root.rglob('*') if p.is_file()}

            source = ledger('evidence-repair', '관측 절 수리')
            old_node('Damage', 'A claim.\n\n# 관측\n\n- [[W1]]\n- unverifiable text\n')
            note = VAULT.root / '00_Scope/W1/Damage.md'
            old_plan, old_orders = doctor.repair_plan_path(VAULT), doctor.repair_orders_path(VAULT)
            old_plan.parent.mkdir(parents=True, exist_ok=True)
            for p in (old_plan, old_orders):
                p.write_bytes(b'earlier report')
            tickets = [core.local_lock_path(n, VAULT.root) for n in
                       ('osk-doctor-confirmation.json', 'osk-doctor-repair-confirmation.json')]
            for ticket in tickets:
                ticket.write_bytes(b'ignored legacy ticket')
            before = files()
            for opts in [('--migrate',), ('--repair',), ('--repair', 'unsourced')]:
                rc, view = command(*opts, '--json', '--plan')
                assert rc == 0 and view['ok'] and not view['applied'] and 'approval_required' not in view, view
                assert files() == before, opts
            assert view['mode'] == 'unsourced' and view['counts']['demote'] == 1, view
            for opts in [('--plan',), ('--told', 'notice', '--plan'), ('--vault', '--migrate'),
                         ('--repair', '--vault'), ('--migrate', '--repair', 'unsourced'),
                         ('--health', '--migrate'), ('--repair', '--told', 'notice'),
                         ('--harness', 'claude', '--repair'), ('--migrate', '--verify'),
                         ('--repair', '--repair', 'unsourced'), ('--mig',), ('--rep',)]:
                rc, output = command(*opts)
                assert rc in (1, 2) and not (output or {}).get('approval_required'), (opts, rc, output)
                assert files() == before, opts

            rc, migrated = command('--migrate')
            assert rc == 0 and migrated['applied'] and not source.exists(), migrated
            assert source.with_suffix('.txt').is_file() and note.read_bytes() == before[note]
            rc, repaired = command('--repair')
            assert rc == 0 and repaired['mode'] == 'mechanical' and repaired['applied']['lift'] == 1, repaired
            assert 'Unverified observations' not in contract.parse(note).body
            assert repaired['counts']['demote'] == 0 and repaired['counts']['remaining'] == 1, repaired
            assert repaired['plan_file'] == rel(old_plan) and repaired['work_order']['file'] == rel(old_orders)
            assert old_plan.read_bytes() != before[old_plan] and old_orders.read_bytes() != before[old_orders]
            rc, moved = command('--repair', 'unsourced')
            assert rc == 0 and moved['applied']['demote'] == 1 and not old_orders.exists(), moved
            assert '## Unverified observations' in contract.parse(note).body
            assert 'unverifiable text' in contract.parse(note).body
            assert len(core.ledger_read(events)) == 3
            assert all(ticket.read_bytes() == b'ignored legacy ticket' for ticket in tickets)
            assert command('--migrate') == (0, {'ok': True, 'applied': []})
            assert command('--repair')[1]['applied'] is None
            assert len(core.ledger_read(events)) == 3
        """)

    def test_a_saved_source_or_new_destination_after_the_audit_stops_a_move(self):
        for what in ('ledger', 'record', 'destination'):
            with self.subTest(what=what):
                run_case(r"""
                    from unittest import TestCase, mock
                    from osk import raw
                    from osk.errors import WriteError
                    if 'SCENARIO' == 'ledger':
                        src = ledger('evidence-repair', '관측 절 수리')
                        dst = src.with_suffix('.txt')
                    else:
                        src = VAULT.root / '00_Scope/W1/_raw/.records/race.txt'
                        src.parent.mkdir(parents=True, exist_ok=True)
                        src.write_bytes(raw.round_block(1, 'ask', 'response').encode())
                        dst = VAULT.root / '_cited/.records/race.txt'
                    original = src.read_bytes()
                    append = core.ledger_append
                    def interrupt(ledger, row, *args, **kwargs):
                        result = append(ledger, row, *args, **kwargs)
                        if ledger == events and row.get('kind') == 'move':
                            if 'SCENARIO' == 'destination':
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                dst.write_bytes(b'other record')
                            else:
                                src.write_bytes(original + b'edit')
                        return result
                    with mock.patch.object(core, 'ledger_append', interrupt), TestCase().assertRaises(WriteError):
                        doctor.migrate(VAULT)
                    assert core.ledger_read(events)[-1]['before'] == core.sha256_bytes(original)
                    if 'SCENARIO' == 'destination':
                        assert dst.read_bytes() == b'other record' and src.read_bytes() == original
                    else:
                        assert not dst.exists() and src.read_bytes() == original + b'edit'
                """.replace('SCENARIO', what))

    def test_single_run_moves_preserve_bytes_and_audit_once(self):
        run_case(r"""
            files = [ledger('evidence-section', '근거 절 이행'),
                     ledger('evidence-section', '관측 절 이행', '-2'),
                     ledger('observation-heading', '관측 절 제목 이행'),
                     ledger('observation-dates', '관측 줄 날짜 이행'),
                     ledger('fork-duplicates', '포크 사본 중복 관측 줄 이행'),
                     ledger('cited-records', '인용 기록 이관'),
                     ledger('evidence-repair', '관측 절 수리')]
            untouched = [ledger('notes', '관측 절 이행'), ledger('evidence-section', '개인 메모', '-3')]
            before = {p: p.read_bytes() for p in files + untouched}
            targets = {rel(p): core.sha256_file(p) for p in files}
            first, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and first['ok'] and 'approval_required' not in first, first
            (name, entries), = first['plan']['migrations']
            assert name == ml.TITLE and dict(entries) == targets, first
            assert all(p.read_bytes() == data for p, data in before.items())
            assert not events.exists() and not list(events.parent.glob('*.txt'))

            done, code = doctor.migrate(VAULT)
            assert code == 0 and done['ok'], done
            manifest = VAULT.root / done['applied'][0]['manifest']
            assert manifest.suffix == '.txt' and '## Results' in manifest.read_text(encoding='utf-8')
            assert all(not p.exists() and p.with_suffix('.txt').read_bytes() == before[p] for p in files)
            assert all(p.read_bytes() == before[p] and not p.with_suffix('.txt').exists() for p in untouched)
            audit = core.ledger_read(events)
            assert len(audit) == len(files) and all(e['kind'] == 'move' and e['rule'] == ml.TITLE for e in audit), audit
            assert {(e['source'], e['dest'], e['before'], e['after']) for e in audit} == {
                (rel(p), rel(p.with_suffix('.txt')), targets[rel(p)], targets[rel(p)]) for p in files}, audit
            assert doctor.migrate(VAULT) == ({'ok': True, 'applied': []}, 0)
            assert core.ledger_read(events) == audit
        """)

    def test_changed_bytes_invalidate_the_planned_move(self):
        run_case(r"""
            from unittest import TestCase
            from osk.errors import WriteError
            path = ledger('evidence-repair', '관측 절 수리')
            first, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0, first
            changed = path.read_bytes().replace(b'\r\n', b'\n')
            path.write_bytes(changed)
            with TestCase().assertRaises(WriteError):
                ml.apply(VAULT, expect=dict(first['plan']['migrations'])[ml.TITLE])
            again, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and again['review_id'] != first['review_id'], again
            assert path.read_bytes() == changed and not events.exists() and not list(events.parent.glob('*.txt'))
            assert doctor.migrate(VAULT)[1] == 0
            assert path.with_suffix('.txt').read_bytes() == changed
        """)

    def test_ignored_destination_cannot_turn_a_synced_move_into_a_deletion(self):
        run_case(r"""
            import subprocess
            from unittest import TestCase
            from osk.errors import WriteError
            def git(*args):
                return subprocess.run(['git', *args], cwd=VAULT.root, check=True, capture_output=True)
            git('init', '-q')
            src = ledger('evidence-repair', '관측 절 수리')
            git('add', '--', rel(src))
            report, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0, report
            ignore = VAULT.root / '.gitignore'
            ignore.write_text('*.txt')
            with TestCase().assertRaises(WriteError):
                ml.apply(VAULT, expect=dict(report['plan']['migrations'])[ml.TITLE])
            report, code = doctor.migrate(VAULT)
            assert code == 1 and 'Git' in report['held'][0]['reason'], report
            assert src.exists() and not src.with_suffix('.txt').exists() and not events.exists()
        """)

    def test_citation_migration_rechecks_git_and_holds_only_ignored_destinations(self):
        run_case(r"""
            import subprocess
            from unittest import TestCase
            from osk import raw
            from osk.errors import WriteError
            def git(*args):
                subprocess.run(['git', *args], cwd=VAULT.root, check=True, capture_output=True)
            git('init', '-q')
            src = VAULT.root / '_cited/old.md'
            src.parent.mkdir(exist_ok=True)
            src.write_bytes(raw.round_block(1, 'ask', 'response').encode())
            git('add', '--', rel(src))
            plan, code = doctor.migrate(VAULT, plan_only=True)
            targets = dict(plan['plan']['migrations'])[doctor.V52]
            (VAULT.root / '.gitignore').write_text('_cited/.records/old.txt\n')
            with TestCase().assertRaises(WriteError):
                raw.consolidate(VAULT, apply=True, expect=targets)
            view, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and 'Git' in view['held'][0]['reason'] and not view['plan']['migrations'], view
            assert src.is_file() and not events.exists()
            src.with_name('other.md').write_bytes(src.read_bytes())
            report, code = doctor.migrate(VAULT)
            assert code == 1 and report['held'] == view['held'], report
            assert src.is_file() and not (src.parent / '.records/old.txt').exists()
            assert (src.parent / '.records/other.txt').read_bytes() == src.read_bytes()
            assert [e['source'] for e in core.ledger_read(events)] == ['_cited/other.md']
        """)

    def test_citation_migration_resumes_only_the_same_physical_file(self):
        run_case(r"""
            import os
            from osk import raw
            original = raw.round_block(1, 'ask', 'response').encode()
            for folder, name in (('_cited', 'root'), ('00_Scope/W1/_raw', 'legacy')):
                src = VAULT.root / folder / f'{name}.md'
                dst = VAULT.root / '_cited/.records' / f'{name}.txt'
                src.parent.mkdir(parents=True, exist_ok=True)
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.write_bytes(original)
                dst.write_bytes(original)
                assert raw.consolidate(VAULT, apply=True)['conflicts'] and src.exists()
                dst.unlink()
                os.link(src, dst)
                view, code = doctor.migrate(VAULT, plan_only=True)
                assert code == 0 and view['plan']['migrations'] and src.samefile(dst), view
                report, code = doctor.migrate(VAULT)
                assert code == 0 and report['applied'][0]['count'] == 1, report
                assert not src.exists() and dst.read_bytes() == original
        """)

    def test_replacing_the_source_during_the_destination_hash_preserves_both_versions(self):
        run_case(r"""
            import os
            from unittest import TestCase, mock
            from osk.errors import WriteError
            src = ledger('evidence-section', '근거 절 이행')
            dst = src.with_suffix('.txt')
            original = src.read_bytes()
            os.link(src, dst)
            digest = core.sha256_file(src)
            event = core.ledger_append(events, {'kind': 'move', 'source': rel(src), 'dest': rel(dst),
                                                'before': digest, 'after': digest, 'rule': ml.TITLE})
            checksum = core.sha256_file
            edited = src.with_suffix('.tmp')
            edited.write_bytes(b'editor save')
            def replace(path):
                if path == dst and edited.exists():
                    edited.replace(src)
                return checksum(path)
            with mock.patch.object(core, 'sha256_file', replace), TestCase().assertRaises(WriteError):
                ml.move_file(VAULT, event)
            assert src.read_bytes() == b'editor save' and dst.read_bytes() == original
        """)

    def test_editor_save_before_claim_is_restored_without_overwriting_the_destination(self):
        run_case(r"""
            import os
            from unittest import TestCase, mock
            from osk.errors import WriteError
            src = ledger('evidence-section', '근거 절 이행')
            dst = src.with_suffix('.txt')
            original = src.read_bytes()
            os.link(src, dst)
            rename = Path.rename
            def replace(path, target):
                if path == src:
                    edited = src.with_suffix('.tmp')
                    edited.write_bytes(b'editor save')
                    edited.replace(src)
                return rename(path, target)
            with mock.patch.object(Path, 'rename', replace), TestCase().assertRaises(WriteError):
                doctor.migrate(VAULT)
            assert src.read_bytes() == b'editor save' and dst.read_bytes() == original
            assert not list((VAULT.root / '.osk/migration-holds').iterdir())
        """)

    def test_interrupted_private_hold_is_cleaned_only_for_the_audited_destination(self):
        run_case(r"""
            import os
            from unittest import TestCase, mock
            from osk.errors import WriteError
            src = VAULT.root / '_cited/old.md'
            dst = VAULT.root / '_cited/.records/old.txt'
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(b'original')
            os.link(src, dst)
            folder = VAULT.root / '.osk/migration-holds'
            unlink = Path.unlink
            def crash(path, **kw):
                if path.parent == folder:
                    raise OSError('interrupted')
                return unlink(path, **kw)
            with mock.patch.object(Path, 'unlink', crash), TestCase().assertRaisesRegex(OSError, 'interrupted'):
                doctor.migrate(VAULT)
            held, = folder.iterdir()
            assert held.samefile(dst) and not src.exists()
            doctor.migrate(VAULT, plan_only=True)
            assert held.exists()
            dst.unlink()
            dst.write_bytes(b'original')
            with TestCase().assertRaises(WriteError):
                doctor.migrate(VAULT)
            assert held.exists() and dst.exists()
            dst.unlink()
            os.link(held, dst)
            assert doctor.migrate(VAULT)[1] == 0
            assert not held.exists() and dst.read_bytes() == b'original'
        """)

    def test_same_day_writes_reserve_old_names_and_finish_interrupted_moves(self):
        run_case(r"""
            import os
            src = ledger('evidence-section', '근거 절 이행')
            dst = src.with_suffix('.txt')
            next_file = ml.fresh(VAULT, src.stem)
            assert next_file.name == src.stem + '-2.txt', next_file
            next_file.write_bytes(b'new')
            assert ml.fresh(VAULT, src.stem).name == src.stem + '-3.txt'
            original = src.read_bytes()
            os.link(src, dst)  # interrupted immediately before unlink
            assert doctor.migrate(VAULT)[1] == 0
            assert not src.exists() and dst.read_bytes() == original and next_file.read_bytes() == b'new'
        """)

    def test_existing_destination_node_reference_and_incomplete_ledger_are_held(self):
        run_case(r"""
            conflict = ledger('cited-records', '인용 기록 이관')
            dest = conflict.with_suffix('.txt')
            dest.write_bytes(b'keep')
            cited = ledger('observation-heading', '관측 절 제목 이행')
            old_node('A', f'본문\n\n# 관측\n\n- 2026-10-01 · `{rel(cited)}` — 이행 기록')
            unfinished = ledger('observation-dates', '관측 줄 날짜 이행', complete=False)
            truncated = ledger('evidence-repair', '관측 절 수리', complete=False)
            truncated.write_bytes(truncated.read_bytes() + '\n## 결과\n'.encode())
            merged = ledger('fork-duplicates', '포크 사본 중복 관측 줄 이행')
            merged.write_bytes(b'<<<<<<< HEAD\n' + merged.read_bytes() + b'\n=======\n>>>>>>> other\n')
            files = (conflict, cited, unfinished, truncated, merged)
            held = {rel(p) for p in files}
            before = {p: p.read_bytes() for p in (*files, dest)}
            assert {r['path'] for r in ml.plan(VAULT) if r['new'] is None and r['reason']} == held
            result, code = doctor.migrate(VAULT)
            assert code == 1 and {r['path'] for r in result['held']} == held, result
            assert all(p.read_bytes() == data for p, data in before.items()) and not events.exists()
        """)


if __name__ == '__main__':
    unittest.main()
