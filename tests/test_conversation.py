import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/codex-session-scout/scripts/codex-session-scout'
loader = importlib.machinery.SourceFileLoader('scout_conversation', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
scout = importlib.util.module_from_spec(spec)
loader.exec_module(scout)


def record(kind, payload, timestamp=None):
    result = {'type': kind, 'payload': payload}
    if timestamp is not None:
        result['timestamp'] = timestamp
    return result


def meta(session_id, parent=None, agent_path=None, role=None):
    payload = {'id': session_id, 'timestamp': '2026-01-01T00:00:00Z',
               'thread_source': 'subagent' if parent else 'user'}
    if parent:
        spawn = {'parent_thread_id': parent, 'agent_path': agent_path, 'agent_role': role or 'executor'}
        payload.update({'agent_path': agent_path, 'agent_role': role or 'executor',
                        'source': {'subagent': {'thread_spawn': spawn}}})
    elif agent_path:
        payload['agent_path'] = agent_path
    return record('session_meta', payload, '2026-01-01T00:00:00Z')


def task_started(turn, parent_turn, initiating_path):
    attribution = {'turn_id': turn, 'root_turn_id': parent_turn,
                   'parent_turn_id': parent_turn, 'initiating_agent_path': initiating_path,
                   'turn_trigger': 'user'}
    return record('event_msg', {'type': 'task_started', 'turn_id': turn,
                                'root_turn_id': parent_turn, 'turn_attribution': attribution},
                  '2026-01-01T00:00:02Z')


def agent_message(ident, author, recipient, turn, text, *, encrypted=None):
    content = [{'type': 'input_text', 'text': text}]
    if encrypted:
        content.append({'type': 'encrypted_content', 'encrypted_content': encrypted})
    return record('response_item', {
        'type': 'agent_message', 'id': ident, 'author': author, 'recipient': recipient,
        'content': content,
        'internal_chat_message_metadata_passthrough': {'turn_id': turn},
    }, '2026-01-01T00:00:03Z')


def assistant(ident, turn, phase, text, timestamp):
    return record('response_item', {
        'type': 'message', 'id': ident, 'role': 'assistant', 'phase': phase,
        'content': [{'type': 'output_text', 'text': text}],
        'internal_chat_message_metadata_passthrough': {'turn_id': turn},
    }, timestamp)


def task_complete(turn, text, timestamp='2026-01-01T00:00:05Z'):
    return record('event_msg', {'type': 'task_complete', 'turn_id': turn,
                                'last_agent_message': text}, timestamp)


def user_message(ident, turn, text, timestamp='2026-01-01T00:00:01Z'):
    return record('event_msg', {'type': 'item_completed', 'turn_id': turn,
        'item': {'type': 'UserMessage', 'id': ident, 'content': [{'type': 'text', 'text': text}]},
        'internal_chat_message_metadata_passthrough': {'content_item_metadata': [{'provenance': {'type': 'user'}}]}}, timestamp)


class ConversationTests(unittest.TestCase):
    def write_session(self, directory, filename, session_id, *, parent=None,
                      agent_path=None, role=None, events=(), parent_side_assignment=True,
                      paginated=True):
        path = Path(directory) / filename
        header = meta(session_id, parent, agent_path, role)
        child_events = list(events)
        if parent and paginated:
            header['payload'].update({'parent_thread_id': parent,
                                      'history_mode': 'paginated',
                                      'subagent_history_start_ordinal': 1})
            for ordinal, event in enumerate(child_events, 1):
                event.setdefault('ordinal', ordinal)
        values = [header, *child_events]
        path.write_text(''.join(json.dumps(value) + '\n' for value in values))
        # Normal task fixtures record the same assignment in the parent rollout
        # and child rollout. Tests for missing/partial parent evidence opt out.
        if parent and parent_side_assignment:
            parent_path = Path(directory) / f'{parent}.jsonl'
            if parent_path.is_file():
                assignments = []
                parent_turns = {}
                for value in events:
                    payload = value.get('payload') or {}
                    if value.get('type') == 'event_msg' and payload.get('type') == 'task_started':
                        attribution = payload.get('turn_attribution') or {}
                        parent_turns[str(payload.get('turn_id') or '')] = str(attribution.get('parent_turn_id') or '')
                for value in events:
                    assignment = scout.conversation_agent_message(value)
                    if (assignment and assignment['turn_id'] in parent_turns
                            and 'Message Type: NEW_TASK' in assignment['text']):
                        assignments.append(agent_message(
                            f"parent-{assignment['id']}", assignment['author'], assignment['recipient'],
                            parent_turns[assignment['turn_id']], assignment['text']))
                if assignments:
                    with parent_path.open('a') as stream:
                        stream.write(''.join(json.dumps(value) + '\n' for value in assignments))
        return path

    def collect(self, root, session_id='main', index=None):
        with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(root))]), \
             mock.patch.object(scout, 'load_session_index_entries', return_value=index or {}):
            return scout.collect_conversation(session_id, 'live')

    def test_projects_visible_root_and_addressed_tree_messages_but_not_tools_or_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                user_message('u1', 'root-turn', 'What did the reviewers find?'),
                assistant('c1', 'root-turn', 'commentary', 'I will ask two reviewers.', '2026-01-01T00:00:02Z'),
                assistant('a1', 'root-turn', 'analysis', 'ANALYSIS-SECRET', '2026-01-01T00:00:03Z'),
                record('response_item', {'type': 'function_call_output', 'output': 'TOOL-SECRET'}, '2026-01-01T00:00:04Z'),
                agent_message('m1', '/root', '/root/reviewer', 'root-turn', 'Please review the patch.'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/reviewer', role='code-reviewer', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/reviewer', 'child-turn',
                                  'Message Type: NEW_TASK\nReview the patch.'),
                    agent_message('reply', '/root/reviewer', '/root', 'child-turn', 'I found one edge case.'),
                    assistant('child-final', 'child-turn', 'final_answer', 'Child result.', '2026-01-01T00:00:06Z'),
                    task_complete('child-turn', 'Child result.', '2026-01-01T00:00:07Z'),
                ])
            report = self.collect(directory)
            self.assertEqual(report['root_session_id'], 'main')
            self.assertEqual({session['id'] for session in report['sessions']}, {'main', 'child'})
            texts = [message['text'] for message in report['messages']]
            self.assertIn('What did the reviewers find?', texts)
            self.assertIn('I will ask two reviewers.', texts)
            self.assertIn('Please review the patch.', texts)
            self.assertIn('I found one edge case.', texts)
            self.assertIn('Child result.', texts)
            self.assertNotIn('ANALYSIS-SECRET', '\n'.join(texts))
            self.assertNotIn('TOOL-SECRET', '\n'.join(texts))
            child_results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(len(child_results), 1)
            self.assertEqual(child_results[0]['speaker_kind'], 'subagent')
            self.assertEqual(child_results[0]['ownership'], 'verified')
            self.assertEqual(child_results[0]['completion'], 'recorded_complete')
            self.assertEqual(child_results[0]['delivery'], 'unknown')
            self.assertEqual(len(child_results[0]['source_refs']), 1)

    def test_only_task_complete_supported_final_is_reported_as_child_result(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('intermediate-final', 'child-turn', 'final_answer', 'Earlier final.', '2026-01-01T00:00:04Z'),
                assistant('actual-final', 'child-turn', 'final_answer', 'Actual final.', '2026-01-01T00:00:05Z'),
                task_complete('child-turn', 'Actual final.', '2026-01-01T00:00:06Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]['text'], 'Actual final.')
            self.assertEqual([ref['event_id'] for ref in results[0]['source_refs']], ['line:6'])
            self.assertTrue(any('not confirmed by task_complete' in warning for warning in report['warnings']))
            earlier = next(m for m in report['messages'] if m['id'] == 'intermediate-final')
            self.assertEqual(earlier['record_kind'], 'message')
            self.assertEqual(earlier['completion'], 'not_proven')

    def test_each_task_complete_uses_only_finals_since_previous_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('old-final', 'child-turn', 'final_answer', 'OLD', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'OLD', '2026-01-01T00:00:05Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn', 'last_agent_message': None},
                       '2026-01-01T00:00:06Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual([m['text'] for m in results], ['OLD', '[completion message unavailable]'])
            self.assertEqual([ref['event_id'] for ref in results[0]['source_refs']], ['line:5'])
            self.assertEqual([ref['event_id'] for ref in results[1]['source_refs']], ['line:6'])

    def test_sequential_child_turns_use_their_own_ownership_proof_line(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('turn-one', 'root-turn-one', '/root'),
                agent_message('assignment-one', '/root', '/root/child', 'turn-one', 'Message Type: NEW_TASK'),
                assistant('final-one', 'turn-one', 'final_answer', 'ONE', '2026-01-01T00:00:04Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'turn-one', 'last_agent_message': ''},
                       '2026-01-01T00:00:05Z'),
                task_started('turn-two', 'root-turn-two', '/root'),
                agent_message('assignment-two', '/root', '/root/child', 'turn-two', 'Message Type: NEW_TASK'),
                assistant('final-two', 'turn-two', 'final_answer', 'TWO', '2026-01-01T00:00:08Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'turn-two', 'last_agent_message': ''},
                       '2026-01-01T00:00:09Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            by_turn = {m['turn_id']: m for m in results}
            self.assertEqual(by_turn['turn-one']['text'], '[completion message unavailable]')
            self.assertEqual(by_turn['turn-two']['text'], '[completion message unavailable]')
            self.assertEqual([ref['event_id'] for ref in by_turn['turn-one']['source_refs']], ['line:5'])
            self.assertEqual([ref['event_id'] for ref in by_turn['turn-two']['source_refs']], ['line:9'])

    def test_incomplete_owned_turn_is_reported_even_when_sibling_turn_completed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('turn-one', 'root-turn-one', '/root'),
                agent_message('assignment-one', '/root', '/root/child', 'turn-one', 'Message Type: NEW_TASK'),
                assistant('done-final', 'turn-one', 'final_answer', 'DONE', '2026-01-01T00:00:04Z'),
                task_complete('turn-one', 'DONE', '2026-01-01T00:00:05Z'),
                task_started('turn-two', 'root-turn-two', '/root'),
                agent_message('assignment-two', '/root', '/root/child', 'turn-two', 'Message Type: NEW_TASK'),
                assistant('unconfirmed-final', 'turn-two', 'final_answer', 'UNCONFIRMED', '2026-01-01T00:00:08Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual([m['text'] for m in results], ['DONE'])
            self.assertNotIn('UNCONFIRMED', [m['text'] for m in results])
            self.assertTrue(any(
                'turn-two' in warning and 'no task_complete' in warning and 'unverified message observations' in warning
                for warning in report['warnings']
            ))

    def test_multiple_finals_without_completion_text_are_not_claimed_as_results(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('first-final', 'child-turn', 'final_answer', 'First final.', '2026-01-01T00:00:04Z'),
                assistant('second-final', 'child-turn', 'final_answer', 'Second final.', '2026-01-01T00:00:05Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn', 'last_agent_message': ''},
                       '2026-01-01T00:00:06Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]['text'], '[completion message unavailable]')
            self.assertNotIn('First final.', [m['text'] for m in results])
            self.assertNotIn('Second final.', [m['text'] for m in results])
            self.assertTrue(any('terminal content is ambiguous' in warning for warning in report['warnings']))

    def test_child_final_is_not_attributed_without_assignment_and_turn_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main')
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    assistant('inherited-final', 'parent-turn', 'final_answer', 'Inherited parent final.', '2026-01-01T00:00:01Z'),
                    task_complete('parent-turn', 'Inherited parent final.'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ownership' in warning.lower() for warning in report['warnings']))

    def test_inherited_task_started_from_root_does_not_prove_child_result(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[
                agent_message('unrelated-prior-message', '/root', '/root/child', 'ancestor-turn', 'A prior unrelated message to child.'),
                task_started('parent-work', 'ancestor-turn', '/root'),
                agent_message('copied-assignment', '/root', '/root/child', 'parent-work', 'Message Type: NEW_TASK'),
                assistant('parent-final', 'parent-work', 'final_answer', 'PARENT FINAL', '2026-01-01T00:00:04Z'),
                task_complete('parent-work', 'PARENT FINAL'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('parent-work', 'ancestor-turn', '/root'),
                    agent_message('copied-assignment', '/root', '/root/child', 'parent-work', 'Message Type: NEW_TASK'),
                    assistant('parent-final', 'parent-work', 'final_answer', 'PARENT FINAL', '2026-01-01T00:00:04Z'),
                    task_complete('parent-work', 'PARENT FINAL'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ownership' in warning.lower() for warning in report['warnings']))

    def test_prior_parent_message_does_not_prove_copied_child_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[
                agent_message('prior-message', '/root', '/root/child', 'parent-turn', 'Please continue.'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('parent-work', 'parent-turn', '/root'),
                    assistant('parent-final', 'parent-work', 'final_answer', 'PARENT FINAL', '2026-01-01T00:00:04Z'),
                    task_complete('parent-work', 'PARENT FINAL'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ownership' in warning.lower() for warning in report['warnings']))

    def test_partial_parent_log_does_not_verify_copied_new_task(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[
                agent_message('prior-message', '/root', '/root/child', 'ancestor-turn', 'Unrelated prior message.'),
                agent_message('parent-assignment', '/root', '/root/child', 'ancestor-turn',
                              'Message Type: NEW_TASK\nDo copied work.'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor',
                parent_side_assignment=False, paginated=False, events=[
                    task_started('parent-work', 'ancestor-turn', '/root'),
                    agent_message('copied-assignment', '/root', '/root/child', 'parent-work',
                                  'Message Type: NEW_TASK\nDo copied work.'),
                    assistant('parent-final', 'parent-work', 'final_answer', 'PARENT FINAL', '2026-01-01T00:00:04Z'),
                    task_complete('parent-work', 'PARENT FINAL'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('No validated paginated child-history boundary' in w
                                for w in report['warnings']))

    def test_paginated_terminal_ordinal_before_boundary_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            child_events = [
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo work.'),
                assistant('final', 'child-turn', 'final_answer', 'RESULT', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'RESULT'),
            ]
            for event, ordinal in zip(child_events, (11, 12, 13, 2)):
                event['ordinal'] = ordinal
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=child_events,
                parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 10})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('Child-local ownership and terminal event ordinals regress' in w
                                for w in report['warnings']))

    def test_paginated_assignment_ordinal_must_follow_task_started(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            events = [
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo work.'),
                task_complete('child-turn', 'WRONGLY VERIFIED'),
            ]
            for event, ordinal in zip(events, (100, 12, 101)):
                event['ordinal'] = ordinal
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=events,
                parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 1})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ordinal inconsistent with task_started' in w
                                for w in report['warnings']))

    def test_paginated_assignment_ordinals_must_be_monotonic(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            events = [
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment-a', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo A.'),
                agent_message('assignment-b', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo B.'),
                task_complete('child-turn', 'FALSE VERIFIED'),
            ]
            for event, ordinal in zip(events, (2, 100, 3, 50)):
                event['ordinal'] = ordinal
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=events,
                parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 1})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ordinals regress or repeat' in w for w in report['warnings']))

    def test_child_local_ordinals_must_be_monotonic_across_turns(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            events = [
                task_started('turn-one', 'root-turn', '/root'),
                agent_message('assignment-one', '/root', '/root/child', 'turn-one', 'Message Type: NEW_TASK'),
                task_started('turn-two', 'root-turn', '/root'),
                agent_message('assignment-two', '/root', '/root/child', 'turn-two', 'Message Type: NEW_TASK'),
                task_complete('turn-two', 'A result.'),
            ]
            for event, ordinal in zip(events, (10, 100, 50, 101, 102)):
                event['ordinal'] = ordinal
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=events, parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 1})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ordinals regress' in warning and 'across turns' in warning
                                for warning in report['warnings']))

    def test_child_history_rejects_below_boundary_ordinal_after_local_segment_begins(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            events = [
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                task_complete('child-turn', 'MUST NOT VERIFY'),
            ]
            for event, ordinal in zip(events, (100, 20, 101)):
                event['ordinal'] = ordinal
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=events, parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 50})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ordinals regress' in warning and 'across turns' in warning
                                for warning in report['warnings']))

    def test_paginated_child_history_boundary_proves_child_local_task_without_parent_mirror(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            child_events = [
                agent_message('inherited-assignment', '/root', '/root/child', 'parent-turn',
                              'Message Type: NEW_TASK\nDo old work.'),
                assistant('inherited-final', 'parent-turn', 'final_answer', 'PARENT HISTORY', '2026-01-01T00:00:01Z'),
                task_started('child-turn', 'parent-turn', '/root'),
                agent_message('child-assignment', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo child work.'),
                assistant('child-final', 'child-turn', 'final_answer', 'CHILD RESULT', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'CHILD RESULT'),
            ]
            for ordinal, event in enumerate(child_events, 1):
                event['ordinal'] = ordinal + 10
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=child_events,
                parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 13})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual([m['text'] for m in results], ['CHILD RESULT'])
            self.assertFalse(any('Parent-side assignment evidence unavailable' in w
                                 for w in report['warnings']))

    def test_paginated_boundary_rejects_inherited_assignment_before_child_segment(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            child_events = [
                agent_message('inherited-assignment', '/root', '/root/child', 'child-turn',
                              'Message Type: NEW_TASK\nDo copied work.'),
                task_started('child-turn', 'parent-turn', '/root'),
                assistant('child-final', 'child-turn', 'final_answer', 'COPIED RESULT', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'COPIED RESULT'),
            ]
            for ordinal, event in enumerate(child_events, 1):
                event['ordinal'] = ordinal + 10
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=child_events,
                parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'main',
                                         'subagent_history_start_ordinal': 12})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ownership' in warning.lower() for warning in report['warnings']))

    def test_mismatched_paginated_parent_does_not_fall_back_to_dual_log_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            path = self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('ct', 'rt', '/root'),
                    agent_message('a', '/root', '/root/child', 'ct', 'Message Type: NEW_TASK'),
                    assistant('f', 'ct', 'final_answer', 'RESULT', '2026-01-01T00:00:04Z'),
                    task_complete('ct', 'RESULT'),
                ], parent_side_assignment=False)
            values = [json.loads(line) for line in path.read_text().splitlines()]
            values[0]['payload'].update({'history_mode': 'paginated',
                                         'parent_thread_id': 'wrong-parent',
                                         'subagent_history_start_ordinal': 1})
            path.write_text(''.join(json.dumps(value) + '\n' for value in values))
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('No validated paginated child-history boundary' in warning
                                for warning in report['warnings']))

    def test_nested_tree_excludes_unrelated_sessions_and_preserves_agent_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='architect', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('child-assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                ])
            self.write_session(directory, 'grandchild.jsonl', 'grandchild', parent='child',
                agent_path='/root/child/grandchild', role='researcher', events=[
                    task_started('grand-turn', 'child-turn', '/root/child'),
                    agent_message('grand-assignment', '/root/child', '/root/child/grandchild', 'grand-turn', 'Message Type: NEW_TASK'),
                    agent_message('grand-reply', '/root/child/grandchild', '/root/child', 'grand-turn', 'Evidence summary.'),
                    assistant('grand-final', 'grand-turn', 'final_answer', 'Grandchild final.', '2026-01-01T00:00:06Z'),
                    task_complete('grand-turn', 'Grandchild final.', '2026-01-01T00:00:07Z'),
                ])
            self.write_session(directory, 'other.jsonl', 'other', parent='someone-else',
                agent_path='/root/unrelated', role='executor', events=[
                    assistant('unrelated', 'other-turn', 'final_answer', 'UNRELATED-SECRET', '2026-01-01T00:00:08Z'),
                    task_complete('other-turn', 'UNRELATED-SECRET'),
                ])
            report = self.collect(directory)
            self.assertEqual({session['id'] for session in report['sessions']}, {'main', 'child', 'grandchild'})
            grandchild = [m for m in report['messages'] if m['recording_session']['id'] == 'grandchild']
            self.assertEqual({m['speaker_kind'] for m in grandchild}, {'subagent'})
            self.assertEqual({m['depth'] for m in grandchild}, {2})
            self.assertTrue(any(m['text'] == 'Grandchild final.' and m['record_kind'] == 'child_result' for m in grandchild))
            self.assertNotIn('UNRELATED-SECRET', '\n'.join(m['text'] for m in report['messages']))

    def test_duplicate_interagent_event_id_coalesces_only_with_matching_identity_and_content(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                agent_message('same-id', '/root', '/root/child', 'root-turn', 'Exact text.'),
                record('event_msg', {'type': 'item_completed', 'item': {
                    'type': 'AgentMessage', 'id': 'same-id', 'author': '/root', 'recipient': '/root/child',
                    'content': [{'type': 'input_text', 'text': 'Exact text.'}]},
                    'internal_chat_message_metadata_passthrough': {'turn_id': 'root-turn'}}, '2026-01-01T00:00:03Z'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                ])
            report = self.collect(directory)
            matching = [m for m in report['messages'] if m['id'] == 'same-id']
            self.assertEqual(len(matching), 1)
            self.assertEqual(len(matching[0]['source_refs']), 2)

    def test_duplicate_agent_message_with_different_content_markers_is_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            image_message = record('event_msg', {'type': 'item_completed', 'item': {
                'type': 'AgentMessage', 'id': 'same-id', 'author': '/root', 'recipient': '/root/child',
                'content': [{'type': 'input_text', 'text': 'Exact text.'}, {'type': 'image'}]},
                'internal_chat_message_metadata_passthrough': {'turn_id': 'root-turn'}}, '2026-01-01T00:00:04Z')
            self.write_session(directory, 'main.jsonl', 'main', events=[
                agent_message('same-id', '/root', '/root/child', 'root-turn', 'Exact text.'), image_message,
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                ])

            report = self.collect(directory)
            matching = [m for m in report['messages'] if m['id'] == 'same-id']
            self.assertEqual(len(matching), 2)
            self.assertEqual({tuple(m['content_markers']) for m in matching}, {(), ('non_text:image',)})
            self.assertEqual([len(m['source_refs']) for m in matching], [1, 1])
            self.assertTrue(any('Conflicting content for trusted event id same-id' in warning
                                for warning in report['warnings']))

    def test_trusted_agent_event_id_collision_with_conflicting_text_warns_and_retains(self):
        with tempfile.TemporaryDirectory() as directory:
            conflicting = record('event_msg', {'type': 'item_completed', 'item': {
                'type': 'AgentMessage', 'id': 'collision', 'author': '/root', 'recipient': '/root/child',
                'content': [{'type': 'input_text', 'text': 'Different text.'}]},
                'internal_chat_message_metadata_passthrough': {'turn_id': 'root-turn'}}, '2026-01-01T00:00:04Z')
            self.write_session(directory, 'main.jsonl', 'main', events=[
                agent_message('collision', '/root', '/root/child', 'root-turn', 'Original text.'), conflicting,
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                ])
            report = self.collect(directory)
            messages = [m for m in report['messages'] if m['id'] == 'collision']
            self.assertEqual(len(messages), 2)
            self.assertEqual({m['text'] for m in messages}, {'Original text.', 'Different text.'})
            self.assertTrue(any('Conflicting content for trusted event id collision' in warning
                                for warning in report['warnings']))

    def test_identical_text_distinct_final_events_remain_separate_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                    assistant('final-a', 'child-turn', 'final_answer', 'Same result.', '2026-01-01T00:00:04Z'),
                    assistant('final-b', 'child-turn', 'final_answer', 'Same result.', '2026-01-01T00:00:05Z'),
                    task_complete('child-turn', 'Same result.'),
                ])
            report = self.collect(directory)
            finals = [m for m in report['messages'] if m['id'] in {'final-a', 'final-b'}]
            self.assertEqual(len(finals), 2)
            self.assertEqual({m['completion'] for m in finals}, {'not_proven'})
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            self.assertEqual(len(result['source_refs']), 1)
            self.assertEqual(result['source_refs'][0]['source_kind'], 'task_complete')

    def test_duplicate_interagent_event_id_in_different_turns_is_not_coalesced(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                agent_message('same-id', '/root', '/root/child', 'turn-one', 'Same text.'),
                agent_message('same-id', '/root', '/root/child', 'turn-two', 'Same text.'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child',
                role='executor', events=[task_started('ct', 'turn-one', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'ct', 'Message Type: NEW_TASK')])
            report = self.collect(directory)
            matching = [m for m in report['messages'] if m['id'] == 'same-id']
            self.assertEqual(len(matching), 2)
            self.assertEqual({m['turn_id'] for m in matching}, {'turn-one', 'turn-two'})

    def test_malformed_lines_report_partial_coverage_without_dropping_valid_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_session(directory, 'main.jsonl', 'main', events=[
                assistant('ok', 't', 'commentary', 'Readable event.', '2026-01-01T00:00:02Z')
            ])
            with path.open('a') as stream:
                stream.write('{malformed event\n')
            report = self.collect(directory)
            self.assertEqual(report['malformed_by_session']['main'], 1)
            self.assertEqual([m['text'] for m in report['messages']], ['Readable event.'])
            self.assertEqual(report['coverage'], 'partial')

    def test_file_order_is_preserved_when_timestamps_regress_and_truncation_counts_codepoints(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                assistant('later-time-first-line', 't1', 'commentary', 'A' * 1200 + '🦊', '2026-01-01T12:00:00Z'),
                assistant('earlier-time-second-line', 't2', 'commentary', 'second event', '2026-01-01T11:00:00Z'),
            ])
            report = self.collect(directory)
            root_messages = [m for m in report['messages'] if m['speaker_kind'] == 'main_agent']
            self.assertEqual([m['id'] for m in root_messages], ['later-time-first-line', 'earlier-time-second-line'])
            self.assertTrue(any('regress' in warning.lower() for warning in report['warnings']))
            rendered = scout.render_conversation(report, max_chars=1200)
            self.assertIn('original_chars=1201', rendered)
            self.assertNotIn('🦊', rendered)
            unlimited = scout.render_conversation(report, max_chars=0)
            self.assertIn('🦊', unlimited)

    def test_encrypted_agent_payload_is_marked_without_ciphertext_and_v1_tool_preview_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                record('event_msg', {'type': 'item_completed', 'turn_id': 'turn', 'item': {
                    'type': 'CollabAgentToolCall', 'tool': 'spawn_agent',
                    'receiver_thread_ids': ['child'], 'prompt': 'V1-TOOL-PREVIEW-SECRET'}}, '2026-01-01T00:00:01Z')
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'turn', '/root'),
                    agent_message('assign', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK', encrypted='ciphertext-secret'),
                    agent_message('reply', '/root/child', '/root', 'child-turn', 'Plain part.', encrypted='ciphertext-secret'),
                ])
            report = self.collect(directory)
            visible = '\n'.join(message['text'] for message in report['messages'])
            self.assertNotIn('V1-TOOL-PREVIEW-SECRET', visible)
            self.assertNotIn('ciphertext-secret', visible)
            self.assertIn('[encrypted payload unavailable', visible)
            self.assertTrue(any('spawn' in warning.lower() or 'tool' in warning.lower() for warning in report['warnings']))

    def test_user_encrypted_block_text_is_never_exposed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                record('event_msg', {'type': 'item_completed', 'turn_id': 't', 'item': {
                    'type': 'UserMessage', 'id': 'u-secret', 'content': [
                        {'type': 'text', 'text': 'Visible question.'},
                        {'type': 'encrypted_content', 'text': 'CIPHER-SECRET', 'encrypted_content': 'opaque'}]},
                    'internal_chat_message_metadata_passthrough': {'content_item_metadata': [{'provenance': {'type': 'user'}}]}},
                    '2026-01-01T00:00:01Z')
            ])
            report = self.collect(directory)
            serialized = json.dumps(report, ensure_ascii=False)
            compact = scout.render_conversation(report)
            self.assertIn('Visible question.', serialized)
            self.assertNotIn('CIPHER-SECRET', serialized)
            self.assertNotIn('CIPHER-SECRET', compact)
            self.assertIn('encrypted_content_unavailable', serialized)

    def test_user_encrypted_text_is_safe_for_all_transcript_event_shapes(self):
        shapes = [
            record('event_msg', {'type': 'user_message', 'id': 'u-event', 'turn_id': 't', 'message': [
                {'type': 'text', 'text': 'Visible event question.'},
                {'type': 'encrypted_content', 'text': 'CIPHER-SECRET', 'encrypted_content': 'opaque'}]}),
            record('response_item', {'type': 'message', 'id': 'u-response', 'role': 'user', 'turn_id': 't',
                'content': [{'type': 'text', 'text': 'Visible response question.'},
                            {'type': 'encrypted_content', 'text': 'CIPHER-SECRET', 'encrypted_content': 'opaque'}],
                'internal_chat_message_metadata_passthrough': {'content_item_metadata': [
                    {'provenance': {'type': 'user'}}]}}),
        ]
        for index, event in enumerate(shapes):
            with self.subTest(shape=event['type']), tempfile.TemporaryDirectory() as directory:
                self.write_session(directory, 'main.jsonl', 'main', events=[event])
                report = self.collect(directory)
                serialized = json.dumps(report, ensure_ascii=False)
                compact = scout.render_conversation(report)
                self.assertNotIn('CIPHER-SECRET', serialized)
                self.assertNotIn('CIPHER-SECRET', compact)

    def test_compact_marks_missing_and_invalid_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                assistant('invalid-time', 't1', 'commentary', 'Invalid timestamp.', 'not-a-time'),
                record('response_item', {'type': 'message', 'id': 'missing-time', 'role': 'assistant',
                    'phase': 'commentary', 'content': [{'type': 'output_text', 'text': 'Missing timestamp.'}]},
                    None),
            ])
            report = self.collect(directory)
            compact = scout.render_conversation(report)
            self.assertEqual(compact.count('at=[time unknown]'), 2)
            self.assertTrue(any('missing or invalid timestamps' in warning.lower() for warning in report['warnings']))

    def test_same_child_result_id_and_text_in_sibling_sessions_are_not_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root')
            for name, turn in [('child-a', 'turn-a'), ('child-b', 'turn-b')]:
                self.write_session(directory, f'{name}.jsonl', name, parent='main', agent_path=f'/root/{name}', role='executor', events=[
                    task_started(turn, 'root-turn', '/root'),
                    agent_message(f'assign-{name}', '/root', f'/root/{name}', turn, 'Message Type: NEW_TASK'),
                    assistant('same-result-id', turn, 'final_answer', 'Same result.', '2026-01-01T00:00:04Z'),
                    task_complete(turn, 'Same result.'),
                ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result' and m['text'] == 'Same result.']
            self.assertEqual(len(results), 2)
            self.assertEqual({m['recording_session']['id'] for m in results}, {'child-a', 'child-b'})

    def test_sequential_completion_windows_do_not_warn_for_later_confirmed_final(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root')
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('final-one', 'child-turn', 'final_answer', 'ONE', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'ONE', '2026-01-01T00:00:05Z'),
                assistant('final-two', 'child-turn', 'final_answer', 'TWO', '2026-01-01T00:00:06Z'),
                task_complete('child-turn', 'TWO', '2026-01-01T00:00:07Z'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual([m['text'] for m in results], ['ONE', 'TWO'])
            self.assertEqual([[ref['line'] for ref in m['source_refs']] for m in results], [[5], [7]])
            self.assertFalse(any('not promoted to a verified child result' in warning for warning in report['warnings']))
            self.assertFalse(any('not promoted to verified child results' in warning for warning in report['warnings']))

    def test_cli_json_keeps_full_text_and_rejects_explicit_max_chars(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                assistant('long', 't', 'commentary', 'Ж' * 1201, '2026-01-01T00:00:02Z')
            ])
            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    args = scout.build_parser().parse_args(['conversation', 'main', '--format', 'json'])
                    self.assertEqual(args.func(args), 0)
                report = json.loads(out.getvalue())
                self.assertEqual(len(next(m for m in report['messages'] if m['id'] == 'long')['text']), 1201)
                with contextlib.redirect_stderr(io.StringIO()):
                    args = scout.build_parser().parse_args(['conversation', 'main', '--format', 'json', '--max-chars', '12'])
                    self.assertEqual(args.func(args), 2)

    def test_index_only_root_reports_unavailable_session_log(self):
        with tempfile.TemporaryDirectory() as directory:
            report = self.collect(directory, 'missing', index={'missing': {'thread_name': 'Missing'}})
            self.assertIsNotNone(report)
            self.assertEqual(report['messages'], [])
            self.assertTrue(any('unavailable' in warning.lower() for warning in report['warnings']))

    def test_followup_turn_without_same_turn_assignment_is_unproven(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[
                assistant('parent-turn-record', 'parent-turn', 'commentary', 'Parent work.', '2026-01-01T00:00:01Z'),
                agent_message('followup-assignment', '/root', '/root/child', 'parent-turn', 'Please continue.')
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('followup', 'parent-turn', '/root'),
                agent_message('followup-msg', '/root/child', '/root', 'followup', 'Follow-up result.'),
                assistant('followup-final', 'followup', 'final_answer', 'Follow-up result.', '2026-01-01T00:00:04Z'),
                task_complete('followup', 'Follow-up result.'),
            ])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'followup-msg')
            self.assertEqual(message['ownership'], 'unknown')
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('ownership' in warning.lower() for warning in report['warnings']))

    def test_negated_continue_message_does_not_prove_followup_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[
                assistant('parent-turn-record', 'parent-turn', 'commentary', 'Parent work.', '2026-01-01T00:00:01Z'),
                agent_message('negated-followup', '/root', '/root/child', 'parent-turn', 'Do not continue this task.'),
            ])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('followup', 'parent-turn', '/root'),
                agent_message('followup-msg', '/root/child', '/root', 'followup', 'Unproven result.'),
                assistant('followup-final', 'followup', 'final_answer', 'Unproven result.', '2026-01-01T00:00:04Z'),
                task_complete('followup', 'Unproven result.'),
            ])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'followup-msg')
            self.assertEqual(message['ownership'], 'unknown')
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))

    def test_structured_task_complete_payload_is_never_stringified(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('safe-final', 'child-turn', 'final_answer', 'Safe child result.', '2026-01-01T00:00:04Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn',
                                     'last_agent_message': {'type': 'encrypted_content',
                                                            'encrypted_content': 'CIPHER-SECRET'}}),
            ])
            report = self.collect(directory)
            serialized = json.dumps(report, ensure_ascii=False)
            compact = scout.render_conversation(report)
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            self.assertEqual(result['text'], '[encrypted completion unavailable]')
            self.assertIn('encrypted_content_unavailable', result['content_markers'])
            self.assertIn('Safe child result.', compact)
            final = next(m for m in report['messages'] if m['id'] == 'safe-final')
            self.assertEqual(final['record_kind'], 'message')
            self.assertEqual(final['completion'], 'not_proven')
            self.assertTrue(any('not promoted to a verified child result' in warning
                                for warning in report['warnings']))
            self.assertNotIn('CIPHER-SECRET', serialized)
            self.assertNotIn('CIPHER-SECRET', compact)

    def test_final_after_completion_without_text_is_not_attributed_as_result(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                task_complete('child-turn', '', '2026-01-01T00:00:04Z'),
                assistant('late-final', 'child-turn', 'final_answer', 'Late unrelated final.', '2026-01-01T00:00:05Z'),
            ])
            report = self.collect(directory)
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            compact = scout.render_conversation(report)
            self.assertEqual(result['text'], '[completion message unavailable]')
            self.assertIn('Late unrelated final.', compact)
            late_final = next(m for m in report['messages'] if m['id'] == 'late-final')
            self.assertEqual(late_final['record_kind'], 'message')
            self.assertEqual(late_final['completion'], 'not_proven')
            self.assertTrue(any('after the last task_complete' in warning for warning in report['warnings']))

    def test_unreadable_conversation_log_reports_partial_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            with mock.patch.object(scout, 'read_conversation_events', return_value=([], 0, 'permission denied')):
                report = self.collect(directory)
            self.assertEqual(report['coverage'], 'partial')
            self.assertTrue(any('Could not read session main: permission denied' in w
                                for w in report['warnings']))

    def test_completion_before_task_started_and_assignment_is_not_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_complete('child-turn', 'Too early.'),
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('late-assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('unproven turn ownership' in warning for warning in report['warnings']))

    def test_matching_final_after_completion_is_not_a_source_ref(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                    task_complete('child-turn', 'Actual result.'),
                    assistant('late-final', 'child-turn', 'final_answer', 'Actual result.', '2026-01-01T00:00:07Z'),
                ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]['text'], 'Actual result.')
            self.assertEqual([ref['line'] for ref in results[0]['source_refs']], [4])
            self.assertTrue(any('after the last task_complete' in warning for warning in report['warnings']))

    def test_matching_parent_assignment_after_completion_cannot_verify_earlier_result(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', parent_side_assignment=False, events=[
                    task_started('child-turn', 'parent-turn', '/root'),
                    assistant('old-final', 'child-turn', 'final_answer', 'OLD', '2026-01-01T00:00:04Z'),
                    task_complete('child-turn', 'OLD'),
                    agent_message('matching-assignment', '/root', '/root/child', 'child-turn',
                                  'Message Type: NEW_TASK\nDo task B.'),
                ])
            parent_assignment = agent_message(
                'parent-task-b', '/root', '/root/child', 'parent-turn',
                'Message Type: NEW_TASK\nDo task B.')
            with (Path(directory) / 'main.jsonl').open('a') as stream:
                stream.write(json.dumps(parent_assignment) + '\n')
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('unproven' in warning.lower() for warning in report['warnings']))

    def test_opaque_only_task_complete_is_represented_without_leaking_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn',
                                     'last_agent_message': {'type': 'encrypted_content',
                                                            'encrypted_content': 'CIPHER-ONLY-SECRET'}}),
            ])
            report = self.collect(directory)
            serialized = json.dumps(report, ensure_ascii=False)
            compact = scout.render_conversation(report)
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            self.assertEqual(result['text'], '[encrypted completion unavailable]')
            self.assertIn('encrypted_content_unavailable', result['content_markers'])
            self.assertEqual(result['completion'], 'recorded_complete')
            self.assertIn('[encrypted completion unavailable]', compact)
            self.assertIn('Structured completion content unavailable', compact)
            self.assertNotIn('CIPHER-ONLY-SECRET', serialized)
            self.assertNotIn('CIPHER-ONLY-SECRET', compact)

    def test_missing_task_complete_text_is_represented_as_unavailable(self):
        for last_message in (None, '', 'missing'):
            with self.subTest(last_message=last_message), tempfile.TemporaryDirectory() as directory:
                self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
                payload = {'type': 'task_complete', 'turn_id': 'child-turn'}
                if last_message != 'missing':
                    payload['last_agent_message'] = last_message
                self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                    record('event_msg', payload),
                ])
                report = self.collect(directory)
                result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
                self.assertEqual(result['text'], '[completion message unavailable]')
                self.assertIn('content_unavailable', result['content_markers'])
                self.assertEqual(result['completion'], 'recorded_complete')
                self.assertTrue(any('completed without an available final message' in w for w in report['warnings']))
                self.assertIn('[completion message unavailable]', scout.render_conversation(report))

    def test_child_initiator_conflict_does_not_overwrite_known_parent_path(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/intruder'),
                agent_message('assignment', '/intruder', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                assistant('final', 'child-turn', 'final_answer', 'Unverified result.', '2026-01-01T00:00:04Z'),
                task_complete('child-turn', 'Unverified result.'),
            ])
            report = self.collect(directory)
            self.assertEqual(report['sessions'][0]['agent_path'], '/root')
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('Conflicting initiator path' in warning for warning in report['warnings']))

    def test_ambiguous_initiator_path_does_not_prove_child_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'sibling.jsonl', 'sibling', parent='main',
                agent_path='/root', role='executor', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('child-turn', 'root-turn', '/root'),
                    agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                    task_complete('child-turn', 'CHILD RESULT.'),
                ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('Ambiguous initiator path' in warning for warning in report['warnings']))

    def test_derived_initiator_path_collision_revokes_all_dependent_child_results(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'a.jsonl', 'a', parent='main', role='executor', events=[])
            self.write_session(directory, 'b.jsonl', 'b', parent='main', agent_path='/root/b', role='executor', events=[
                task_started('b-turn', 'main-turn', '/mystery'),
                agent_message('b-assignment', '/mystery', '/root/b', 'b-turn', 'Message Type: NEW_TASK'),
                task_complete('b-turn', 'B RESULT.'),
            ])
            self.write_session(directory, 'c.jsonl', 'c', parent='a', agent_path='/root/a/c', role='executor', events=[
                task_started('c-turn', 'a-turn', '/mystery'),
                agent_message('c-assignment', '/mystery', '/root/a/c', 'c-turn', 'Message Type: NEW_TASK'),
                task_complete('c-turn', 'C RESULT.'),
            ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(results, [])
            self.assertTrue(any('Ambiguous participant path' in warning for warning in report['warnings']))
            self.assertEqual(next(s for s in report['sessions'] if s['id'] == 'main')['agent_path'], '')
            self.assertEqual(next(s for s in report['sessions'] if s['id'] == 'a')['agent_path'], '')

    def test_conflicting_derived_parent_claims_are_global_ambiguities(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'a.jsonl', 'a', parent='main', agent_path='/a', role='executor', events=[
                task_started('a-turn', 'main-turn', '/x'),
                agent_message('a-assignment', '/x', '/a', 'a-turn', 'Message Type: NEW_TASK'),
                task_complete('a-turn', 'A RESULT.'),
            ])
            self.write_session(directory, 'b.jsonl', 'b', parent='main', agent_path='/b', role='executor', events=[
                task_started('b-turn', 'main-turn', '/y'),
                agent_message('b-assignment', '/y', '/b', 'b-turn', 'Message Type: NEW_TASK'),
                task_complete('b-turn', 'B RESULT.'),
            ])
            self.write_session(directory, 'c.jsonl', 'c', parent='main', role='executor', events=[])
            self.write_session(directory, 'd.jsonl', 'd', parent='c', agent_path='/c/d', role='executor', events=[
                task_started('d-turn', 'c-turn', '/x'),
                agent_message('d-assignment', '/x', '/c/d', 'd-turn', 'Message Type: NEW_TASK'),
                task_complete('d-turn', 'D RESULT.'),
            ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('Ambiguous participant path /x' in warning for warning in report['warnings']))

    def test_ambiguous_recipient_path_does_not_prove_child_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            for session_id in ('a', 'b'):
                self.write_session(directory, f'{session_id}.jsonl', session_id, parent='main',
                    agent_path='/root/shared', role='executor', events=[
                        task_started(f'{session_id}-turn', 'main-turn', '/root'),
                        agent_message(f'{session_id}-assignment', '/root', '/root/shared',
                            f'{session_id}-turn', 'Message Type: NEW_TASK'),
                        task_complete(f'{session_id}-turn', f'{session_id.upper()} RESULT.'),
                    ])
            report = self.collect(directory)
            results = [m for m in report['messages'] if m['record_kind'] == 'child_result']
            self.assertEqual(results, [])
            self.assertTrue(any('Ambiguous recipient path' in warning for warning in report['warnings']))

    def test_self_addressed_new_task_does_not_prove_unknown_parent_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('child-turn', 'root-turn', '/root/child'),
                agent_message('self-assignment', '/root/child', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                task_complete('child-turn', 'CHILD RESULT.'),
            ])
            report = self.collect(directory)
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))
            self.assertTrue(any('self-assigned' in warning for warning in report['warnings']))

    def test_unknown_participant_kept_when_other_party_is_in_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main')
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                agent_message('unknown-party', '/root/child', '/root/not-in-tree', 't', 'Relevant message.'),
                agent_message('unrelated-parties', '/other/one', '/other/two', 't', 'Must be omitted.'),
            ])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'unknown-party')
            self.assertEqual(message['speaker_kind'], 'subagent')
            self.assertEqual(message['recipient'], '/root/not-in-tree')
            self.assertTrue(any('unknown' in warning.lower() for warning in report['warnings']))
            self.assertNotIn('unrelated-parties', [m['id'] for m in report['messages']])
            self.assertTrue(any('neither participant' in warning.lower() for warning in report['warnings']))
            self.assertFalse(any('likely inherited' in warning.lower() for warning in report['warnings']))

    def test_unmapped_author_is_retained_as_unknown_speaker(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[
                agent_message('unknown-author', '/root/not-in-tree', '/root', 't', 'Unmapped author message.')])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('ct', 't', '/root'), agent_message('assign', '/root', '/root/child', 'ct', 'Message Type: NEW_TASK')])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'unknown-author')
            self.assertEqual(message['speaker_kind'], 'unknown')
            self.assertIsNone(message['speaker_session'])
            self.assertEqual(message['ownership'], 'unknown')

    def test_nested_grandchild_author_label_uses_resolved_speaker_not_recording_session(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main')
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='architect', events=[
                task_started('ct', 'rt', '/root'), agent_message('ca', '/root', '/root/child', 'ct', 'Message Type: NEW_TASK'),
            ])
            self.write_session(directory, 'grand.jsonl', 'grand', parent='child', agent_path='/root/child/grand', role='researcher', events=[
                task_started('gt', 'ct', '/root/child'), agent_message('ga', '/root/child', '/root/child/grand', 'gt', 'Message Type: NEW_TASK'),
                agent_message('speaker-is-parent', '/root/child', '/root', 'gt', 'Parent speaker reply.'),
            ])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'speaker-is-parent')
            self.assertEqual(message['speaker_session']['id'], 'child')
            self.assertIn('SUBAGENT architect depth=1', scout.render_conversation(report))

    def test_duplicate_cannot_invert_source_line_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root_duplicate = agent_message('dup', '/root', '/root/child', 't', 'Same.')
            root_duplicate['timestamp'] = '2026-01-01T00:00:01Z'
            self.write_session(directory, 'main.jsonl', 'main', events=[root_duplicate])
            self.write_session(directory, 'child.jsonl', 'child', parent='main', agent_path='/root/child', role='executor', events=[
                task_started('ct', 't', '/root'), agent_message('a', '/root', '/root/child', 'ct', 'Message Type: NEW_TASK'),
                agent_message('dup', '/root', '/root/child', 't', 'Same.'),
            ])
            report = self.collect(directory)
            child_refs = [m['source_refs'][0]['line'] for m in report['messages'] if any(r['session_id'] == 'child' for r in m['source_refs'])]
            self.assertEqual(child_refs, sorted(child_refs))
            self.assertTrue(any('duplicate' in warning.lower() and 'order' in warning.lower() for warning in report['warnings']))

    def test_user_mixed_text_and_image_retains_safe_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', events=[record('event_msg', {'type': 'item_completed', 'turn_id': 't', 'item': {
                'type': 'UserMessage', 'id': 'mixed', 'content': [{'type': 'text', 'text': 'Look at this'}, {'type': 'image'}]},
                'internal_chat_message_metadata_passthrough': {'content_item_metadata': [{'provenance': {'type': 'user'}}]}}, '2026-01-01T00:00:01Z')])
            report = self.collect(directory)
            message = next(m for m in report['messages'] if m['id'] == 'mixed')
            self.assertIn('non_text:image', message['content_markers'])

    def test_malformed_payload_shapes_are_skipped_and_counted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_session(directory, 'main.jsonl', 'main', events=[
                record('event_msg', 'not-an-object'), record('event_msg', ['not', 'an', 'object']),
                assistant('ok', 't', 'commentary', 'Still works.', '2026-01-01T00:00:03Z')])
            report = self.collect(directory)
            self.assertEqual(report['malformed_by_session']['main'], 2)
            self.assertIn('Still works.', [m['text'] for m in report['messages']])


if __name__ == '__main__':
    unittest.main()
