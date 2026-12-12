import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'codex_incremental.py'
sys.path.insert(0, str(SCRIPT.parent))
try:
    import codex_incremental as agent
finally:
    sys.path.pop(0)


def event(kind, **fields):
    return (json.dumps({'timestamp': '2026-12-02T13:00:00Z', 'type': kind,
                        'payload': fields}, ensure_ascii=False) + '\n').encode()


def turn(number, text, *, interrupted=False):
    start = event('event_msg', type='task_started')
    user = event('response_item', type='message', role='user', id=f'u{number}',
                 content=[{'type': 'input_text', 'text': '请记录'}])
    result = event('response_item', type='message', role='assistant', id=f'a{number}',
                   phase='final_answer', content=[{'type': 'output_text', 'text': text}])
    end = event('event_msg', type='turn_aborted' if interrupted else 'task_complete')
    return start + user + result + end


class IncrementalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.old_root, self.old_state = agent.ROOT, agent.STATE
        self.addCleanup(self.restore)
        agent.ROOT, agent.STATE = root / 'assistant', root / 'state'
        self.source = root / 'source.jsonl'
        self.logs = root / 'projects' / 'demo' / '日志'
        self.draft = root / 'draft.json'
        self.session = 'session'

    def restore(self):
        agent.ROOT, agent.STATE = self.old_root, self.old_state

    def make_draft(self, batch, entries, ignored):
        self.draft.write_text(json.dumps({'start': batch['start'], 'end': batch['end'],
            'sha256': batch['sha256'], 'entries': entries, 'ignored': ignored}, ensure_ascii=False), encoding='utf-8')

    def test_batch_incomplete_increment_and_retry(self):
        self.source.write_bytes(turn(1, 'A' * 20) + turn(2, 'B' * 20) + event('event_msg', type='task_started'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state, 25)
        self.assertEqual([m['id'] for m in batch['messages']], ['u1', 'a1'])
        self.make_draft(batch, [{'date':'2026-12-02','title':'完成一','body':'完成第一项。','sources':['a1']}], ['u1'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 25)
        note = self.logs / '2026-12-02.md'
        first = note.read_bytes()
        agent.archive(self.session, self.source, state, self.draft, self.logs, 25)
        self.assertEqual(note.read_bytes(), first)
        current = agent.load_state(self.session, self.source)
        second = agent.preview(self.session, self.source, current, 25)
        self.assertEqual([m['id'] for m in second['messages']], ['u2', 'a2'])
        self.make_draft(second, [{'date':'2026-12-02','title':'完成二','body':'完成第二项。','sources':['a2']}], ['u2'])
        agent.archive(self.session, self.source, current, self.draft, self.logs, 25)
        empty = agent.preview(self.session, self.source, agent.load_state(self.session, self.source), 25)
        self.assertEqual(empty['messages'], [])
        self.assertEqual(empty['start'], empty['end'])
        self.assertEqual(note.read_text(encoding='utf-8').count('完成第一项'), 1)

    def test_interrupted_turn_and_bad_draft(self):
        self.source.write_bytes(turn(1, '被中断', interrupted=True))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.assertEqual(batch['messages'][0]['turn_status'], 'interrupted')
        self.make_draft(batch, [{'date':'2026-12-02','title':'无来源','body':'内容','sources':['unknown']}], [])
        with self.assertRaises(ValueError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.STATE.exists())
        self.assertFalse(self.logs.exists())

    def test_substantive_ignored_message_does_not_advance(self):
        self.source.write_bytes(event('event_msg', type='task_started') +
            event('response_item', type='message', role='assistant', id='a1', phase='final_answer',
                  content=[{'type':'output_text', 'text':'Joey work'}]) +
            event('response_item', type='message', role='assistant', id='a2', phase='final_answer',
                  content=[{'type':'output_text', 'text':'Other project work'}]) +
            event('event_msg', type='task_complete'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.make_draft(batch, [{'date':'2026-12-02','title':'Joey','body':'Joey work',
                                 'sources':['a1']}], ['a2'])
        with self.assertRaisesRegex(ValueError, 'substantive'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.STATE.exists())
        self.assertFalse(self.logs.exists())

    def test_start_inside_turn_is_rejected(self):
        start_event = event('event_msg', type='task_started')
        self.source.write_bytes(start_event + turn(1, 'first')[len(start_event):])
        with self.assertRaisesRegex(ValueError, 'start of a turn'):
            agent.load_state(self.session, self.source, start=len(start_event))

        # Existing legacy state may also point inside a turn; never silently skip it.
        legacy = {'offset': len(start_event), 'coverage_start': len(start_event),
                  'prefix_sha256': agent.digest_prefix(self.source, len(start_event))}
        with self.assertRaisesRegex(ValueError, 'turn boundary'):
            agent.preview(self.session, self.source, legacy)
        self.assertFalse(agent.STATE.exists())

    def test_missing_phase_does_not_silently_discard_a_text_reply(self):
        message = turn(1, 'verified result').replace(b'"phase": "final_answer", ', b'')
        self.assertNotIn(b'"phase"', message)
        self.source.write_bytes(message)
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.assertEqual([m['id'] for m in batch['messages']], ['u1', 'a1'])
        self.assertEqual(batch['messages'][-1]['text'], 'verified result')
        self.make_draft(batch, [], ['u1'])
        with self.assertRaises(ValueError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.STATE.exists())

    def test_cli_rejects_direct_checkpoint_commit(self):
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), 'commit', '--session', self.session],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('invalid choice', result.stderr)
        self.assertFalse(agent.STATE.exists())

    def test_oversized_turn_and_source_changed(self):
        self.source.write_bytes(turn(1, 'x' * 100))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state, 10)
        self.assertEqual(len(batch['messages']), 2)
        agent.commit(self.session, self.source, state, batch['end'], batch['sha256'])
        data = bytearray(self.source.read_bytes())
        data[1] = ord('X')
        self.source.write_bytes(data)
        with self.assertRaises(ValueError):
            agent.preview(self.session, self.source, agent.load_state(self.session, self.source))

    def test_preview_gaps_cover_dense_prose_and_code_without_losing_message_offsets(self):
        for content in ('x' * 30000 + '更正：不要提交。' + 'z' * 65000,
                        'Begin\n~~~python\n' + ''.join(f'row={n}\n' for n in range(2000)) + '~~~\nFinal',
                        ''.join(f'Observation {n} differs.\n' for n in range(800))):
            with self.subTest(size=len(content)):
                self.source.write_bytes(turn(1, content))
                state = agent.load_state(self.session, self.source)
                batch = agent.preview(self.session, self.source, state)
                msg = batch['messages'][-1]
                self.assertEqual(msg['chars'], len(content))
                self.assertLessEqual(sum(len(row[2]) for row in msg['spans']), 3997)
                if '更正' in content:
                    self.assertIn('不要提交', ''.join(row[2] for row in msg['spans']))
                parts = [[a, b, content[a:b]] for a, b in msg['omitted']] + msg['spans']
                self.assertEqual(''.join(text for _, _, text in sorted(parts)), content)
                self.assertTrue(all(content[a:b] == text for a, b, text in msg['spans']))
                self.assertFalse(agent.STATE.exists())

    def test_long_user_and_reply_share_preview_budget_and_keep_all_message_ids(self):
        self.source.write_bytes(turn(1,'result ' * 2000).replace('请记录'.encode(), b'question ' * 2000))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state, max_chars=800)
        self.assertEqual(batch['review_required'], ['u1','a1'])
        self.assertEqual(batch['end'], self.source.stat().st_size)
        self.assertLessEqual(sum(len(text) for m in batch['messages'] for a,b,text in m['spans']), 800)
        self.assertTrue(all(m['spans'] and m['omitted'] for m in batch['messages']))
        self.assertFalse(agent.STATE.exists())

    def test_backfill_cannot_cross_live_coverage(self):
        first = turn(1, 'first')
        self.source.write_bytes(first + turn(2, 'second'))
        live = agent.load_state(self.session, self.source, start=len(first))
        agent.commit(self.session, self.source, live, self.source.stat().st_size,
                     agent.digest_prefix(self.source, self.source.stat().st_size))
        backfill = agent.load_state(self.session, self.source, track='backfill')
        batch = agent.preview(self.session, self.source, backfill)
        self.make_draft(batch, [], [message['id'] for message in batch['messages']])
        with self.assertRaisesRegex(ValueError, 'overlaps live coverage'):
            agent.archive(self.session, self.source, backfill, self.draft, self.logs, 12000, 'backfill')
        self.assertFalse(agent.state_file(self.session, 'backfill').exists())
        self.assertFalse(self.logs.exists())

    def test_one_message_can_be_recorded_in_two_projects_and_retried(self):
        self.source.write_bytes(turn(1, 'Repo change and material result'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        other = self.logs.parent.parent / 'material' / '日志'
        entries = [
            {'date': '2026-12-02', 'title': 'Repo', 'body': 'change', 'sources': ['a1']},
            {'date': '2026-12-02', 'title': 'Material', 'body': 'result', 'sources': ['a1'], 'log_dir': str(other)},
        ]
        self.make_draft(batch, entries, ['u1'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        notes = [self.logs / '2026-12-02.md', other / '2026-12-02.md']
        before = [p.read_bytes() for p in notes]
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual([p.read_bytes() for p in notes], before)
        self.assertEqual(agent.load_state(self.session, self.source)['offset'], batch['end'])

    def test_failure_in_second_project_leaves_progress_unchanged_and_retry_is_safe(self):
        self.source.write_bytes(turn(1, 'two projects'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        other = self.logs.parent.parent / 'material' / '日志'
        self.make_draft(batch, [
            {'date': '2026-12-02', 'title': 'Repo', 'body': 'change', 'sources': ['a1']},
            {'date': '2026-12-02', 'title': 'Material', 'body': 'result', 'sources': ['a1'], 'log_dir': str(other)},
        ], ['u1'])
        original = agent.os.replace
        def fail_second(src, dest):
            if Path(dest).parent == other:
                raise OSError('simulated second-project write failure')
            return original(src, dest)
        with patch.object(agent.os, 'replace', side_effect=fail_second):
            with self.assertRaisesRegex(OSError, 'second-project'):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        first = self.logs / '2026-12-02.md'
        self.assertTrue(first.exists())
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        original_draft = self.draft.read_bytes()
        self.source.write_bytes(self.source.read_bytes() + turn(2, 'new task'))
        retry = agent.preview(self.session, self.source, state)
        self.assertEqual(retry['end'], batch['end'])
        self.assertEqual(len(retry['pending_targets']), 2)
        self.make_draft(batch, json.loads(original_draft)['entries'][:1], ['u1'])
        with self.assertRaisesRegex(ValueError, 'pending'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        self.draft.write_bytes(original_draft)
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(list(agent.STATE.glob('*.pending')))
        self.assertEqual(first.read_text(encoding='utf-8').count('## Repo'), 1)
        self.assertTrue((other / '2026-12-02.md').is_file())
        self.assertEqual(agent.load_state(self.session, self.source)['offset'], batch['end'])

    def prepare_one(self, number=1):
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.make_draft(batch, [{'date': '2026-12-02', 'title': 'Task', 'body': 'new result',
                                 'sources': [f'a{number}']}], [f'u{number}'])
        return state, batch

    def legacy_log(self):
        self.source.write_bytes(turn(1, 'Run `B17` has 12 files') + turn(2, 'Retry `B18` has 3 files'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        entry = {'date':'2026-12-02', 'title':'Review', 'sources':['u1','a1','u2','a2'],
                 'body':'- `B17` produced 12 files.\n- `B18` produced 3 files.',
                 'covered_by':{'a1':['`B17`','12 files'], 'a2':['`B18`','3 files']}}
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        text = '---\nsources:\n  - "agent:codex/session"\n---\n# Work\n\n## Review\n\n' + entry['body'] + '\n'
        note.write_bytes(text.replace('\n', '\r\n').encode('utf-8-sig'))
        return state, batch, entry, note

    def test_legacy_whole_session_evidence_advances_only_the_verified_range(self):
        state, batch, entry, note = self.legacy_log()
        initial = note.read_bytes()
        self.make_draft(batch, [entry], [])
        report = agent.archive(self.session, self.source, state, self.draft, self.logs, 12000, dry_run=True)
        self.assertEqual(report['unchanged'], [str(note.resolve())])
        self.assertFalse(agent.STATE.exists())
        result = agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(result['archived'], [])
        self.assertEqual(note.read_bytes(), initial)
        self.assertEqual(agent.load_state(self.session, self.source)['offset'], batch['end'])

    def test_legacy_coverage_requires_unique_unchanged_section_and_evidence_per_answer(self):
        state, batch, entry, note = self.legacy_log()
        original = note.read_bytes()
        for raw, draft in [
            (original, {k:v for k,v in entry.items() if k != 'covered_by'}),
            (original.replace(b'codex/session', b'codex/session2'), entry),
            (original.replace(b'sources:', b'notes:'), entry),
            (original + b'\n## Review\n', entry),
            (original.replace(b'12 files', b'13 files'), entry),
            (original, dict(entry, covered_by={'a1':['`B17`', '12 files']})),
            (original, dict(entry, covered_by={'a1':['`B17`', '2 files'], 'a2':['`B18`', '3 files']})),
            (original, dict(entry, covered_by={'a1':['`B17`', '12 files'], 'a2':['`B17`', '3 files']})),
            (original, dict(entry, covered_by={'a1':['`B17`', 'Run'], 'a2':['`B18`', '3 files']})),
            (original, dict(entry, reuse_existing=True)),
        ]:
            with self.subTest(raw=raw, draft=draft):
                note.write_bytes(raw)
                self.make_draft(batch, [draft], [])
                with self.assertRaisesRegex(ValueError, 'legacy|covered_by'):
                    agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
                self.assertEqual(note.read_bytes(), raw)
                self.assertFalse(agent.STATE.exists())

    def test_covered_reply_cannot_clear_a_different_turn_or_interrupted_work(self):
        state, batch, entry, note = self.legacy_log()
        for kind in ('unpaired', 'interrupted'):
            with self.subTest(kind=kind):
                changed = json.loads(json.dumps(batch))
                if kind == 'unpaired':
                    changed['messages'][0]['turn'] = 3
                else:
                    changed['messages'][1]['turn_status'] = 'interrupted'
                with self.assertRaisesRegex(ValueError, 'covered_by'):
                    agent.prepare_notes(changed, {'entries':[entry], 'ignored':[]}, self.logs)
                self.assertFalse(agent.STATE.exists())

    def test_dedup_matches_exact_session_and_id_only_in_provenance(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        original = ('# 记录\r\n正文提到 `a1`\r\n来源：Codex 会话 `session`，消息 `a10`（时间）。\r\n'
                    '来源：Codex 会话 `other`，消息 `a1`（时间）。\r\n').encode()
        note.write_bytes(original)
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertIn(b'new result', note.read_bytes())
        self.assertTrue(note.read_bytes().startswith(original))

    def test_exact_legacy_source_is_not_rewritten(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        original = '正文\r\n来源：Codex 聊天“旧”，聊天 `session`，最终回复 `a1`（时间）。\r\n'.encode()
        note.write_bytes(original)
        result = agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_bytes(), original)
        self.assertEqual(result['archived'], [])
        self.assertEqual(result['unchanged'], [str(note.resolve())])

    def test_legacy_inline_and_named_chat_refs_stay_scoped(self):
        text = ('- 研究结果。来源：Codex 会话 `session`，消息 `msg_a`（时间）。其他正文 `msg_x`\n'
                '来源：Codex 聊天“绘图” `session`，回复 `msg_b`、`msg_c`。\n'
                '来源：Codex 会话 `other`，消息 `msg_z`（时间）。')
        self.assertEqual(agent.recorded_ids(text, self.session), {'msg_a', 'msg_b', 'msg_c'})

    def test_confirmed_same_day_fact_gets_a_second_source_without_a_second_summary(self):
        self.source.write_bytes(turn(1, 'first report'))
        state, _ = self.prepare_one()
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        note = self.logs / '2026-12-02.md'
        note.write_bytes(note.read_bytes().replace(b'\n', b'\r\n') + b'\r\n## Manual\r\nkeep\r\n')
        self.session = 'second'
        self.source = self.source.with_name('second.jsonl')
        self.source.write_bytes(turn(2, 'confirmed earlier result'))
        state, batch = self.prepare_one(2)
        entry = {'date':'2026-12-02', 'title':'Task', 'body':'new result',
                 'sources':['a2'], 'reuse_existing':True}
        self.make_draft(batch, [entry], ['u2'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        result = note.read_bytes()
        self.assertEqual(result.count(b'## Task'), 1)
        self.assertEqual(result.count(b'new result'), 1)
        self.assertEqual(result.decode().count('> [!info]- 记录来源'), 1)
        self.assertEqual(result.decode().count('> 来源：Codex 会话'), 2)
        self.assertIn(b'`session`', result)
        self.assertIn(b'`second`', result)
        self.assertEqual(agent.recorded_ids(result.decode(), 'second'), {'a2'})
        self.assertTrue(result.endswith(b'\r\n## Manual\r\nkeep\r\n'))
        self.assertNotIn(b'\n', result.replace(b'\r\n', b''))
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_bytes(), result)

    def test_request_to_reuse_missing_changed_or_ambiguous_fact_fails_closed(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        entry = {'date':'2026-12-02', 'title':'Task', 'body':'new result',
                 'sources':['a1'], 'reuse_existing':True}
        self.make_draft(batch, [entry], ['u1'])
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        block = '\n## Task\n\nnew result\n\n来源：Codex 会话 `other`，消息 `a7`（时间）。\n'
        for original in ('', block.replace('new result', 'different model'), block * 2,
                         '\n## Task\n\nnew result\n\nmanually written\n'):
            with self.subTest(original=original):
                note.write_bytes(original.encode())
                with self.assertRaisesRegex(ValueError, 'reuse'):
                    agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
                self.assertEqual(note.read_bytes(), original.encode())
                self.assertFalse(agent.state_file(self.session, 'live').exists())

    def test_same_wording_alone_does_not_combine_independent_runs(self):
        self.source.write_bytes(turn(1, 'first run'))
        state, _ = self.prepare_one()
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.source.write_bytes(self.source.read_bytes() + turn(2, 'independent run'))
        state, _ = self.prepare_one(2)
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual((self.logs / '2026-12-02.md').read_bytes().count(b'## Task'), 2)

    def test_cross_window_step_keeps_each_source_with_its_own_fact(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        day = self.logs / '2026-12-02.md'
        for session, reuse in (('second-window', False), ('third-window', True)):
            state = agent.load_state(session, self.source)
            batch = agent.preview(session, self.source, state)
            step = dict(date='2026-12-02', title='Validation', body='Checked', append_to='Task',
                        sources=['a1'], reuse_existing=reuse)
            self.make_draft(batch, [step], ['u1'])
            agent.archive(session, self.source, state, self.draft, self.logs, 12000)
            agent.archive(session, self.source, state, self.draft, self.logs, 12000)
            tasks = agent.recorded_tasks(day.read_text(encoding='utf8'), session)
            self.assertEqual(tasks['a1'], '## Task\n### Validation\n\nChecked')
        text = day.read_text(encoding='utf8')
        self.assertEqual(text.count('### Validation'), 1)
        self.assertEqual(text.count('来源：Codex'), 3)
        self.assertEqual(agent.recorded_tasks(text, self.session)['a1'], '## Task\n\nnew result')

    def test_examples_comments_and_quotes_are_not_source_records(self):
        example = '来源：Codex 会话 `session`，消息 `a1`（时间）。'
        for text in (f'```md\n{example}\n```', f'~~~\n{example}\n~~~', f'<!--\n{example}\n-->',
                     f'%%\n{example}\n%%', f'%% {example} %%',
                     f'> [!info]- 普通引用\n> {example}', f'~~~\n> [!info]- 记录来源\n> {example}\n~~~',
                     f'> {example}', f'    {example}', f'---\nexample: {example}\n---\n# Note'):
            with self.subTest(text=text):
                self.assertEqual(agent.recorded_ids(text, 'session'), set())
        self.assertEqual(agent.recorded_ids(example, 'session'), {'a1'})
        second = example.replace('session', 'another').replace('a1', 'a2')
        self.assertEqual(agent.recorded_ids(example + ' ' + second, 'another'), {'a2'})

    def test_new_note_properties_and_collapsed_source_are_readable(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        text = (self.logs / '2026-12-02.md').read_text(encoding='utf-8')
        self.assertTrue(text.startswith('---\n'))
        self.assertIn('date: 2026-12-02\n', text)
        self.assertIn('project: "demo"\n', text)
        self.assertIn('  - "demo · 2026-12-02"\n', text)
        self.assertIn('# demo · 2026-12-02 科研日志', text)
        self.assertIn('tags:\n  - projects/log\n', text)
        self.assertIn('## Task\n\nnew result\n\n> [!info]- 记录来源\n> 来源：Codex 会话', text)
        self.assertEqual(agent.recorded_ids(text, 'session'), {'a1'})

    def test_reusing_a_legacy_entry_keeps_its_format_and_original_content(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        old = '# Old\n\n## Task\n\nnew result\n\n来源：Codex 会话 `other`，消息 `a7`（时间）。\n'
        note.write_bytes(old.encode())
        self.make_draft(batch, [{'date':'2026-12-02','title':'Task','body':'new result',
                                 'sources':['a1'],'reuse_existing':True}], ['u1'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        text = note.read_text(encoding='utf-8')
        self.assertTrue(text.startswith(old))
        self.assertNotIn('[!info]', text)
        self.assertEqual(agent.recorded_ids(text, 'session'), {'a1'})

    def test_reuse_cannot_put_provenance_inside_a_code_example(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        example = '```md\n## Task\n\nnew result\n\n来源：Codex 会话 `other`，消息 `a7`（时间）。\n```\n'
        note.write_bytes(example.encode())
        self.make_draft(batch, [{'date':'2026-12-02','title':'Task','body':'new result',
                                 'sources':['a1'],'reuse_existing':True}], ['u1'])
        with self.assertRaises(ValueError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_bytes(), example.encode())
        self.assertFalse(agent.state_file(self.session, 'live').exists())

    def test_unclosed_code_fence_does_not_swallow_the_next_record(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        note.write_bytes(b'# Note\n~~~text\n')
        with self.assertRaises(ValueError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_bytes(), b'# Note\n~~~text\n')
        self.assertFalse(agent.state_file(self.session, 'live').exists())

    def test_busy_archive_lock_leaves_notes_and_checkpoint_untouched(self):
        self.source.write_bytes(turn(1, 'first'))
        state, _ = self.prepare_one()
        with agent.archive_lock(), self.assertRaises(OSError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(self.logs.exists())
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)

    def test_external_edit_before_write_is_preserved(self):
        self.source.write_bytes(turn(1, 'first'))
        state, _ = self.prepare_one()
        note = self.logs / '2026-12-02.md'
        self.logs.mkdir(parents=True)
        original = agent.read_note
        def concurrent_edit(path):
            snapshot = original(path)
            if snapshot is None:
                path.write_bytes(b'user edit')
            return snapshot
        with patch.object(agent, 'read_note', side_effect=concurrent_edit):
            with self.assertRaisesRegex(ValueError, 'daily note changed'):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_bytes(), b'user edit')
        self.assertFalse(agent.state_file(self.session, 'live').exists())

    def test_partial_source_overlap_stops_instead_of_dropping_new_fact(self):
        self.source.write_bytes(turn(1, 'first'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        note.write_text('来源：Codex 会话 `session`，消息 `u1`（时间）。', encoding='utf-8')
        self.make_draft(batch, [{'date':'2026-12-02','title':'Combined','body':'done',
                                 'sources':['u1','a1']}], [])
        with self.assertRaisesRegex(ValueError, 'Partially overlapping'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.state_file(self.session, 'live').exists())

    def test_appends_do_not_invalidate_frozen_preview(self):
        first = turn(1, 'first')
        self.source.write_bytes(first)
        state, _ = self.prepare_one()
        self.source.write_bytes(first + turn(2, 'next'))
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        current = agent.load_state(self.session, self.source)
        self.assertEqual(current['offset'], len(first))
        self.assertEqual(agent.preview(self.session, self.source, current)['messages'][0]['id'], 'u2')

    def test_replay_must_match_the_task_that_owns_the_source(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        _, proposed, _ = agent.prepare_notes(batch, json.loads(self.draft.read_bytes()), self.logs)
        # An unrelated task can have the exact wording of the new draft.
        original = proposed[note.resolve()].replace(b'new result', b'earlier reading')
        original += b'\n## Task\n\nnew result\n\n'
        note.write_bytes(original)
        with self.assertRaisesRegex(ValueError, 'summary|content'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.STATE.exists())
        self.assertEqual(note.read_bytes(), original)

    def test_replay_changed_title_cannot_advance_a_multi_project_batch(self):
        self.source.write_bytes(turn(1, 'same result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        _, proposed, _ = agent.prepare_notes(batch, json.loads(self.draft.read_bytes()), self.logs)
        original = proposed[note.resolve()].replace(b'## Task', b'## Renamed')
        note.write_bytes(original)
        other = self.logs.parent.parent / 'other' / 'logs'
        task = json.loads(self.draft.read_bytes())['entries'][0]
        self.make_draft(batch, [dict(task, log_dir=str(other)), task], ['u1'])
        with self.assertRaisesRegex(ValueError, 'summary|content'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.STATE.exists())
        self.assertFalse(other.exists())
        self.assertEqual(note.read_bytes(), original)

    def test_removed_heading_or_conflicting_duplicate_cannot_hide_a_correction(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        _, proposed, _ = agent.prepare_notes(batch, json.loads(self.draft.read_bytes()), self.logs)
        original = proposed[note.resolve()]
        changed = original.replace(b'new result', b'previous reading')
        for content in (changed.replace(b'## Task', b''), changed + original[original.index(b'## Task'):]):
            note.write_bytes(content)
            with self.assertRaisesRegex(ValueError, 'summary|ambiguous'):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
            self.assertEqual(note.read_bytes(), content)
            self.assertFalse(agent.STATE.exists())

    def test_explicit_reuse_fills_only_missing_evidence_once(self):
        self.source.write_bytes(turn(1, 'same result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        _, proposed, _ = agent.prepare_notes(batch, json.loads(self.draft.read_bytes()), self.logs)
        note.write_bytes(proposed[note.resolve()].replace(b'\n', b'\r\n'))
        task = dict(json.loads(self.draft.read_bytes())['entries'][0], sources=['u1', 'a1'])
        self.make_draft(batch, [task], [])
        with self.assertRaisesRegex(ValueError, 'Partially overlapping.*u1'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.make_draft(batch, [dict(task, reuse_existing=True)], [])
        result = agent.archive(self.session, self.source, state, self.draft, self.logs, 12000,
                               dry_run=True)
        self.assertEqual(result['would_update'], [str(note.resolve())])
        self.assertNotIn(b'u1', note.read_bytes())
        self.assertFalse(agent.STATE.exists())
        for _ in range(2):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        content = note.read_bytes()
        for marker in (b'## Task', b'new result', b'`u1`', b'`a1`'):
            self.assertEqual(content.count(marker), 1)
        self.assertNotIn(b'\n', content.replace(b'\r\n', b''))

    def test_partial_reuse_cannot_move_an_id_to_another_task(self):
        self.source.write_bytes(turn(1, 'same result'))
        state, batch = self.prepare_one()
        self.logs.mkdir(parents=True)
        note = self.logs / '2026-12-02.md'
        first = '\n## Other\n\nold\n\n来源：Codex 会话 `session`，消息 `a1`（时间）。\n'
        second = '\n## Task\n\nnew result\n\n来源：Codex 会话 `other`，消息 `a2`（时间）。\n'
        note.write_text(first + second, encoding='utf-8')
        task = dict(json.loads(self.draft.read_bytes())['entries'][0], sources=['u1', 'a1'],
                    reuse_existing=True)
        self.make_draft(batch, [task], [])
        with self.assertRaisesRegex(ValueError, 'summary|content|different section'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual(note.read_text(encoding='utf-8'), first + second)
        self.assertFalse(agent.STATE.exists())

    def test_stale_writer_cannot_roll_back_progress(self):
        self.source.write_bytes(turn(1, 'first'))
        old, _ = self.prepare_one()
        old_draft = self.draft.read_bytes()
        agent.archive(self.session, self.source, old, self.draft, self.logs, 12000)
        self.source.write_bytes(self.source.read_bytes() + turn(2, 'next'))
        current, last = self.prepare_one(2)
        agent.archive(self.session, self.source, current, self.draft, self.logs, 12000)
        self.draft.write_bytes(old_draft)
        with self.assertRaisesRegex(ValueError, 'progress'):
            agent.archive(self.session, self.source, old, self.draft, self.logs, 12000)
        self.assertEqual(agent.load_state(self.session, self.source)['offset'], last['end'])

    def test_one_turn_budget_and_frozen_end_inside_a_turn(self):
        first = turn(1, 'first')
        self.source.write_bytes(first + turn(2, 'second'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state, max_turns=1)
        self.assertEqual(batch['end'], len(first))
        self.assertEqual(batch['turns'], 1)
        batch['end'] -= len(event('event_msg', type='task_complete'))
        batch['sha256'] = agent.digest_prefix(self.source, batch['end'])
        self.make_draft(batch, [], [])
        with self.assertRaisesRegex(ValueError, 'Preview changed'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)

    def test_backfill_stops_at_legacy_first_user_without_replaying_live(self):
        first = turn(1, 'earlier')
        start = event('event_msg', type='task_started')
        self.source.write_bytes(first + turn(2, 'live'))
        live = {'offset': len(first) + len(start), 'coverage_start': len(first) + len(start),
                'prefix_sha256': agent.digest_prefix(self.source, len(first) + len(start))}
        end = self.source.stat().st_size
        agent.commit(self.session, self.source, live, end, agent.digest_prefix(self.source, end))
        state = agent.load_state(self.session, self.source, track='backfill')
        batch = agent.preview(self.session, self.source, state, track='backfill')
        self.assertEqual(batch['end'], len(first))
        self.assertTrue(batch['backfill_complete'])
        self.assertEqual(batch['remaining_bytes'], 0)
        self.make_draft(batch, [{'date':'2026-12-02','title':'Earlier','body':'done','sources':['a1']}], ['u1'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000, 'backfill')
        state = agent.load_state(self.session, self.source, track='backfill')
        self.assertEqual(agent.preview(self.session, self.source, state, track='backfill')['messages'], [])

    def test_invalid_second_project_never_writes_first(self):
        self.source.write_bytes(turn(1, 'two projects'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        outside = self.source.parent / 'outside'
        self.make_draft(batch, [
            {'date': '2026-12-02', 'title': 'Repo', 'body': 'change', 'sources': ['a1']},
            {'date': '2026-12-02', 'title': 'Other', 'body': 'result', 'sources': ['a1'], 'log_dir': str(outside)},
        ], ['u1'])
        with self.assertRaisesRegex(ValueError, 'inside the projects directory'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(self.logs.exists())
        self.assertFalse(agent.STATE.exists())

    def test_same_source_cannot_be_ignored_and_archived(self):
        self.source.write_bytes(turn(1, 'content'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.make_draft(batch, [{'date': '2026-12-02', 'title': 'Task', 'body': 'content',
                                 'sources': ['u1', 'a1']}], ['u1'])
        with self.assertRaises(ValueError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(self.logs.exists())

    def test_same_source_cannot_repeat_within_one_daily_note(self):
        self.source.write_bytes(turn(1, 'two facts'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        self.make_draft(batch, [
            {'date': '2026-12-02', 'title': 'One', 'body': 'one', 'sources': ['a1']},
            {'date': '2026-12-02', 'title': 'Two', 'body': 'two', 'sources': ['a1']},
        ], ['u1'])
        with self.assertRaisesRegex(ValueError, 'repeated within'):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(self.logs.exists())

    def test_failed_single_write_must_retry_the_same_destination(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, _ = self.prepare_one()
        with patch.object(agent, 'commit', side_effect=OSError('interruption')):
            with self.assertRaises(OSError):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        other = self.logs.parent.parent / 'other' / 'logs'
        with self.assertRaisesRegex(ValueError, 'pending'):
            agent.archive(self.session, self.source, state, self.draft, other, 12000)
        self.assertFalse(other.exists())
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual((self.logs / '2026-12-02.md').read_bytes().count(b'## Task'), 1)
        self.assertFalse(agent.pending_file(self.session, 'live').exists())

    def test_pending_second_project_keeps_its_approved_summary_without_storing_text(self):
        self.source.write_bytes(turn(1, 'two tasks'))
        state, batch = self.prepare_one()
        other = self.logs.parent.parent / 'other' / 'logs'
        entries = json.loads(self.draft.read_bytes())['entries']
        entries.append(dict(entries[0], log_dir=str(other), body='private original'))
        self.make_draft(batch, entries, ['u1'])
        original = agent.atomic_write
        def fail_second(path, contents):
            if path.parent == other.resolve():
                raise OSError('interruption')
            original(path, contents)
        with patch.object(agent, 'atomic_write', side_effect=fail_second), self.assertRaises(OSError):
            agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        pending = agent.pending_file(self.session, 'live')
        self.assertNotIn(b'private original', pending.read_bytes())
        changed = [entries[0], dict(entries[1], body='unapproved change')]
        self.make_draft(batch, changed, ['u1'])
        for dry in (True, False):
            with self.assertRaisesRegex(ValueError, 'pending'):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000, dry_run=dry)
        self.assertFalse(other.exists())
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        self.make_draft(batch, list(reversed(entries)), ['u1'])
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertIn('private original', (other / '2026-12-02.md').read_text(encoding='utf8'))
        self.assertFalse(pending.exists())

    def test_existing_pending_manifest_without_a_summary_hash_is_recoverable(self):
        self.source.write_bytes(turn(1, 'new result'))
        state, batch = self.prepare_one()
        draft = json.loads(self.draft.read_bytes())
        _, _, plan = agent.prepare_notes(batch, draft, self.logs)
        plan.pop('tasks_sha256')
        pending = agent.pending_file(self.session, 'live')
        agent.save_json(pending, plan)
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(pending.exists())
        self.assertEqual(agent.load_state(self.session, self.source)['offset'], batch['end'])

    def test_failure_before_checkpoint_can_retry_all_project_logs(self):
        self.source.write_bytes(turn(1, 'two projects'))
        state = agent.load_state(self.session, self.source)
        batch = agent.preview(self.session, self.source, state)
        other = self.logs.parent.parent / 'material' / '日志'
        self.make_draft(batch, [
            {'date': '2026-12-02', 'title': 'Repo', 'body': 'change', 'sources': ['a1']},
            {'date': '2026-12-02', 'title': 'Material', 'body': 'result', 'sources': ['a1'], 'log_dir': str(other)},
        ], ['u1'])
        with patch.object(agent, 'commit', side_effect=OSError('checkpoint unavailable')):
            with self.assertRaisesRegex(OSError, 'checkpoint unavailable'):
                agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertFalse(agent.state_file(self.session, 'live').exists())
        agent.archive(self.session, self.source, state, self.draft, self.logs, 12000)
        self.assertEqual((self.logs / '2026-12-02.md').read_text(encoding='utf-8').count('## Repo'), 1)
        self.assertEqual((other / '2026-12-02.md').read_text(encoding='utf-8').count('## Material'), 1)


if __name__ == '__main__':
    unittest.main()
