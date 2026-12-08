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


class TranscriptTests(unittest.TestCase):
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
                self.assertNotIn(str(path), rendered)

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
                self.assertNotIn(d, rendered)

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
                         'codex://threads/<session-', 'Desktop link', 'per ID',
                         'local paths may be scanned to resolve them',
                         'Rootness/independence is a caller precondition',
                         'does not automatically enumerate IDs or traverse/merge a session tree',
                         'Batch IDs containing non-printable characters are rejected with a usage error'):
            self.assertIn(expected, help_text)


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
