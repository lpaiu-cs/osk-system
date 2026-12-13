"""#525 — 기존 이행·수리 장부의 승인, 이동 기록과 보류를 임시 저장소에서 검증한다."""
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
    def test_confirmed_moves_preserve_bytes_and_audit_once(self):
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
            first, code = doctor.migrate(VAULT)
            assert code == 2 and first['approval_required'], first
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

    def test_changed_bytes_require_fresh_approval(self):
        run_case(r"""
            from unittest import TestCase
            from osk.errors import WriteError
            path = ledger('evidence-repair', '관측 절 수리')
            first, code = doctor.migrate(VAULT)
            assert code == 2, first
            changed = path.read_bytes().replace(b'\r\n', b'\n')
            path.write_bytes(changed)
            with TestCase().assertRaises(WriteError):
                ml.apply(VAULT, expect=dict(first['plan']['migrations'])[ml.TITLE])
            again, code = doctor.migrate(VAULT)
            assert code == 2 and again['review_id'] != first['review_id'], again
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
            report, code = doctor.migrate(VAULT)
            assert code == 2, report
            ignore = VAULT.root / '.gitignore'
            ignore.write_text('*.txt')
            with TestCase().assertRaises(WriteError):
                ml.apply(VAULT, expect=dict(report['plan']['migrations'])[ml.TITLE])
            report, code = doctor.migrate(VAULT)
            assert code == 1 and 'Git' in report['held'][0]['reason'], report
            assert src.exists() and not src.with_suffix('.txt').exists() and not events.exists()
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
            assert doctor.migrate(VAULT)[1] == 2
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
