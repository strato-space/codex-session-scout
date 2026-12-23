import gzip
import contextlib
import io
import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/codex-session-scout/scripts/codex-session-scout'
loader = importlib.machinery.SourceFileLoader('scout', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
scout = importlib.util.module_from_spec(spec)
loader.exec_module(scout)


def event(event_type, **kw):
    return {'type': 'event_msg', 'payload': {'type': event_type, **kw}}


def user(id, turn, text):
    return event('item_completed', turn_id=turn, item={'type': 'UserMessage', 'id': id,
                 'content': [{'type': 'text', 'text': text}, {'type': 'image'}]})


def final(turn, text):
    return {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
            'phase': 'final_answer', 'id': 'final-'+turn, 'content': [{'type': 'output_text', 'text': text}],
            'internal_chat_message_metadata_passthrough': {'turn_id': turn}}}


def tool_call(name, call_id, arguments, turn='turn-activity'):
    return {'type': 'response_item', 'payload': {
        'type': 'function_call', 'name': name, 'call_id': call_id,
        'arguments': json.dumps(arguments),
        'internal_chat_message_metadata_passthrough': {'turn_id': turn},
    }}


def tool_output(call_id, output, turn='turn-activity'):
    return {'type': 'response_item', 'payload': {
        'type': 'function_call_output', 'call_id': call_id, 'output': output,
        'internal_chat_message_metadata_passthrough': {'turn_id': turn},
    }}


def command_result(call_id, *, cwd=None, status=None, exit_code=None, command=None, turn='turn-activity'):
    item = {'type': 'CommandExecution', 'id': call_id}
    for key, value in {'cwd': cwd, 'status': status, 'exit_code': exit_code, 'command': command}.items():
        if value is not None:
            item[key] = value
    return {'type': 'response_item', 'payload': {
        **item, 'internal_chat_message_metadata_passthrough': {'turn_id': turn},
    }}


class TranscriptTests(unittest.TestCase):
    def test_compact_session_header_metadata_timezone_and_mode(self):
        header = {'id': 's1', 'path': Path('/tmp/log.jsonl'), 'cwd': 'file:///tmp/project',
                  'started_at': datetime.fromisoformat('2026-12-22T11:22:33+03:00'),
                  'start_time_source': 'session_meta', 'origin': 'archived', 'title': 'Build',
                  'repo': 'example/project', 'agent_type': 'executor'}
        rendered = scout.compact_transcript([], session_header=header)
        self.assertTrue(rendered.startswith('---SESSION\n'))
        self.assertIn('session-id=s1', rendered)
        self.assertIn('transcript-path=/tmp/log.jsonl', rendered)
        self.assertIn('session-cwd=' + (scout._local_path('file:///tmp/project') or ''), rendered)
        self.assertIn('session-started-at=2026-12-22T11:22:33+03:00', rendered)
        self.assertIn('source-origin=archived', rendered)
        self.assertEqual(scout.compact_transcript([], session_header=header, session_header_mode='none'), '')

    def test_compact_cwd_suppression_disabled_header_and_target_visibility(self):
        git = [{'line': 1, 'attempt': 'recorded', 'session_id': 's', 'session_cwd': '/repo',
                'invocation_cwd': 'file:///repo', 'command_cwd': '/repo', 'repo_root': '/repo',
                'command': 'git status', 'summary': True}]
        beads = [{'line': 2, 'session_cwd': '/repo', 'invocation_cwd': '/repo',
                  'command_cwd': '/repo', 'db': '/repo/.beads/beads.db', 'project_root': '/repo',
                  'operation': 'update', 'task_id': 'T-1', 'command': 'bd update T-1'}]
        rendered = scout.compact_transcript([], git_events=git, beads_events=beads,
                                             session_header={'id': 's', 'cwd': '/repo', 'path': '/tmp/s'},
                                             warnings=[])
        self.assertNotIn('invocation-cwd=', rendered)
        self.assertIn('repo-root=/repo', rendered)
        self.assertIn('store=/repo/.beads/beads.db', rendered)
        unheaded = scout.compact_transcript([], git_events=git, beads_events=beads,
                                             session_header_mode='none', warnings=[])
        self.assertEqual(unheaded.count('invocation-cwd=/repo'), 2)

    def test_session_header_missing_metadata_and_mtime_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'zero.jsonl'
            path.touch()
            header = scout.read_session_header(path, 'live')
            header['origin'] = 'live'
            rendered = scout.compact_transcript([], session_header=header)
        self.assertIn('session-started-at=', rendered)
        self.assertIn('start-time-basis=file-mtime-fallback', rendered)
        self.assertIn('session-cwd=unknown', rendered)
        self.assertIn('repo=unknown', rendered)
        self.assertIn('agent-type=unknown', rendered)

    def test_session_header_reads_compressed_session_meta(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'compressed.jsonl.gz'
            with gzip.open(path, 'wt') as stream:
                stream.write(json.dumps({'type': 'session_meta', 'timestamp': '2026-12-22T10:00:00Z',
                    'payload': {'id': 'gz-session', 'cwd': 'file:///tmp/cwd', 'timestamp': '2026-12-22T13:00:00+03:00',
                                'title': 'Compressed', 'agent_type': 'worker'}}) + '\n')
            header = scout.read_session_header(path, 'archived')
        self.assertEqual(header['id'], 'gz-session')
        self.assertEqual(header['started_at'].isoformat(), '2026-12-22T13:00:00+03:00')
        self.assertEqual(header['start_time_source'], 'session_meta')
        self.assertEqual(scout._local_path(header['cwd']), scout._local_path('file:///tmp/cwd'))

    def test_beads_summary_multiple_stores_actor_redaction_and_status_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / 'repo'; repo.mkdir(); (repo / '.beads').mkdir()
            db = root / 'other' / 'tasks.db'; db.parent.mkdir()
            path = root / 'session.jsonl'
            events = [
                tool_call('shell', 'c1', {'command': 'bd create --title "First task" --actor operator', 'cwd': str(repo)}),
                command_result('c1', cwd=str(repo), status='failed', command='bd create --title "First task" --actor operator'),
                tool_output('c1', {'status': 'failed', 'title': 'First task', 'created_by': 'operator'}),
                tool_call('shell', 'c2', {'command': f'bd --db {db} update T-2 --status closed --title Updated', 'cwd': str(repo)}),
                command_result('c2', cwd=str(repo), status='success', exit_code=2,
                               command=f'bd --db {db} update T-2 --status closed --title Updated'),
                tool_output('c2', {'status': 'success', 'changes': {'status': {'before': 'open', 'after': 'closed'}},
                                   'comment': 'token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'}),
                tool_call('shell', 'c3', {'command': 'bd comment add T-3 --text "ordinary comment body ' + ('x' * 400) + ' token=ghp_abcdefghijklmnopqrstuvwxyz0123456789"', 'cwd': str(repo)}),
                command_result('c3', cwd=str(repo), command='bd comment add T-3 --text "ordinary comment body ' + ('x' * 400) + ' token=ghp_abcdefghijklmnopqrstuvwxyz0123456789"'),
                tool_call('shell', 'c4', {'command': 'bd dep add T-3 T-4', 'cwd': str(repo)}),
                command_result('c4', cwd=str(repo), command='bd dep add T-3 T-4')]
            path.write_text(''.join(json.dumps(e) + '\n' for e in events))
            git, hosted, beads, warnings = scout._transcript_activity(path, 's', str(root / 'session-cwd'))
        self.assertEqual(len(beads), 4)
        self.assertEqual(beads[0]['operation'], 'create')
        self.assertEqual(beads[0]['actor'], 'operator')
        self.assertEqual(beads[0]['confirmation'], 'failed')
        self.assertIn('status=failed', scout.compact_transcript([], beads_events=[beads[0]]))
        self.assertEqual(Path(beads[0]['db']), (repo / '.beads' / 'beads.db').resolve())
        self.assertEqual(beads[2]['operation'], 'comment')
        self.assertEqual(beads[2]['task_id'], 'T-3')
        self.assertEqual(beads[2]['attempt'], 'recorded')
        self.assertEqual(beads[3]['operation'], 'dep-add')
        self.assertEqual(beads[3]['task_id'], 'T-3')
        self.assertEqual(Path(beads[1]['db']), db.resolve())
        self.assertTrue(beads[1]['result_conflict'])
        for mode in ('none', 'summary', 'full'):
            rendered_mode = scout.compact_transcript([], beads_events=[beads[2]], comment_text=mode, warnings=[])
            self.assertNotIn('ghp_abcdefghijklmnopqrstuvwxyz0123456789', rendered_mode)
            if mode == 'none':
                self.assertNotIn('ordinary comment body', rendered_mode)
            else:
                self.assertIn('ordinary comment body', rendered_mode)
            self.assertIn('comment text omitted', rendered_mode)
            if mode == 'summary':
                comment_line = next(line for line in rendered_mode.splitlines() if line.startswith('  comment: '))
                self.assertLessEqual(len(comment_line[len('  comment: '):]), 280)
            elif mode == 'full':
                comment_line = next(line for line in rendered_mode.splitlines() if line.startswith('  comment: '))
                self.assertGreater(len(comment_line), 280)
        rendered = scout.compact_transcript([], beads_events=beads, comment_text='full', warnings=warnings)
        self.assertIn('---BEADS-COMMANDS', rendered)
        self.assertIn('result_conflict=true', rendered)
        self.assertIn('beads-actor=operator', rendered)
        self.assertNotIn('ghp_abcdefghijklmnopqrstuvwxyz0123456789', rendered)
        self.assertIn('requested-by=unknown', rendered)

    def test_supported_beads_comment_forms_hide_preview_and_redact_full(self):
        forms = [
            ['bd', 'comment', 'T-3', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
            ['bd', 'comments', 'add', 'T-3', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
            ['bd', 'comment', 'add', 'T-3', '--text', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
            ['bd', 'comment', '--author', 'alice', 'T-3', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
            ['bd', 'comment', '-a', 'alice', 'T-3', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
            ['bd', '--actor', 'operator', 'comment', 'T-3', 'ordinary private body token=ghp_abcdefghijklmnopqrstuvwxyz0123456789'],
        ]
        for argv in forms:
            with self.subTest(argv=argv[:4]):
                event = scout._beads_cli_activity(argv)
                self.assertEqual(event['task_id'], 'T-3')
                self.assertIn('ordinary private body', event['comment'])
                safe = scout._beads_safe_command(argv, event['comment'])
                self.assertNotIn('ordinary private body', safe)
                self.assertNotIn('ghp_abcdefghijklmnopqrstuvwxyz0123456789', safe)
                rendered = scout.compact_transcript([], beads_events=[{
                    'line': 1, 'operation': event['operation'], 'task_id': event['task_id'],
                    'attempt': 'recorded', 'confirmation': 'unknown', 'command': safe,
                    'comment': event['comment'],
                }], comment_text='none')
                self.assertNotIn('ordinary private body', rendered)
                for mode in ('summary', 'full'):
                    rendered = scout.compact_transcript([], beads_events=[{
                        'line': 1, 'operation': event['operation'], 'task_id': event['task_id'],
                        'attempt': 'recorded', 'confirmation': 'unknown', 'command': safe,
                        'comment': event['comment'],
                    }], comment_text=mode)
                    self.assertIn('ordinary private body', rendered)
                    self.assertNotIn('ghp_abcdefghijklmnopqrstuvwxyz0123456789', rendered)
        self.assertEqual(scout._beads_cli_activity(['bd', 'comments', 'list', 'T-3'])['mutating'], False)
        plain_comments = scout._beads_cli_activity(['bd', 'comments', 'T-3'])
        self.assertEqual(plain_comments['operation'], 'comments-read')
        self.assertEqual(plain_comments['task_id'], 'T-3')

    def test_beads_none_observed_unknown_coverage_and_cli_toggles(self):
        self.assertEqual(scout.build_parser().parse_args(['transcript', 's']).beads_commands, 'summary')
        self.assertEqual(scout.build_parser().parse_args(['transcript', 's', '--beads-commands', 'all']).beads_commands, 'all')
        rendered = scout.compact_transcript([], beads_events=[])
        self.assertIn('none observed', rendered)
        self.assertIn('does not confirm Beads was not used', rendered)
        rendered = scout.compact_transcript([], beads_events=[], beads_usage_unknown=True)
        self.assertIn('usage=unknown', rendered)

    def test_beads_none_toggle_suppresses_unknown_coverage_block(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'opaque.jsonl'
            path.write_text('{malformed event\n' + json.dumps({'type': 'response_item', 'payload': {
                'type': 'message', 'role': 'assistant', 'content': [{'type': 'encrypted_content', 'data': 'opaque'}]}}) + '\n')
            git, hosted, beads, warnings = scout._transcript_activity(path, 's', None)
        self.assertTrue(any('Beads usage unknown' in warning for warning in warnings))
        self.assertTrue(any('opaque' in warning and 'unclassified' in warning for warning in warnings))
        structured = scout.structured_transcript_records([], session_header={'id': 's', 'path': path},
            beads_events=beads, coverage_warnings=warnings)
        self.assertTrue(any(row.get('record_kind') == 'coverage_warning' and row.get('activity_family') == 'beads'
                            for row in structured))
        hidden = scout.compact_transcript([], beads_events=None, beads_usage_unknown=True, session_header_mode='none')
        self.assertNotIn('---BEADS-COMMANDS', hidden)
        self.assertNotIn('usage=unknown', hidden)

    def test_unclassified_bd_command_marks_coverage_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'unclassified.jsonl'
            cmd = 'bd unsupported-write T-9'
            path.write_text(''.join(json.dumps(value) + '\n' for value in [
                tool_call('shell', 'unknown-bd', {'command': cmd, 'cwd': d}),
                command_result('unknown-bd', cwd=d, command=cmd),
            ]))
            git, hosted, beads, warnings = scout._transcript_activity(path, 's', None)
        self.assertEqual(beads, [])
        self.assertTrue(any('Unclassified Beads command' in warning for warning in warnings))
        rendered = scout.compact_transcript([], beads_events=beads,
            beads_usage_unknown=any('Beads usage unknown' in warning for warning in warnings), warnings=warnings)
        self.assertIn('usage=unknown', rendered)
        self.assertNotIn('none observed', rendered)
        structured = scout.structured_transcript_records([], session_header={'id': 's', 'path': path},
            beads_events=beads, coverage_warnings=warnings)
        self.assertTrue(any(row.get('record_kind') == 'coverage_warning' and row.get('activity_family') == 'beads'
                            and 'unclassified' in row.get('warning', '').casefold() for row in structured))

    def test_json_and_jsonl_append_full_activity_cwd_despite_compact_header_suppression(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'structured.jsonl'
            repo = Path(d) / 'repo'; repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            events = [
                {'type': 'session_meta', 'payload': {'id': 'structured', 'cwd': str(repo)}},
                user('u', 't', 'hello'),
                tool_call('exec_command', 'g1', {'cmd': f'git -C {repo} status', 'cwd': f'file://{repo}'}),
                command_result('g1', cwd=f'file://{repo}', command=f'git -C {repo} status'),
                tool_call('shell', 'b1', {'command': 'bd --db /store/tasks.db update T-1', 'cwd': str(repo)}),
                command_result('b1', cwd=str(repo), command='bd --db /store/tasks.db update T-1'),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'structured', '--format', 'json',
                        '--session-header', 'none', '--git-commands', 'all', '--beads-commands', 'all'])
                    self.assertEqual(args.func(args), 0)
            rows = json.loads(output.getvalue())
            self.assertEqual(rows[0]['id'], 'u')
            self.assertNotIn('record_kind', rows[0])
            git_row = next(row for row in rows if row.get('record_kind') == 'activity_event' and row['activity_family'] == 'git')
            beads_row = next(row for row in rows if row.get('record_kind') == 'activity_event' and row['activity_family'] == 'beads')
            self.assertEqual(git_row['session_cwd'], str(repo.resolve()))
            self.assertEqual(git_row['invocation_cwd'], scout._local_path(f'file://{repo}'))
            self.assertEqual(git_row['effective_cwd'], None)
            self.assertEqual(git_row['repo_root'], str(repo.resolve()))
            self.assertEqual(beads_row['session_cwd'], str(repo.resolve()))
            self.assertEqual(beads_row['invocation_cwd'], str(repo.resolve()))
            self.assertEqual(beads_row['db'], '/store/tasks.db')

            output = io.StringIO()
            with mock.patch.object(scout, 'find_session_by_id', return_value=path), contextlib.redirect_stdout(output):
                args = scout.build_parser().parse_args(['transcript', 'structured', '--format', 'jsonl',
                    '--session-header', 'none', '--git-commands', 'all', '--beads-commands', 'all'])
                self.assertEqual(args.func(args), 0)
            jsonl_rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(jsonl_rows[0]['id'], 'u')
            self.assertEqual([row['activity_family'] for row in jsonl_rows if row.get('record_kind') == 'activity_event'], ['git', 'beads'])
            self.assertEqual(next(row for row in jsonl_rows if row.get('activity_family') == 'beads')['invocation_cwd'], str(repo.resolve()))

    def test_structured_no_message_session_gets_context_and_beads_toggle_suppresses_rows(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'no-message.jsonl'
            path.write_text(''.join(json.dumps(value) + '\n' for value in [
                {'type': 'session_meta', 'payload': {'id': 'empty', 'cwd': '/session/empty'}},
                tool_call('shell', 'b1', {'command': 'bd update T-1', 'cwd': '/session/empty'}),
                command_result('b1', cwd='/session/empty', command='bd update T-1'),
            ]))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path), contextlib.redirect_stdout(io.StringIO()) as output:
                args = scout.build_parser().parse_args(['transcript', 'empty', '--format', 'json', '--beads-commands', 'none'])
                self.assertEqual(args.func(args), 0)
            rows = json.loads(output.getvalue())
        self.assertEqual(rows[0]['record_kind'], 'session_context')
        self.assertEqual(rows[0]['session_cwd'], '/session/empty')
        self.assertFalse(any(row.get('activity_family') == 'beads' for row in rows))

    def run_events(self, events, suffix='.jsonl'):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ('test' + suffix)
            data = ''.join(e if isinstance(e, str) else json.dumps(e) + '\n' for e in events)
            if suffix.endswith('.gz'):
                with gzip.open(path, 'wt') as f: f.write(data)
            else:
                path.write_text(data)
            return scout.transcript(path)

    def test_turns_steering_duplicates_and_interruption(self):
        events = [event('task_started', turn_id='a'), user('u1', 'a', 'first'),
                  {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'phase': 'commentary', 'content': [{'text': 'ignore'}]}},
                  user('u2', 'a', 'steering'), final('a', 'shared'), event('task_complete', turn_id='a'),
                  event('task_started', turn_id='b'), user('u3', 'b', 'next'), final('b', 'done'), event('task_complete', turn_id='b'),
                  event('task_started', turn_id='c'), user('u4', 'c', 'unfinished'), event('turn_aborted', turn_id='c'),
                  event('task_started', turn_id='d'), user('u5', 'd', 'no final')]
        records, errors = self.run_events(events)
        self.assertEqual(errors, 0)
        self.assertEqual([r['association'] for r in records], ['ambiguous_shared_turn', 'ambiguous_shared_turn', 'matched', 'interrupted', 'no_final'])
        self.assertEqual(records[0]['final_answers'][0]['text'], 'shared')
        self.assertEqual(records[2]['final_answers'][0]['text'], 'done')

    def test_duplicate_response_and_ambient_ignored(self):
        metadata = {'turn_id': 't', 'content_item_metadata': [{'provenance': {'type': 'user'}}]}
        response = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'id': 'response',
                    'content': [{'text': 'same'}], 'internal_chat_message_metadata_passthrough': metadata}}
        ambient = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [{'text': 'ambient'}]}}
        records, _ = self.run_events([event('task_started', turn_id='t'), ambient, response, user('item', 't', 'same'), final('t', 'ok')])
        self.assertEqual([(x['id'], x['text']) for x in records], [('item', 'same')])

    def test_legacy_malformed_gzip_and_completion_fallback(self):
        records, errors = self.run_events([event('task_started', turn_id='x'), '{bad\n', event('user_message', message='hello'),
                                           event('task_complete', turn_id='x', last_agent_message='ok')], '.jsonl.gz')
        self.assertEqual(errors, 1)
        self.assertEqual(records[0]['id'], 'line:3')
        self.assertEqual(records[0]['final_answers'][0]['text'], 'ok')
        self.assertEqual(records[0]['association'], 'matched')

    @unittest.skipUnless(shutil.which('zstd'), 'zstd not installed')
    def test_zstd_and_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'test.jsonl.zst'
            data = (json.dumps(user('u', 't', 'hello')) + '\n' + json.dumps(final('t', 'ok')) + '\n').encode()
            path.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=data, capture_output=True, check=True).stdout)
            self.assertEqual(scout.transcript(path)[0][0]['association'], 'matched')
            path.write_bytes(b'not a zstd stream')
            with self.assertRaises(OSError):
                scout.transcript(path)

    def test_no_turn_is_never_matched(self):
        records, _ = self.run_events([event('user_message', message='hello')])
        self.assertEqual(records[0]['association'], 'unknown_turn')

    def test_cli_select_and_missing_id(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'events.jsonl'
            path.write_text(''.join(json.dumps(x) + '\n' for x in [user('u', 't', 'hi'), final('t', 'ok')]))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--message', 'u', '--format', 'json'])
                    self.assertEqual(args.func(args), 0)
                    self.assertEqual(json.loads(out.getvalue())[0]['final_answers'][0]['text'], 'ok')
                    args = scout.build_parser().parse_args(['transcript', 'session', '--message', 'missing'])
                    self.assertEqual(args.func(args), 2)
                    self.assertIn('not found', err.getvalue())

    def test_compact_renders_pairs_and_marks_unproven_associations(self):
        events = [event('task_started', turn_id='shared'), user('u1', 'shared', 'first request'),
                  user('u2', 'shared', 'follow-up'), final('shared', 'shared response'),
                  event('task_started', turn_id='matched'), user('u3', 'matched', 'matched request'),
                  final('matched', 'final response'), event('task_complete', turn_id='matched'),
                  event('task_started', turn_id='interrupted'), user('u4', 'interrupted', 'interrupted request'),
                  event('turn_aborted', turn_id='interrupted'), event('task_started', turn_id='unfinished'),
                  user('u5', 'unfinished', 'unfinished request'),
                  event('task_complete', turn_id='unfinished', last_agent_message=''),
                  event('user_message', message='unknown request')]
        records, _ = self.run_events(events)
        rendered = scout.compact_transcript(records)

        self.assertIn('---USER [u3; matched]\nmatched request\n\n---AGENT\nfinal response', rendered)
        self.assertIn('---AGENT [ambiguous_shared_turn; candidate 1/1, not attributed to this request]', rendered)
        self.assertIn('---AGENT [interrupted; no final answer recorded]', rendered)
        self.assertIn('---AGENT [no_final; no final answer recorded]', rendered)
        self.assertIn('---AGENT [unknown_turn; cannot link a final answer]', rendered)

    def test_compact_cli_preserves_complete_answer_without_selection(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'events.jsonl'
            path.write_text(''.join(json.dumps(x) + '\n' for x in [
                user('u', 't', 'hello'),
                {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': 'tool secret'}},
                final('t', 'The complete response.\nSecond line, preserved exactly.'),
            ]))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--format', 'compact'])
                    self.assertEqual(args.func(args), 0)
                rendered = out.getvalue()
                self.assertIn(
                    '---USER [u; matched]\nhello\n\n---AGENT\nThe complete response.\nSecond line, preserved exactly.',
                    rendered,
                )
                self.assertNotIn('tool secret', rendered)
                self.assertEqual(err.getvalue(), '')

                # Existing JSONL overview still omits final answers until messages are selected.
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'session'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('---USER [u; matched]', out.getvalue())
                self.assertIn('---AGENT\nThe complete response.', out.getvalue())
                self.assertNotIn('tool secret', out.getvalue())

                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--format', 'jsonl'])
                    self.assertEqual(args.func(args), 0)
                legacy = json.loads(out.getvalue())
                self.assertNotIn('final_answers', legacy)
                self.assertEqual(legacy['text'], 'hello')

    def test_multiple_finals_are_ambiguous(self):
        records, _ = self.run_events([user('u', 't', 'hello'), final('t', 'a'), final('t', 'b')])
        self.assertEqual(records[0]['association'], 'ambiguous_shared_turn')

    def test_batch_compact_order_duplicate_and_title_sanitization(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for ident, text in [('synthetic-a', 'alpha'), ('synthetic-b', 'beta')]:
                path = Path(d) / f'{ident}.jsonl'
                path.write_text(json.dumps(user(f'msg-{ident}', 't', text)) + '\n')
                paths[ident] = path
            titles = {'synthetic-a': 'first\nsecond\x01 title'}
            with mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: paths.get(ident)), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={k: {'thread_name': v} for k, v in titles.items()}):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-a', 'synthetic-b', 'synthetic-a'])
                    self.assertEqual(args.func(args), 0)
                rendered = out.getvalue()
                self.assertEqual(rendered.count('=== first second title ==='), 2)
                self.assertEqual(rendered.count('=== (untitled session) ==='), 1)
                self.assertEqual(rendered.count('Session ID: synthetic-a'), 2)
                self.assertIn('Desktop: codex://threads/synthetic-b', rendered)
                self.assertLess(rendered.index('Session ID: synthetic-a'), rendered.index('Session ID: synthetic-b'))
                self.assertLess(rendered.index('Session ID: synthetic-b'), rendered.rindex('Session ID: synthetic-a'))
                self.assertNotIn('\x01', rendered)
                self.assertEqual(err.getvalue(), '')

    def test_batch_failures_keep_later_results_and_hide_details(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d) / 'good.jsonl'
            good.write_text(json.dumps(user('good-message', 't', 'synthetic text')) + '\n')
            paths = {'good': good, 'bad': Path(d) / 'private-path.jsonl'}
            paths['bad'].write_text('unreadable')
            original_transcript = scout.transcript
            def read_transcript(path):
                if path == paths['bad']:
                    raise OSError('synthetic exception detail')
                return original_transcript(path)
            with mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: None if ident == 'missing' else paths.get(ident)), \
                 mock.patch.object(scout, 'transcript', side_effect=read_transcript):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'missing', 'bad', 'good'])
                    self.assertEqual(args.func(args), 1)
                rendered = out.getvalue()
                self.assertIn('Result: missing', rendered)
                self.assertIn('Result: unreadable', rendered)
                self.assertIn('Result: ok', rendered)
                self.assertNotIn(str(paths['bad']), rendered)
                self.assertNotIn('synthetic exception detail', rendered)
                self.assertIn('synthetic text', rendered)

    def test_batch_rejects_structured_formats_and_message_mismatch_has_no_body(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'good.jsonl'
            path.write_text(json.dumps(user('present', 't', 'selected text')) + '\n')
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                for fmt in ('json', 'jsonl'):
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        args = scout.build_parser().parse_args(['transcript', 'a', 'b', '--format', fmt])
                        self.assertEqual(args.func(args), 2)
                    self.assertEqual(out.getvalue(), '')
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'a', 'b', '--message', 'absent'])
                    self.assertEqual(args.func(args), 1)
                sections = out.getvalue().split('=== ')
                self.assertIn('Result: message-not-found', sections[1])
                self.assertNotIn('selected text', sections[1])

    def test_batch_rejects_non_printable_ids_without_output_injection(self):
        malicious_id = 'synthetic-line\nINJECTED\x1b[31mANSI\x1b[0m'
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = scout.build_parser().parse_args(['transcript', 'synthetic-safe', malicious_id])
            self.assertEqual(args.func(args), 2)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(err.getvalue(), 'transcript: batch session IDs must contain only printable characters\n')
        self.assertNotIn('INJECTED', err.getvalue())
        self.assertNotIn('\x1b', err.getvalue())

    def test_batch_skips_malformed_index_metadata_rows(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            sessions = home / 'sessions'
            sessions.mkdir()
            paths = {}
            for ident, body in [('synthetic-untitled', 'synthetic untitled body'),
                                ('synthetic-later-title', 'synthetic titled body'),
                                ('synthetic-no-index', 'synthetic no-index body')]:
                path = sessions / f'{ident}.jsonl'
                path.write_text(json.dumps(user(f'message-{ident}', f'turn-{ident}', body)) + '\n')
                paths[ident] = path

            index = home / 'session_index.jsonl'
            index.write_text(
                '{bad json\n[]\n'
                + json.dumps({'id': 'synthetic-untitled', 'thread_name': ''}) + '\n'
                + json.dumps({'id': 'synthetic-later-title', 'thread_name': 'Recovered synthetic title'}) + '\n'
            )
            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', sessions)]), \
                 mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: paths.get(ident)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args([
                        'transcript', 'synthetic-untitled', 'synthetic-later-title', 'synthetic-no-index',
                    ])
                    self.assertEqual(args.func(args), 0)
                rendered = out.getvalue()
                self.assertIn('=== (untitled session) ===\nSession ID: synthetic-untitled', rendered)
                self.assertIn('=== (untitled session) ===\nSession ID: synthetic-no-index', rendered)
                self.assertIn('=== Recovered synthetic title ===\nSession ID: synthetic-later-title', rendered)
                self.assertEqual(rendered.count('Result: ok'), 3)
                self.assertIn('synthetic untitled body', rendered)
                self.assertIn('synthetic titled body', rendered)
                self.assertIn('synthetic no-index body', rendered)

    def test_explicit_compact_and_repeated_message_selections_are_per_session(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for ident, prefix in [('synthetic-one', 'one'), ('synthetic-two', 'two')]:
                path = Path(d) / f'{ident}.jsonl'
                path.write_text(''.join(json.dumps(user(f'selected-{n}', f't-{n}', f'{prefix} text {n}')) + '\n'
                                    for n in (1, 2)))
                paths[ident] = path
            with mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: paths[ident]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args([
                        'transcript', 'synthetic-one', 'synthetic-two', '--format', 'compact',
                        '--message', 'selected-2', '--message', 'selected-1',
                    ])
                    self.assertEqual(args.func(args), 0)
                rendered = out.getvalue()
                self.assertIn('Session ID: synthetic-one\nDesktop: codex://threads/synthetic-one\nResult: ok', rendered)
                self.assertIn('Session ID: synthetic-two\nDesktop: codex://threads/synthetic-two\nResult: ok', rendered)
                self.assertIn('one text 1', rendered)
                self.assertIn('one text 2', rendered)
                self.assertIn('two text 1', rendered)
                self.assertIn('two text 2', rendered)

    def test_batch_mixed_message_match_suppresses_entire_affected_section(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for ident, message_ids in [('synthetic-complete', ['shared-a', 'shared-b']),
                                       ('synthetic-partial', ['shared-a'])]:
                path = Path(d) / f'{ident}.jsonl'
                path.write_text(''.join(json.dumps(user(message_id, f't-{message_id}', f'text-{message_id}')) + '\n'
                                    for message_id in message_ids))
                paths[ident] = path
            with mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: paths[ident]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args([
                        'transcript', 'synthetic-complete', 'synthetic-partial',
                        '--message', 'shared-a', '--message', 'shared-b',
                    ])
                    self.assertEqual(args.func(args), 1)
                sections = out.getvalue().split('=== ')
                good_section = next(section for section in sections if section.startswith('(untitled session)') and 'synthetic-complete' in section)
                failed_section = next(section for section in sections if section.startswith('(untitled session)') and 'synthetic-partial' in section)
                self.assertIn('Result: ok', good_section)
                self.assertIn('text-shared-a', good_section)
                self.assertIn('text-shared-b', good_section)
                self.assertIn('Result: message-not-found', failed_section)
                self.assertNotIn('text-shared-a', failed_section)
                self.assertIn('Session ID: synthetic-partial\nDesktop: codex://threads/synthetic-partial\nResult: message-not-found', failed_section)

    def test_batch_malformed_transcript_line_warns_but_remains_successful(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-malformed.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic body')) + '\n{bad json\n')
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-id', 'synthetic-id-2'])
                    # The second supplied ID also resolves to the same synthetic readable fixture.
                    self.assertEqual(args.func(args), 0)
                self.assertEqual(out.getvalue().count('Result: ok'), 2)
                self.assertIn('Session ID: synthetic-id\nDesktop: codex://threads/synthetic-id\nResult: ok', out.getvalue())
                self.assertIn('Warning: skipped 1 malformed event(s) in synthetic-id.', err.getvalue())
                self.assertIn('Warning: skipped 1 malformed event(s) in synthetic-id-2.', err.getvalue())

    def test_batch_resolver_io_failure_does_not_stop_later_ids(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic valid body')) + '\n')
            def resolve(source, ident):
                if ident == 'synthetic-broken':
                    raise OSError('synthetic resolver detail')
                return path
            with mock.patch.object(scout, 'find_session_by_id', side_effect=resolve):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-broken', 'synthetic-valid'])
                    self.assertEqual(args.func(args), 1)
                rendered = out.getvalue()
                self.assertIn('Session ID: synthetic-broken\nDesktop: codex://threads/synthetic-broken\nResult: unreadable', rendered)
                self.assertIn('Session ID: synthetic-valid\nDesktop: codex://threads/synthetic-valid\nResult: ok', rendered)
                self.assertIn('synthetic valid body', rendered)
                self.assertNotIn('synthetic resolver detail', rendered)
                self.assertIn('transcript-path=' + str(path), rendered)

    def test_batch_resolver_runtime_failure_does_not_stop_later_ids(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic valid body')) + '\n')
            def resolve(source, ident):
                if ident == 'synthetic-broken':
                    raise RuntimeError('synthetic resolver detail')
                return path
            with mock.patch.object(scout, 'find_session_by_id', side_effect=resolve):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-broken', 'synthetic-valid'])
                    self.assertEqual(args.func(args), 1)
                rendered = out.getvalue()
                self.assertIn('Session ID: synthetic-broken\nDesktop: codex://threads/synthetic-broken\nResult: unreadable', rendered)
                self.assertIn('Session ID: synthetic-valid\nDesktop: codex://threads/synthetic-valid\nResult: ok', rendered)
                self.assertIn('synthetic valid body', rendered)
                self.assertNotIn('synthetic resolver detail', rendered)

    def test_batch_structurally_malformed_json_event_does_not_stop_later_ids(self):
        with tempfile.TemporaryDirectory() as d:
            malformed = Path(d) / 'synthetic-malformed.jsonl'
            valid = Path(d) / 'synthetic-valid.jsonl'
            malformed.write_text(json.dumps({
                'type': 'response_item',
                'payload': {'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
                            'id': 'synthetic-final', 'turn_id': ['synthetic'], 'content': []},
            }) + '\n')
            valid.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic valid body')) + '\n')
            paths = {'synthetic-malformed': malformed, 'synthetic-valid': valid}
            with mock.patch.object(scout, 'find_session_by_id', side_effect=lambda source, ident: paths[ident]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-malformed', 'synthetic-valid'])
                    self.assertEqual(args.func(args), 1)
                rendered = out.getvalue()
                self.assertIn('Session ID: synthetic-malformed\nDesktop: codex://threads/synthetic-malformed\nResult: unreadable', rendered)
                self.assertIn('Session ID: synthetic-valid\nDesktop: codex://threads/synthetic-valid\nResult: ok', rendered)
                self.assertIn('synthetic valid body', rendered)

    def test_batch_index_io_failure_uses_untitled_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic body')) + '\n')
            with mock.patch.object(scout, 'load_session_index_entries', side_effect=OSError('synthetic index detail')), \
                 mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-valid', 'synthetic-valid-2'])
                    self.assertEqual(args.func(args), 0)
                self.assertEqual(out.getvalue().count('=== (untitled session) ==='), 2)
                self.assertEqual(out.getvalue().count('Result: ok'), 2)
                self.assertNotIn('synthetic index detail', out.getvalue())
                self.assertNotIn('synthetic index detail', err.getvalue())

    def test_batch_unreadable_real_index_warns_without_leaking_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            sessions = home / 'sessions'
            sessions.mkdir()
            path = sessions / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic body')) + '\n')
            # A directory at the index path exists but cannot be opened as a JSONL file.
            (home / 'session_index.jsonl').mkdir()
            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', sessions)]), \
                 mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-valid', 'synthetic-valid-2'])
                    self.assertEqual(args.func(args), 0)
                rendered, warning = out.getvalue(), err.getvalue()
                self.assertIn('=== (untitled session) ===', rendered)
                self.assertIn('Result: ok', rendered)
                self.assertIn('synthetic body', rendered)
                self.assertEqual(
                    warning,
                    'Warning: session title metadata unavailable; using untitled titles.\n',
                )
                for private in (d, 'IsADirectoryError', 'synthetic-valid', 'synthetic-message', 'synthetic body'):
                    self.assertNotIn(private, warning)
                self.assertIn('transcript-path=' + str(path), rendered)

    def test_batch_runtime_error_loading_optional_index_keeps_valid_output(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic body')) + '\n')
            with mock.patch.object(scout, 'load_session_index_entries', side_effect=RuntimeError('synthetic index failure')), \
                 mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out = io.StringIO()
                err = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-valid', 'synthetic-valid-2'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('=== (untitled session) ===', out.getvalue())
                self.assertIn('Result: ok', out.getvalue())
                self.assertIn('synthetic body', out.getvalue())
                self.assertIn('Warning: session title metadata unavailable; using untitled titles.', err.getvalue())
                self.assertNotIn('synthetic index failure', err.getvalue())
                self.assertNotIn('synthetic-valid', err.getvalue())
                self.assertNotIn('synthetic body', err.getvalue())

    def test_batch_unexpected_index_error_warns_without_leaking_detail(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'synthetic-valid.jsonl'
            path.write_text(json.dumps(user('synthetic-message', 'synthetic-turn', 'synthetic body')) + '\n')
            with mock.patch.object(scout, 'load_session_index_entries', side_effect=ValueError('synthetic private detail')), \
                 mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'synthetic-valid', 'synthetic-valid-2'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('=== (untitled session) ===', out.getvalue())
                self.assertIn('Result: ok', out.getvalue())
                self.assertIn('synthetic body', out.getvalue())
                self.assertIn('Warning: session title metadata unavailable; using untitled titles.', err.getvalue())
                self.assertNotIn('synthetic private detail', err.getvalue())

    def test_transcript_help_describes_batch_sections_and_results(self):
        help_text = ' '.join(scout.build_parser()._subparsers._group_actions[0].choices['transcript'].format_help().split())
        for expected in ('ordered compact sections', 'exit nonzero', 'full session ID',
                         'defaults to compact', '--compact', '--git-commands',
                         '--repository-activity', '--comment-text',
                         'codex://threads/<session-', 'Desktop link', 'per ID',
                         'local paths may be scanned to resolve them',
                         'Rootness/independence is a caller precondition',
                         'does not automatically enumerate IDs or traverse/merge a session tree',
                         'Batch IDs containing non-printable characters are rejected with a usage error'):
            self.assertIn(expected, help_text)

    def test_compact_defaults_to_activity_blocks_and_preserves_machine_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            root_a = Path(directory) / 'repo-a'
            root_b = Path(directory) / 'repo-b'
            root_a.mkdir(); root_b.mkdir()
            subprocess.run(['git', 'init', '-q', str(root_a)], check=True)
            subprocess.run(['git', 'init', '-q', str(root_b)], check=True)
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': str(root_a)}},
                user('request', 'turn-activity', 'please inspect'), final('turn-activity', 'done'),
                tool_call('exec_command', 'call-root-a', {'cmd': f'git -C {root_a} commit --allow-empty -m other-repo', 'cwd': str(root_b)}),
                command_result('call-root-a', cwd=f'file://{root_b}', status='completed', exit_code=0),
                tool_call('exec_command', 'call-read', {'cmd': f'git -C {root_b} status --short', 'cwd': str(root_a)}),
                command_result('call-read', cwd=f'file://{root_a}', status='completed', exit_code=0),
                tool_call('exec_command', 'call-write', {'cmd': f'git -C {root_b} commit --allow-empty -m synthetic', 'cwd': str(root_a)}),
                command_result('call-write', cwd=f'file://{root_a}', status='completed', exit_code=0),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['transcript', 'session'])
                    self.assertEqual(args.func(args), 0)
                compact = out.getvalue()
                self.assertIn('---USER [request; matched]', compact)
                self.assertIn('---AGENT\ndone', compact)
                self.assertIn('---GIT-COMMANDS', compact)
                self.assertIn('repo-root=' + str(root_b.resolve()), compact)
                self.assertIn('repo-root=' + str(root_a.resolve()), compact)
                self.assertIn('session-cwd=' + str(root_a.resolve()), compact)
                self.assertNotIn('invocation-cwd=' + str(root_a.resolve()), compact)
                self.assertIn('invocation-cwd=' + str(root_b.resolve()), compact)
                self.assertIn('git -C ' + str(root_a) + ' commit', compact)
                self.assertIn('git -C ' + str(root_b) + ' commit', compact)
                self.assertNotIn('exit_code=0', compact)
                self.assertEqual(compact.count('git -C '), 2)

                all_output = io.StringIO()
                with contextlib.redirect_stdout(all_output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'all'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('git -C ' + str(root_b) + ' status', all_output.getvalue())

                none_output = io.StringIO()
                with contextlib.redirect_stdout(none_output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'none'])
                    self.assertEqual(args.func(args), 0)
                self.assertNotIn('---GIT-COMMANDS', none_output.getvalue())

                json_output = io.StringIO()
                with contextlib.redirect_stdout(json_output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--format', 'json'])
                    self.assertEqual(args.func(args), 0)
                self.assertIsInstance(json.loads(json_output.getvalue()), list)
                self.assertNotIn('---GIT-COMMANDS', json_output.getvalue())

                compact_alias = io.StringIO()
                with contextlib.redirect_stdout(compact_alias):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--compact'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('---GIT-COMMANDS', compact_alias.getvalue())

    def test_git_context_overrides_command_cwd_and_unknown_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / 'worktree'
            worktree.mkdir()
            subprocess.run(['git', 'init', '-q', str(worktree)], check=True)
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': '/session/root'}},
                tool_call('exec_command', 'call-cd', {'cmd': f'cd {worktree} && git status', 'cwd': '/invocation/root'}),
                tool_call('exec_command', 'call-override', {'cmd': f'git --git-dir {worktree}/.git --work-tree {worktree} status', 'cwd': '/other/root'}),
                tool_call('exec_command', 'call-unknown', {'cmd': 'git status'}),
                tool_call('exec_command', 'call-complex', {'cmd': 'cd /tmp; git status', 'cwd': '/invocation/root'}),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'all'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                self.assertIn('effective-cwd=' + str(worktree.resolve()), rendered)
                self.assertIn('git-dir=' + str((worktree / '.git').resolve()), rendered)
                self.assertIn('work-tree=' + str(worktree.resolve()), rendered)
                self.assertIn('call-unknown', rendered)
                self.assertIn('invocation-cwd=unknown', rendered)
                self.assertNotIn('call-complex', rendered)
                self.assertIn('target repository remains unknown', rendered)
                self.assertEqual(err.getvalue(), '')

    def test_hosted_repository_activity_separates_objects_comments_and_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': '/session/root'}},
                user('request', 'turn-activity', 'Please update repository'), final('turn-activity', 'Recorded.'),
                tool_call('mcp__codex_apps__github_create_issue', 'issue-create', {
                    'owner': 'example', 'repo': 'project', 'title': 'Synthetic issue',
                    'body': 'issue body with token=issue-secret-value',
                }),
                tool_output('issue-create', json.dumps({'status': 'completed', 'url': 'https://github.com/example/project/issues/17',
                                                        'number': 17, 'author': {'login': 'maintainer'}})),
                tool_call('mcp__codex_apps__github_update_issue', 'issue-close', {
                    'owner': 'example', 'repo': 'project', 'issue_number': 17, 'state': 'closed',
                }),
                tool_call('mcp__codex_apps__github_update_issue', 'issue-update', {
                    'owner': 'example', 'repo': 'project', 'issue_number': 17, 'title': 'Updated issue',
                }),
                tool_call('mcp__codex_apps__github_create_pull_request', 'pr-create', {
                    'owner': 'example', 'repo': 'project', 'title': 'Synthetic PR', 'head': 'feature', 'base': 'main',
                }),
                tool_call('mcp__codex_apps__github_update_pull_request', 'pr-update', {
                    'owner': 'example', 'repo': 'project', 'pull_number': 23, 'title': 'Updated PR',
                }),
                tool_call('mcp__codex_apps__github_update_pull_request', 'pr-close', {
                    'owner': 'example', 'repo': 'project', 'pull_number': 23, 'state': 'closed',
                }),
                tool_call('mcp__codex_apps__github_add_comment_to_issue', 'issue-comment', {
                    'owner': 'example', 'repo': 'project', 'issue_number': 17,
                    'body': 'First comment. token=comment-secret-value and https://alice:pw@example.com/path Second sentence.',
                }),
                tool_call('mcp__codex_apps__github_fetch_issue', 'issue-read', {
                    'owner': 'example', 'repo': 'project', 'issue_number': 17,
                }),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session'])
                    self.assertEqual(args.func(args), 0)
                summary = output.getvalue()
                self.assertIn('---REPOSITORY-ACTIVITY', summary)
                self.assertIn('artifact=issue; operation=create', summary)
                self.assertIn('artifact=issue; operation=close', summary)
                self.assertIn('artifact=issue; operation=update', summary)
                self.assertIn('artifact=pull_request; operation=create', summary)
                self.assertIn('artifact=pull_request; operation=update', summary)
                self.assertIn('artifact=pull_request; operation=close', summary)
                self.assertIn('object_id=17', summary)
                issue_comment_line = next(line for line in summary.splitlines()
                                          if 'call_id=issue-comment' in line)
                self.assertIn('artifact=issue_comment', issue_comment_line)
                self.assertIn('object_id=17', issue_comment_line)
                self.assertIn('recorded-status=unknown', summary)
                self.assertIn('author=maintainer', summary)
                self.assertIn('comment: First comment.', summary)
                self.assertIn('Second sentence.', summary)
                self.assertNotIn('comment-secret-value', summary)
                self.assertNotIn('issue-secret-value', summary)
                self.assertNotIn('alice:pw', summary)
                self.assertNotIn('issue-read', summary)  # reads are opt-in
                self.assertIn('requested-by=unknown', summary)

                hidden_comments = io.StringIO()
                with contextlib.redirect_stdout(hidden_comments):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--comment-text', 'none'])
                    self.assertEqual(args.func(args), 0)
                self.assertNotIn('comment: First', hidden_comments.getvalue())

                full_comments = io.StringIO()
                with contextlib.redirect_stdout(full_comments):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--comment-text', 'full'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('Second sentence.', full_comments.getvalue())
                self.assertNotIn('comment-secret-value', full_comments.getvalue())

                all_activity = io.StringIO()
                with contextlib.redirect_stdout(all_activity):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--repository-activity', 'all'])
                    self.assertEqual(args.func(args), 0)
                self.assertIn('issue-read', all_activity.getvalue())

                no_activity = io.StringIO()
                with contextlib.redirect_stdout(no_activity):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--repository-activity', 'none'])
                    self.assertEqual(args.func(args), 0)
                self.assertNotIn('---REPOSITORY-ACTIVITY', no_activity.getvalue())

    def test_command_exit_status_failures_unknown_and_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo'
            repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': str(repo)}},
                tool_call('exec_command', 'status-only-failure', {'cmd': 'git commit --allow-empty', 'cwd': str(repo)}),
                command_result('status-only-failure', cwd=str(repo), status='failed'),
                tool_call('exec_command', 'conflicting', {'cmd': 'git push', 'cwd': str(repo)}),
                command_result('conflicting', cwd=str(repo), status='completed', exit_code=9),
                tool_call('exec_command', 'zero-success', {'cmd': 'git add file', 'cwd': str(repo)}),
                command_result('zero-success', cwd=str(repo), status='Success', exit_code=0),
                tool_call('exec_command', 'zero-conflict', {'cmd': 'git push', 'cwd': str(repo)}),
                command_result('zero-conflict', cwd=str(repo), status='failed', exit_code=0),
                tool_call('exec_command', 'unknown', {'cmd': 'git merge feature', 'cwd': str(repo)}),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                self.assertIn('status=failed', rendered)
                self.assertIn('status=completed; exit_code=9; result_conflict=true', rendered)
                self.assertIn('status=failed; exit_code=0; result_conflict=true', rendered)
                zero_success = next(line for line in rendered.splitlines() if 'call_id=zero-success' in line)
                self.assertNotIn('exit_code=0', zero_success)
                self.assertNotIn('status=Success', rendered)
                self.assertIn('call_id=unknown', rendered)
                self.assertNotIn('status=unknown', rendered)

    def test_activity_output_redacts_credentials_and_preserves_event_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session'}},
                tool_call('exec_command', 'git-first', {'cmd': 'git push https://alice:secret@example.com/repo token=my-token-value --user=alice:cmd-equals-secret -u=bob:cmd-equals-secret AWS_SECRET_ACCESS_KEY=aws-command-secret OPENAI_API_KEY=openai-command-secret {"token":"command-token-secret","api_key":"command-api-key-secret","AWS_SECRET_ACCESS_KEY":"AKIAIOSFODNN7EXAMPLE","OPENAI_API_KEY":"nonprefixed-secret","AWS_ACCESS_KEY_ID":"AKIAIOSFODNN7EXAMPLE","ordinary":"keep this text"}'}),
                tool_call('mcp__codex_apps__github_add_comment_to_issue', 'comment-second', {
                    'owner': 'example', 'repo': 'project', 'issue_number': 1,
                    'body': 'Bearer secret-token-value --user=alice:comment-equals-secret -u=bob:comment-equals-secret AWS_SECRET_ACCESS_KEY=aws-comment-secret OPENAI_API_KEY=openai-comment-secret {"token":"comment-token-secret","api_key":"comment-api-key-secret","AWS_SECRET_ACCESS_KEY":"AKIAIOSFODNN7EXAMPLE","OPENAI_API_KEY":"nonprefixed-secret","AWS_ACCESS_KEY_ID":"AKIAIOSFODNN7EXAMPLE","authorization":"Bearer abc","ordinary":"keep this text"}',
                }),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'all', '--comment-text', 'full'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                self.assertLess(rendered.index('---GIT-COMMANDS'), rendered.index('---REPOSITORY-ACTIVITY'))
                self.assertIn('--user=[REDACTED]', rendered)
                self.assertIn('-u=[REDACTED]', rendered)
                for secret in ('alice:secret', 'my-token-value', 'secret-token-value', 'aws-command-secret',
                               'openai-command-secret', 'aws-comment-secret', 'openai-comment-secret',
                               'AKIAIOSFODNN7EXAMPLE', 'nonprefixed-secret', 'cmd-equals-secret',
                               'comment-equals-secret', 'command-token-secret', 'command-api-key-secret',
                               'comment-token-secret', 'comment-api-key-secret', 'Bearer abc'):
                    self.assertNotIn(secret, rendered)
                self.assertIn('"ordinary":"keep this text"', rendered)

    def test_activity_reused_call_id_across_turns_does_not_pair_results(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo'
            repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': str(repo)}},
                tool_call('exec_command', 'reused-git-id', {'cmd': 'git push', 'cwd': str(repo)}, turn='turn-input'),
                command_result('reused-git-id', cwd=str(repo), status='completed', exit_code=0,
                               turn='turn-result'),
                tool_call('mcp__codex_apps__github_create_issue', 'reused-gh-id', {
                    'owner': 'example', 'repo': 'project', 'title': 'Attempt only',
                }, turn='turn-gh-input'),
                tool_output('reused-gh-id', {'html_url': 'https://github.com/example/project/issues/42'}, turn='turn-gh-output'),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'all'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                git_record = next(line for line in rendered.splitlines() if 'call_id=reused-git-id' in line)
                gh_record = next(line for line in rendered.splitlines() if 'call_id=reused-gh-id' in line)
                self.assertIn('status=conflict', git_record)
                self.assertIn('result_conflict=true', git_record)
                self.assertNotIn('exit_code=0', git_record)
                self.assertIn('confirmation=unknown', gh_record)
                self.assertNotIn('https://github.com/example/project/issues/42', rendered)
                self.assertIn('spans multiple turns', rendered)

    def test_git_activity_renders_distinct_recorded_actor_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / 'repo'
            repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            path = Path(directory) / 'session.jsonl'
            call = tool_call('exec_command', 'actors', {'cmd': 'git show --stat', 'cwd': str(repo)})
            call['payload']['speaker'] = 'explicit-requester'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': str(repo)}},
                call,
                tool_output('actors', {'commit': {'author': {'name': 'Recorded Commit Author'}}}),
                tool_call('exec_command', 'plain-author', {'cmd': 'git log -1 --format=fuller', 'cwd': str(repo)}),
                tool_output('plain-author', 'commit 0123456789abcdef\nAuthor: Alice <alice@example.test>\nCommitter: Bob <bob@example.test>\n'),
                tool_call('exec_command', 'committer-only', {'cmd': 'git show --format=fuller', 'cwd': str(repo)}),
                tool_output('committer-only', 'commit abcdef0123456789\nCommitter: Bob <bob@example.test>\n'),
                tool_call('exec_command', 'show-file-content', {'cmd': 'git show HEAD:README.md', 'cwd': str(repo)}),
                tool_output('show-file-content', 'Author: Documentation Header\nThis is file content, not commit metadata.\n'),
                tool_call('exec_command', 'show-json-file-content', {'cmd': 'git show HEAD:commit.json', 'cwd': str(repo)}),
                tool_output('show-json-file-content', {'commit': {'author': {'name': 'JSON file content'}}}),
                tool_call('exec_command', 'grep-content', {'cmd': 'git grep -n Author -- README.md', 'cwd': str(repo)}),
                tool_output('grep-content', 'README.md:99:Author: Documentation Header\n'),
            ]
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--git-commands', 'all'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                self.assertIn('requested-by=explicit-requester', rendered)
                self.assertIn('executor=exec_command', rendered)
                self.assertIn('recorded-git-author=Recorded Commit Author', rendered)
                plain_line = next(line for line in rendered.splitlines() if 'call_id=plain-author' in line)
                committer_only_line = next(line for line in rendered.splitlines() if 'call_id=committer-only' in line)
                show_file_line = next(line for line in rendered.splitlines() if 'call_id=show-file-content' in line)
                show_json_file_line = next(line for line in rendered.splitlines() if 'call_id=show-json-file-content' in line)
                grep_line = next(line for line in rendered.splitlines() if 'call_id=grep-content' in line)
                self.assertIn('recorded-git-author=Alice <alice@example.test>', plain_line)
                self.assertNotIn('Bob <bob@example.test>', plain_line)
                self.assertIn('recorded-git-author=unknown', committer_only_line)
                self.assertIn('recorded-git-author=unknown', show_file_line)
                self.assertIn('recorded-git-author=unknown', show_json_file_line)
                self.assertIn('recorded-git-author=unknown', grep_line)

    def test_github_cli_issue_pr_and_commit_comment_events_are_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.jsonl'
            events = [
                {'type': 'session_meta', 'payload': {'id': 'session', 'cwd': '/must/not/be/used'}},
                command_result('issue-create', status='completed', exit_code=0,
                               command='gh issue create --repo example/project --title "New issue" --body "issue body"'),
                command_result('issue-close', status='failed', exit_code=1,
                               command='gh issue close 17 --repo example/project'),
                command_result('pr-comment', status='completed', exit_code=0,
                               command='gh pr comment 23 --repo example/project --body "PR comment"'),
                command_result('commit-comment', status='completed', exit_code=0,
                               command='gh api repos/example/project/commits/abc123/comments --method POST -f body="commit comment"'),
                command_result('api-comment', status='completed', exit_code=0,
                               command='gh api repos/example/project/issues/17/comments -f body="issue API comment"'),
                command_result('issue-result', status='completed', exit_code=0,
                               command='gh issue create --repo example/project --title "Confirmed"',
                               cwd='/unrelated', turn='turn-result'),
            ]
            # The command execution result field is the command source in this
            # fixture; the captured output contains only a stable created URL.
            events[1]['payload']['aggregated_output'] = 'https://github.com/example/project/issues/17\n'
            path.write_text(''.join(json.dumps(value) + '\n' for value in events))
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--repository-activity', 'all'])
                    self.assertEqual(args.func(args), 0)
                rendered = output.getvalue()
                self.assertIn('artifact=issue; operation=create', rendered)
                self.assertIn('artifact=issue; operation=close', rendered)
                self.assertIn('artifact=pull_request_comment; operation=comment', rendered)
                self.assertIn('artifact=commit_comment; operation=comment', rendered)
                self.assertIn('artifact=issue_or_pull_request_comment; operation=comment', rendered)
                pr_comment_line = next(line for line in rendered.splitlines() if 'pr-comment' in line)
                commit_comment_line = next(line for line in rendered.splitlines() if 'commit-comment' in line)
                api_comment_line = next(line for line in rendered.splitlines() if 'api-comment' in line)
                self.assertIn('object_id=23', pr_comment_line)
                self.assertIn('object_id=abc123', commit_comment_line)
                self.assertIn('object_id=17', api_comment_line)
                self.assertIn('repository=project', rendered)
                self.assertIn('url=https://github.com/example/project/issues/17', rendered)
                self.assertIn('status=failed', rendered)
                self.assertIn('exit_code=1', rendered)
                # The session cwd is recorded separately, never used as target repo.
                self.assertIn('session-cwd=/must/not/be/used', rendered)
                self.assertIn('repo-root=unknown', rendered)
                self.assertIn('owner=example; repository=project', rendered)

    def test_transcript_activity_modes_validate_and_compact_alias_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.jsonl'
            path.write_text(json.dumps(user('u', 't', 'hello')) + '\n')
            with mock.patch.object(scout, 'find_session_by_id', return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(['transcript', 'session', '--format', 'json', '--compact'])
                    self.assertEqual(args.func(args), 2)
                self.assertEqual(out.getvalue(), '')
                self.assertIn('--compact cannot be combined', err.getvalue())


class SessionOverviewTests(unittest.TestCase):
    def write_session(self, directory, filename, session_id, *, parent=None, agent_path=None,
                      agent_role=None, events=()):
        path = Path(directory) / filename
        meta = {'id': session_id, 'timestamp': '2026-01-01T00:00:00Z',
                'thread_source': 'subagent' if parent else 'user'}
        if parent:
            meta['source'] = {'subagent': {'thread_spawn': {
                'parent_thread_id': parent, 'agent_path': agent_path or '/root/child',
                'agent_role': agent_role or 'executor'}}}
            meta['agent_path'] = agent_path or '/root/child'
            meta['agent_role'] = agent_role or 'executor'
        values = [{'type': 'session_meta', 'payload': meta}, *events]
        path.write_text(''.join(json.dumps(value) + '\n' for value in values))
        return path

    @staticmethod
    def assignment(recipient, message='Message Type: NEW_TASK\nTask name: /root/child\nPayload:\n',
                   encrypted='gAAAA-encrypted-token'):
        return {'type': 'response_item', 'payload': {
            'type': 'agent_message', 'id': 'assignment-id', 'author': '/root',
            'recipient': recipient, 'content': [
                {'type': 'input_text', 'text': message},
                {'type': 'encrypted_content', 'encrypted_content': encrypted},
            ]}}

    @staticmethod
    def parent_spawn(recipient_id, prompt='plain V1 task text'):
        return event('item_completed', turn_id='parent-turn', item={
            'type': 'CollabAgentToolCall',
            'id': 'spawn-call',
            'tool': 'spawn_agent',
            'status': 'completed',
            'receiver_thread_ids': [recipient_id],
            'prompt': prompt,
        })

    def test_main_first_user_message_and_child_task_assignment(self):
        with tempfile.TemporaryDirectory() as directory:
            main_path = self.write_session(directory, 'main.jsonl', 'main', events=[
                user('u-first', 'turn-1', 'initial request'),
                user('u-later', 'turn-2', 'later request'),
            ])
            child_path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', agent_role='code-reviewer', events=[
                    user('inherited-user', 'turn-0', 'inherited parent prompt'),
                    self.assignment('/root/child'),
                ])

            main_first = scout.initial_session_message(main_path, {
                'agent_type': 'user', 'agent_path': '', 'parent_thread_id': '',
            })
            child_first = scout.initial_session_message(child_path, {
                'agent_type': 'code-reviewer', 'agent_path': '/root/child',
                'parent_thread_id': 'main',
            })

            self.assertEqual(main_first['text'], 'initial request')
            self.assertEqual(main_first['kind'], 'user_request')
            self.assertEqual(child_first['kind'], 'new_task')
            self.assertTrue(child_first['encrypted'])
            self.assertIn('Message Type: NEW_TASK', child_first['text'])
            self.assertIn('[encrypted payload unavailable', child_first['text'])
            self.assertNotIn('gAAAA', child_first['text'])
            self.assertNotIn('inherited parent prompt', child_first['text'])

    def test_final_message_requires_completed_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_session(directory, 'done.jsonl', 'done', events=[
                final('turn-1', 'recorded final answer'),
                event('task_complete', turn_id='turn-1'),
            ])
            completed = scout.completed_session_message(path, {'completed': True})
            running = scout.completed_session_message(path, {'completed': False})

            self.assertEqual(completed['text'], 'recorded final answer')
            self.assertIsNone(running)

    def test_v1_subagent_task_falls_back_to_parent_spawn_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            parent_path = self.write_session(directory, 'main.jsonl', 'main', events=[
                self.parent_spawn('child-1', 'first line\nsecond line'),
            ])
            child_path = self.write_session(directory, 'child.jsonl', 'child-1', parent='main',
                agent_path='/root/child', events=[])

            task = scout.initial_session_message(child_path, {
                'id': 'child-1',
                'agent_type': 'executor',
                'agent_path': '/root/child',
                'parent_thread_id': 'main',
            }, parent_path)

            self.assertEqual(task['kind'], 'spawn_prompt_preview')
            self.assertEqual(task['source'], 'parent_collab_agent_tool_call')
            self.assertEqual(task['text'], 'first line\nsecond line')
            self.assertIn('preview', task['content_scope'])

    def test_parent_spawn_prompt_replaces_opaque_child_assignment(self):
        with tempfile.TemporaryDirectory() as directory:
            parent_path = self.write_session(directory, 'main.jsonl', 'main', events=[
                self.parent_spawn('child-1', 'readable sender-side task'),
            ])
            child_path = self.write_session(directory, 'child.jsonl', 'child-1', parent='main',
                agent_path='/root/child', events=[self.assignment('/root/child')])

            task = scout.initial_session_message(child_path, {
                'id': 'child-1',
                'agent_type': 'executor',
                'agent_path': '/root/child',
                'parent_thread_id': 'main',
            }, parent_path)

            self.assertEqual(task['kind'], 'spawn_prompt_preview')
            self.assertEqual(task['text'], 'readable sender-side task')
            self.assertNotIn('gAAAA', task['text'])

    def test_parent_spawn_prompt_requires_matching_spawn_and_child(self):
        with tempfile.TemporaryDirectory() as directory:
            parent_path = self.write_session(directory, 'main.jsonl', 'main', events=[
                event('item_completed', turn_id='t', item={
                    'type': 'CollabAgentToolCall', 'tool': 'send_message',
                    'receiver_thread_ids': ['child-1'], 'prompt': 'not a spawn task',
                }),
                self.parent_spawn('another-child', 'wrong recipient'),
            ])
            child_path = self.write_session(directory, 'child.jsonl', 'child-1', parent='main',
                agent_path='/root/child', events=[])

            task = scout.initial_session_message(child_path, {
                'id': 'child-1', 'agent_type': 'executor', 'agent_path': '/root/child',
                'parent_thread_id': 'main',
            }, parent_path)

            self.assertIsNone(task)

    def test_encryption_is_detected_from_protocol_shape_not_base64_looking_text(self):
        text, encrypted = scout.agent_message_text([
            {'type': 'input_text', 'text': 'gAAAA-this-is-ordinary-visible-text'},
        ])
        self.assertEqual(text, 'gAAAA-this-is-ordinary-visible-text')
        self.assertFalse(encrypted)

        text, encrypted = scout.agent_message_text([
            {'type': 'encrypted_content', 'encrypted_content': 'opaque-token'},
        ])
        self.assertTrue(encrypted)
        self.assertIn('[encrypted payload unavailable', text)
        self.assertNotIn('opaque-token', text)

    def test_overview_includes_descendants_once_and_hides_unfinished_finals(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                user('u-main', 'turn-main', 'main request'),
                self.parent_spawn('child', 'task from parent spawn record'),
                final('turn-main', 'main final'),
                event('task_complete', turn_id='turn-main'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', agent_role='architect', events=[])
            self.write_session(directory, 'grandchild.jsonl', 'grandchild', parent='child',
                agent_path='/root/child/tester', agent_role='test-engineer', events=[
                    self.assignment('/root/child/tester'),
                    final('turn-grandchild', 'grandchild final'),
                    event('task_complete', turn_id='turn-grandchild'),
                ])
            self.write_session(directory, 'unrelated.jsonl', 'unrelated', parent='elsewhere',
                agent_path='/root/other', events=[self.assignment('/root/other')])

            args = scout.build_parser().parse_args([
                'overview', 'main', '--source', 'all', '--format', 'json',
            ])
            with unittest.mock.patch.object(scout, 'build_source_roots',
                                            return_value=[('live', Path(directory))]):
                with unittest.mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                    report = scout.collect_overview(
                        args.session_id, args.source, datetime.now(timezone.utc),
                        scout.parse_duration('5m'),
                    )

            self.assertEqual([item['id'] for item in report['sessions']],
                             ['main', 'child', 'grandchild'])
            self.assertEqual(report['sessions'][0]['status'], 'completed')
            self.assertEqual(report['sessions'][0]['final_message']['text'], 'main final')
            self.assertEqual(report['sessions'][1]['status'], 'running')
            self.assertIsNone(report['sessions'][1]['final_message'])
            self.assertEqual(report['sessions'][1]['first_message']['kind'], 'spawn_prompt_preview')
            self.assertEqual(report['sessions'][1]['first_message']['text'], 'task from parent spawn record')
            self.assertEqual(report['sessions'][2]['status'], 'completed')
            self.assertEqual(report['sessions'][2]['final_message']['text'], 'grandchild final')
            rendered = scout.render_overview(report)
            self.assertIn('Status (derived): running', rendered)
            self.assertIn('First message (spawn_prompt_preview from parent spawn prompt preview, line ', rendered)
            self.assertIn('Final message: not shown; no completed final is recorded (status: running).', rendered)
            self.assertNotIn('gAAAA-encrypted-token', rendered)


if __name__ == '__main__':
    unittest.main()
