import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'codex_incremental.py'


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.notes = self.root / 'notes'
        self.sessions = self.root / 'sessions'
        self.state = self.root / 'private-state'
        self.notes.mkdir()
        self.sessions.mkdir()
        self.session = str(uuid.uuid4())
        self.source = self.sessions / f'rollout-{self.session}.jsonl'
        self.config = self.root / 'private.toml'
        self.config.write_text('[paths]\nnotes_root = "notes"\nstate_dir = "private-state"\n'
                               'codex_sessions = "sessions"\n[settings]\ntimezone = "Asia/Shanghai"\n',
                               encoding='utf-8')
        events = [
            {'type': 'event_msg', 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'id': 'u1',
                'content': [{'type': 'input_text', 'text': '请记录'}]}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'id': 'a1',
                'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': '完成测试'}]}},
            {'type': 'event_msg', 'payload': {'type': 'task_complete'}},
        ]
        self.source.write_text(''.join(json.dumps({'timestamp': '2026-12-02T23:30:00Z', **e},
                               ensure_ascii=False) + '\n' for e in events), encoding='utf-8')

    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-B', str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8',
                              env={**os.environ, 'PYTHONUTF8': '1'})

    def test_configured_paths_timezone_and_increment(self):
        common = ['--config', self.config, '--session', self.session]
        result = self.run_cli('preview', *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        batch = json.loads(result.stdout)
        draft = self.root / 'draft.json'
        draft.write_text(json.dumps({'start': batch['start'], 'end': batch['end'],
            'sha256': batch['sha256'], 'entries': [{'date': '2026-12-03', 'title': '测试',
            'body': '完成测试', 'sources': ['a1']}], 'ignored': ['u1']}, ensure_ascii=False), encoding='utf-8')
        logs = self.notes / 'demo' / '日志'
        result = self.run_cli('archive', *common, '--draft', draft, '--log-dir', logs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((logs / '2026-12-03.md').is_file())
        self.assertTrue((self.state / f'{self.session}.json').is_file())
        result = self.run_cli('preview', *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['messages'], [])

    def test_moved_session_resumes_in_both_directions_without_rewriting_on_preview(self):
        meta = (json.dumps({'type':'session_meta', 'payload':{'id':self.session}}) + '\n').encode()
        first = self.source.read_bytes()
        second = first.replace(b'"u1"', b'"u2"').replace(b'"a1"', b'"a2"')
        self.source.write_bytes(meta + first + second)
        common = ['--config', self.config, '--session', self.session]
        logs = self.notes / 'demo' / 'logs'
        checkpoint = self.state / f'{self.session}.json'
        target = self.root / 'archived_sessions' / self.source.name
        target.parent.mkdir()
        for i in (1, 2):
            result = self.run_cli('preview', *common, '--max-turns', '1')
            self.assertEqual(result.returncode, 0, result.stderr)
            batch = json.loads(result.stdout)
            self.assertEqual([m['id'] for m in batch['messages']], [f'u{i}', f'a{i}'])
            if i == 2:
                self.assertEqual(checkpoint.read_bytes(), prior)
                self.assertEqual(Path(batch['source']), target)
            draft = self.root / 'draft.json'
            draft.write_text(json.dumps({**batch, 'entries':[{'date':'2026-12-03',
                'title':f'Task {i}', 'body':'Done', 'sources':[f'a{i}']}], 'ignored':[f'u{i}']}), encoding='utf8')
            result = self.run_cli('archive', *common, '--draft', draft, '--log-dir', logs)
            self.assertEqual(result.returncode, 0, result.stderr)
            if i == 1:
                prior = checkpoint.read_bytes()
                self.source.rename(target)
                original = target.read_bytes()
                target.write_bytes(original.replace(b'"a1"', b'"z1"'))
                changed = self.run_cli('preview', *common)
                self.assertNotEqual(changed.returncode, 0)
                self.assertIn('bytes changed', changed.stderr)
                self.assertEqual(checkpoint.read_bytes(), prior)
                target.write_bytes(original)
        self.assertEqual(Path(json.loads(checkpoint.read_bytes())['source']), target)
        target.rename(self.source)
        result = self.run_cli('preview', *common)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['messages'], [])

    def test_archived_session_rejects_duplicates_and_wrong_internal_id(self):
        target = self.root / 'archived_sessions' / self.source.name
        target.parent.mkdir()
        args = ['preview', '--config', self.config, '--session', self.session]
        target.write_bytes(self.source.read_bytes())
        duplicate = self.run_cli(*args)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn('found 2', duplicate.stderr)
        self.source.unlink()
        meta = (json.dumps({'type':'session_meta', 'payload':{'id':str(uuid.uuid4())}}) + '\n').encode()
        target.write_bytes(meta + target.read_bytes())
        mismatch = self.run_cli(*args)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn('identity', mismatch.stderr)
        self.assertFalse(self.state.exists())

    def test_cli_one_turn_then_backfill_at_live_start(self):
        first = self.source.read_bytes()
        second = first.replace(b'"u1"', b'"u2"').replace(b'"a1"', b'"a2"')
        self.source.write_bytes(first + second)
        common = ['--config', self.config, '--session', self.session]
        result = self.run_cli('preview', *common, '--max-turns', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['end'], len(first))
        initial = [*common, '--start', len(first), '--max-turns', '1']
        batch = json.loads(self.run_cli('preview', *initial).stdout)
        draft = self.root / 'draft.json'
        draft.write_text(json.dumps({'start': batch['start'], 'end': batch['end'],
            'sha256': batch['sha256'], 'entries': [{'date': '2026-12-03', 'title': 'Test',
            'body': 'Result', 'sources': ['a2']}], 'ignored': ['u2']}), encoding='utf-8')
        result = self.run_cli('archive', *initial, '--draft', draft, '--log-dir', self.notes / 'demo' / '日志')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_cli('preview', *common, '--track', 'backfill')
        self.assertEqual(result.returncode, 0, result.stderr)
        backfill = json.loads(result.stdout)
        self.assertEqual(backfill['end'], len(first))
        self.assertTrue(backfill['backfill_complete'])
        self.assertEqual([m['id'] for m in backfill['messages']], ['u1', 'a1'])

    def test_log_directory_must_be_inside_configured_root(self):
        common = ['--config', self.config, '--session', self.session]
        batch = json.loads(self.run_cli('preview', *common).stdout)
        draft = self.root / 'draft.json'
        draft.write_text(json.dumps({'start': batch['start'], 'end': batch['end'],
            'sha256': batch['sha256'], 'entries': [], 'ignored': []}), encoding='utf-8')
        result = self.run_cli('archive', *common, '--draft', draft,
                              '--log-dir', self.root / 'notes-other' / 'logs')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('inside the projects directory', result.stderr)
        self.assertFalse(self.state.exists())

    def test_history_budgets_and_command_overrides_do_not_change_checkpoints(self):
        first = self.source.read_bytes()
        self.source.write_bytes(first + first.replace(b'"u1"', b'"u2"').replace(b'"a1"', b'"a2"'))
        with self.config.open('a', encoding='utf-8') as config:
            config.write('\n[limits]\nhistory_turns=1\nhistory_chars=10\n')
        args = ['preview','--config',self.config,'--session',self.session]
        def turns(*options):
            result = self.run_cli(*args, *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)['turns']
        self.assertEqual(turns(), 1)
        self.assertEqual(turns('--max-chars', '300'), 1)
        self.assertEqual(turns('--max-turns', '2'), 1)
        self.assertEqual(turns('--max-turns', '2', '--max-chars', '300'), 2)
        self.assertFalse(self.state.exists())

    def test_long_turn_requires_review_and_all_omissions_are_recoverable(self):
        answer = ("Initial finding.\n" + "output=123\n" * 4500 +
                  "更正：取消前一方案，样品 B 重新计算。\n" + "output=456\n" * 4800 + "Next step.")
        self.source.write_text(self.source.read_text(encoding='utf8').replace(
            '完成测试', json.dumps(answer, ensure_ascii=False)[1:-1]), encoding='utf8')
        args = ['--config', self.config, '--session', self.session]
        preview = self.run_cli('preview', *args)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        batch = json.loads(preview.stdout)
        self.assertEqual(batch['review_required'], ['a1'])
        self.assertEqual(batch['messages'][0]['text'], '请记录')
        item = batch['messages'][1]
        shown = ''.join(text for _, _, text in item['spans'])
        self.assertLessEqual(len(shown) + 3, 4000)
        for key in ('Initial finding', '取消前一方案', 'Next step'):
            self.assertIn(key, shown)
        self.assertNotIn('text', item)
        start, end = item['omitted'][0]
        part = self.run_cli('preview', *args, '--excerpt', 'a1', start, min(start + 300, end))
        self.assertEqual(part.returncode, 0, part.stderr)
        self.assertEqual(json.loads(part.stdout)['text'], answer[start:min(start + 300, end)])
        self.assertEqual(json.loads(part.stdout)['sha256'], batch['sha256'])
        for requested in (['missing', 0, 10], ['a1', -1, 1], ['a1', 0, 4001], ['a1', 4, 3]):
            self.assertNotEqual(self.run_cli('preview', *args, '--excerpt', *requested).returncode, 0)
        draft = self.root / 'draft.json'
        data = {k:batch[k] for k in ('start','end','sha256')}
        data.update(entries=[dict(date='2026-12-03', title='Plan', body='Recompute B.', sources=['a1'])],
                    ignored=['u1'])
        full = [*args, '--draft', draft, '--log-dir', self.notes / 'study/logs']
        for reviewed in ([], ['u1']):
            draft.write_text(json.dumps(dict(data, reviewed=reviewed)), encoding='utf8')
            failed = self.run_cli('archive', *full)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('reviewed', failed.stderr)
            self.assertFalse(self.state.exists())
            self.assertFalse(list(self.notes.iterdir()))
        draft.write_text(json.dumps(dict(data, reviewed=['a1'])), encoding='utf8')
        self.assertEqual(self.run_cli('archive', *full, '--dry-run').returncode, 0)
        self.assertFalse(self.state.exists())
        done = self.run_cli('archive', *full)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['end'], self.source.stat().st_size)
        self.assertEqual(json.loads(self.run_cli('preview', *args).stdout)['messages'], [])

    def test_multi_project_cli_without_default_directory(self):
        common = ['--config', self.config, '--session', self.session]
        batch = json.loads(self.run_cli('preview', *common).stdout)
        draft = self.root / 'draft.json'
        logs = [self.notes / 'repo' / '日志', self.notes / 'material' / '日志']
        entries = [{'date': '2026-12-03', 'title': name, 'body': 'result',
                    'sources': ['a1'], 'log_dir': str(path)}
                   for name, path in zip(('repo', 'material'), logs)]
        draft.write_text(json.dumps({'start': batch['start'], 'end': batch['end'],
            'sha256': batch['sha256'], 'entries': entries, 'ignored': ['u1']},
            ensure_ascii=False), encoding='utf-8')
        result = self.run_cli('archive', *common, '--draft', draft, '--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertTrue(preview['dry_run'])
        self.assertEqual(preview['would_create'], [str(p.resolve() / '2026-12-03.md') for p in logs])
        self.assertEqual(preview['would_update'], [])
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.notes.iterdir()), [])
        result = self.run_cli('archive', *common, '--draft', draft)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['archived'], preview['would_create'])
        for directory in logs:
            self.assertTrue((directory / '2026-12-03.md').is_file())

    def test_bom_config_and_draft_work_without_private_state_changes(self):
        self.config.write_text(self.config.read_text(encoding='utf-8'), encoding='utf-8-sig')
        args = ['--config', self.config, '--session', self.session]
        result = self.run_cli('preview', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        batch = json.loads(result.stdout)
        draft = self.root / 'draft.json'
        task = {'date': '2026-12-03', 'body': 'Result', 'title': 'Test', 'sources': ['u1','a1']}
        draft.write_text(json.dumps({**{k: batch[k] for k in ('start','end','sha256')},
                                     'entries': [task], 'ignored': []}), encoding='utf-8-sig')
        result = self.run_cli('archive', *args, '--log-dir', self.notes / 'repo' / '日志',
                              '--draft', draft, '--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.notes.iterdir()), [])

    def test_missing_timezone_data_does_not_break_help_or_utc(self):
        def isolated(*args):
            return subprocess.run([sys.executable, '-B', '-S', str(SCRIPT), *map(str, args)],
                                  capture_output=True, text=True, encoding='utf-8',
                                  env={**os.environ, 'PYTHONTZPATH': '', 'PYTHONUTF8': '1'})
        self.assertEqual(isolated('--help').returncode, 0)
        args = ['preview', '--config', self.config, '--session', self.session]
        result = isolated(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('tzdata', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        self.config.write_text(self.config.read_text(encoding='utf-8').replace('Asia/Shanghai','UTC'),
                               encoding='utf-8')
        result = isolated(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['turns'], 1)
        self.assertFalse(self.state.exists())

    def test_indexed_archive_validates_every_log_folder_and_uses_registered_labels(self):
        (self.root / '.obsidian').mkdir()
        config = self.config.read_text(encoding='utf8').replace('[paths]', '[paths]\nvault_root = "."')
        self.config.write_text(config, encoding='utf8')
        index = self.notes / 'README.md'
        index.write_text('| [研究A](Study/Overview.md) | A |\n| [Library](Tool/Overview.md) | B |\n',
                         encoding='utf8')
        study, tool = self.notes / 'Study', self.notes / 'Tool'
        for folder in (study, tool):
            folder.mkdir()
            (folder / 'Overview.md').write_text('# Overview\n', encoding='utf8')
        (study / '日志').mkdir()
        args = ['--config', self.config, '--session', self.session]
        batch = json.loads(self.run_cli('preview', *args).stdout)
        draft = self.root / 'draft.json'
        data = {k: batch[k] for k in ('start', 'end', 'sha256')}
        first = dict(date='2026-12-03', title='Code', body='Verified', sources=['a1'], log_dir=str(tool / 'logs'))
        def prepare(folder):
            second = dict(first, title='Study', log_dir=str(folder))
            draft.write_text(json.dumps(dict(data, entries=[first, second], ignored=['u1'])), encoding='utf8')
        args.extend(['--draft', draft])
        for wrong in (self.notes / 'Stduy' / '日志', study / '主题', study / 'logs'):
            prepare(wrong)
            for flags in (['--dry-run'], []):
                result = self.run_cli('archive', *args, *flags)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(self.state.exists())
                self.assertFalse(wrong.exists())
                self.assertFalse((tool / 'logs').exists())
        prepare(study / '日志')
        result = self.run_cli('archive', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        note = (study / '日志' / '2026-12-03.md').read_text(encoding='utf8')
        self.assertIn('project: "研究A"', note)
        self.assertTrue((tool / 'logs' / '2026-12-03.md').is_file())

    def test_explicit_obsidian_vault_is_checked_before_writing_any_note(self):
        config = self.config.read_text(encoding='utf-8').replace('[paths]', '[paths]\nvault_root = "."')
        self.config.write_text(config, encoding='utf-8')
        args = ['--config', self.config, '--session', self.session]
        preview = self.run_cli('preview', *args)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        batch = json.loads(preview.stdout)
        draft = self.root / 'draft.json'
        draft.write_text(json.dumps({'start':batch['start'],'end':batch['end'],'sha256':batch['sha256'],
            'entries':[{'date':'2026-12-03','title':'Test','body':'done','sources':['a1']}],
            'ignored':['u1']}), encoding='utf-8')
        args.extend(['--draft',draft,'--log-dir',self.notes / 'demo' / '日志'])
        def refused():
            result = self.run_cli('archive', *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('vault', result.stderr.lower())
            self.assertFalse(self.state.exists())
            self.assertEqual(list(self.notes.iterdir()), [])
        refused()
        (self.root / '.obsidian').mkdir()
        self.config.write_text(config.replace('vault_root = "."','vault_root = "sessions"'),encoding='utf-8')
        (self.sessions / '.obsidian').mkdir()
        refused()
        self.config.write_text(config, encoding='utf-8')
        missing = self.run_cli('archive', *args)
        self.assertNotEqual(missing.returncode, 0, missing.stdout)
        self.assertFalse(self.state.exists())
        (self.notes / 'demo').mkdir()
        (self.notes / 'demo' / 'Overview.md').write_text('# Demo', encoding='utf8')
        (self.notes / 'README.md').write_text('| [示例](demo/Overview.md) | Test |\n', encoding='utf8')
        result = self.run_cli('archive', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list((self.root / '.obsidian').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
