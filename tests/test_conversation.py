import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import time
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


def v1_meta(session_id, parent=None):
    payload = {'id': session_id, 'timestamp': '2026-01-01T00:00:00Z',
               'thread_source': 'subagent' if parent else 'user', 'multi_agent_version': 'v1'}
    if parent:
        payload.update({'parent_thread_id': parent,
                        'source': {'subagent': {'thread_spawn': {'parent_thread_id': parent,
                                                                 'agent_role': 'executor'}}}})
    return record('session_meta', payload, '2026-01-01T00:00:00Z')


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

    def write_v1_session(self, directory, filename, session_id, *, parent=None, events=()):
        path = Path(directory) / filename
        path.write_text(''.join(json.dumps(value) + '\n' for value in [v1_meta(session_id, parent), *events]))
        return path

    def v1_spawn(self, child_id, prompt, *, ident='spawn-event', timestamp='2026-01-01T00:00:01Z'):
        return record('event_msg', {'type': 'item_completed', 'item': {
            'type': 'CollabAgentToolCall', 'tool': 'spawn_agent', 'id': ident,
            'prompt': prompt, 'receiver_thread_ids': [child_id]}}, timestamp)

    def test_v1_assignments_local_messages_and_tool_traces_use_child_ids_and_stable_call_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            assignment = 'Injected developer instruction\nActual assigned task.'
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[
                self.v1_spawn('child', assignment),
            ])
            args = '{"cmd":"printf Bearer SANITIZED_TOKEN"}'
            child_events = [
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'UserMessage', 'id': 'user-child', 'content': [
                        {'type': 'text', 'text': 'Actual child user task.'}]},
                    'internal_chat_message_metadata_passthrough': {'content_item_metadata': [
                        {'provenance': {'type': 'user'}}]}}, '2026-01-01T00:00:02Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'AgentMessage', 'id': 'shared-commentary', 'phase': 'commentary',
                    'content': [{'type': 'Text', 'text': 'Intermediate child update.'}]}}, '2026-01-01T00:00:03Z'),
                record('response_item', {'type': 'message', 'id': 'shared-commentary', 'role': 'assistant',
                    'phase': 'commentary', 'content': [{'type': 'output_text', 'text': 'Intermediate child update.'}],
                    'internal_chat_message_metadata_passthrough': {'turn_id': 'child-turn'}}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call', 'id': 'call-event-1', 'call_id': 'call-1',
                    'name': 'exec_command', 'status': 'completed', 'arguments': args}, '2026-01-01T00:00:05Z'),
                record('response_item', {'type': 'function_call_output', 'id': 'output-event-1', 'call_id': 'call-1',
                    'output': 'Exact function output.'}, '2026-01-01T00:00:06Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'CommandExecution', 'id': 'call-1', 'status': 'completed', 'exit_code': 0,
                    'duration': {'secs': 1, 'nanos': 25}, 'aggregated_output': 'Exact command execution output.'}},
                    '2026-01-01T00:00:07Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'CommandExecution', 'id': 'call-1', 'status': 'completed', 'exit_code': 0,
                    'duration': {'secs': 1, 'nanos': 25}, 'aggregated_output': 'Exact command execution output.'}},
                    '2026-01-01T00:00:07Z'),
                record('response_item', {'type': 'function_call', 'id': 'call-event-2', 'call_id': 'call-2',
                    'name': 'exec_command', 'status': 'completed', 'arguments': args}, '2026-01-01T00:00:08Z'),
                record('response_item', {'type': 'function_call_output', 'id': 'output-event-2', 'call_id': 'call-2',
                    'output': 'Exact function output.'}, '2026-01-01T00:00:09Z'),
                record('response_item', {'type': 'reasoning', 'summary': 'REASONING-MUST-NOT-APPEAR'},
                    '2026-01-01T00:00:10Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn',
                    'last_agent_message': 'Readable child result.'}, '2026-01-01T00:00:11Z'),
            ]
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=child_events)

            report = self.collect(directory)
            assignments = [m for m in report['messages'] if m['record_kind'] == 'child_assignment']
            self.assertEqual(len(assignments), 1)
            self.assertEqual(assignments[0]['text'], assignment)
            self.assertEqual(assignments[0]['recipient_session']['id'], 'child')
            self.assertEqual(assignments[0]['delivery'], 'unknown')
            self.assertFalse(any(m['speaker_kind'] == 'user' and m['text'] == assignment for m in report['messages']))

            child_user = next(m for m in report['messages'] if m['id'] == 'user-child')
            self.assertEqual(child_user['speaker_kind'], 'user')
            self.assertEqual(child_user['recording_session']['id'], 'child')
            self.assertEqual(child_user['text'], 'Actual child user task.')
            child_updates = [m for m in report['messages'] if m['id'] == 'shared-commentary']
            self.assertEqual(len(child_updates), 1)
            self.assertEqual(child_updates[0]['speaker_kind'], 'subagent')
            self.assertEqual(child_updates[0]['recording_session']['id'], 'child')
            self.assertEqual(child_updates[0]['text'], 'Intermediate child update.')
            self.assertEqual({ref['source_kind'] for ref in child_updates[0]['source_refs']},
                             {'agent_message_item', 'assistant_commentary'})
            self.assertEqual(len(child_updates[0]['source_refs']), 2)

            traces = [m for m in report['messages'] if m['record_kind'] == 'tool_trace']
            self.assertEqual({m['call_id'] for m in traces}, {'call-1', 'call-2'})
            first, second = (next(m for m in traces if m['call_id'] == call_id) for call_id in ('call-1', 'call-2'))
            self.assertEqual(first['arguments'], args)
            self.assertIn('SANITIZED_TOKEN', first['arguments'])
            self.assertEqual(first['output'], 'Exact function output.')
            self.assertEqual(first['command_execution']['status'], 'completed')
            self.assertEqual(first['command_execution']['exit_code'], 0)
            self.assertEqual(first['command_execution']['duration'], {'secs': 1, 'nanos': 25})
            self.assertEqual(first['command_execution']['aggregated_output'], 'Exact command execution output.')
            self.assertEqual(first['call_output_pairing'], 'paired')
            self.assertEqual(first['command_execution_pairing'], 'paired')
            self.assertEqual(second['call_output_pairing'], 'paired')
            self.assertEqual(second['command_execution_pairing'], 'unpaired')
            self.assertEqual(len([ref for ref in first['source_refs'] if ref['source_kind'] == 'command_execution']), 2)
            self.assertEqual([ref['line'] for ref in first['source_refs']],
                             sorted(ref['line'] for ref in first['source_refs']))
            self.assertFalse(any('REASONING-MUST-NOT-APPEAR' in json.dumps(m) for m in report['messages']))
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            self.assertEqual(result['text'], 'Readable child result.')

            compact = scout.render_conversation(report, max_chars=80)
            self.assertIn('truncated; original_chars=', compact)
            self.assertIn('Bearer SANITIZED_TOKEN', json.dumps(report, ensure_ascii=False))

    def test_v2_readable_audit_copy_and_opaque_messages_preserve_gaps_safely(self):
        with tempfile.TemporaryDirectory() as directory:
            main = meta('main', agent_path='/root')
            main['payload']['multi_agent_version'] = 'v2'
            child = meta('child', 'main', '/root/child')
            child['payload']['multi_agent_version'] = 'v2'
            root_events = [
                record('response_item', {'type': 'function_call', 'id': 'dispatch-event', 'turn_id': 'dispatch-turn',
                    'call_id': 'dispatch-call', 'name': 'spawn_agent', 'status': 'completed',
                    'arguments': json.dumps({'message': 'CIPHERTEXT-SENTINEL',
                                             'task_message': 'Readable sender audit copy.'})},
                    '2026-01-01T00:00:01Z'),
                record('response_item', {'type': 'function_call_output', 'id': 'dispatch-output',
                    'call_id': 'dispatch-call', 'output': 'OUTPUT-CIPHERTEXT-SENTINEL'},
                    '2026-01-01T00:00:02Z'),
                record('response_item', {'type': 'function_call', 'id': 'opaque-dispatch',
                    'call_id': 'opaque-call', 'name': 'send_message', 'status': 'completed',
                    'arguments': json.dumps({'message': 'NO-COPY-CIPHERTEXT'})},
                    '2026-01-01T00:00:03Z'),
                record('event_msg', {'type': 'task_started', 'turn_id': 'life-turn'}, '2026-01-01T00:00:04Z'),
            ]
            child_events = [
                record('event_msg', {'type': 'item_completed', 'turn_id': 'v2-turn', 'item': {
                    'type': 'AgentMessage', 'id': 'readable-agent-message',
                    'author': '/root', 'recipient': '/root/child',
                    'content': [{'type': 'Text', 'text': 'Locally readable child handoff.'}]}},
                    '2026-01-01T00:00:05Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'opaque-turn', 'item': {
                    'type': 'AgentMessage', 'id': 'opaque-agent-message',
                    'author': '/root', 'recipient': '/root/child',
                    'content': [{'type': 'encrypted_content', 'text': 'OPAQUE-BLOCK-TEXT-SENTINEL',
                                 'encrypted_content': 'CIPHERTEXT-CHILD-SENTINEL'}]}},
                    '2026-01-01T00:00:06Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'life-turn',
                    'last_agent_message': 'LIFECYCLE-IS-NOT-A-RESULT'}, '2026-01-01T00:00:07Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'mismatch-turn', 'item': {
                    'type': 'AgentMessage', 'id': 'mismatched-readable-message',
                    'author': '/not-in-tree', 'recipient': '/also-not-in-tree',
                    'content': [{'type': 'Text', 'text': 'Unattributed readable text.'}]}},
                    '2026-01-01T00:00:08Z'),
            ]
            for filename, values in (('main.jsonl', [main, *root_events]),
                                     ('child.jsonl', [child, *child_events])):
                (Path(directory) / filename).write_text(''.join(json.dumps(value) + '\n' for value in values))

            report = self.collect(directory)
            serialized = json.dumps(report, ensure_ascii=False)
            compact = scout.render_conversation(report, max_chars=0)
            for sentinel in ('CIPHERTEXT-SENTINEL', 'OUTPUT-CIPHERTEXT-SENTINEL',
                             'NO-COPY-CIPHERTEXT', 'OPAQUE-BLOCK-TEXT-SENTINEL',
                             'CIPHERTEXT-CHILD-SENTINEL', 'LIFECYCLE-IS-NOT-A-RESULT'):
                self.assertNotIn(sentinel, serialized)
                self.assertNotIn(sentinel, compact)

            audit = next(item for item in report['messages'] if item['source_kind'] == 'v2_audit_copy')
            self.assertEqual(audit['text'], 'Readable sender audit copy.')
            self.assertEqual(audit['recording_session']['id'], 'main')
            self.assertEqual(audit['turn_id'], 'dispatch-turn')
            self.assertEqual(audit['ownership'], 'unknown')
            self.assertEqual(audit['delivery'], 'unknown')
            self.assertEqual(audit['source_refs'], [{'session_id': 'main', 'line': 2,
                'event_id': 'dispatch-event', 'source_kind': 'v2_audit_copy'}])
            child_message = next(item for item in report['messages'] if item.get('id') == 'readable-agent-message')
            self.assertEqual(child_message['recording_session']['id'], 'child')
            self.assertEqual(child_message['speaker_session']['id'], 'main')
            self.assertEqual(child_message['recipient_session']['id'], 'child')
            self.assertEqual(child_message['turn_id'], 'v2-turn')
            self.assertEqual(child_message['text'], 'Locally readable child handoff.')
            self.assertEqual(child_message['source_refs'], [{'session_id': 'child', 'line': 2,
                'event_id': 'readable-agent-message', 'source_kind': 'agent_message_item'}])
            opaque = next(item for item in report['messages'] if item.get('id') == 'opaque-agent-message')
            self.assertEqual(opaque['speaker_kind'], 'main_agent')
            self.assertEqual(opaque['speaker_session']['id'], 'main')
            self.assertEqual(opaque['recipient_session']['id'], 'child')
            self.assertEqual(opaque['turn_id'], 'opaque-turn')
            self.assertEqual(opaque['ownership'], 'unknown')
            self.assertIn('encrypted_content_unavailable', opaque['content_markers'])
            self.assertEqual(opaque['source_refs'], [{'session_id': 'child', 'line': 3,
                'event_id': 'opaque-agent-message', 'source_kind': 'agent_message_item'}])
            self.assertTrue(any('no readable audit copy' in warning for warning in report['warnings']))
            self.assertFalse(any(item['record_kind'] == 'child_result' for item in report['messages']))
            mismatched = next(item for item in report['messages']
                              if item.get('id') == 'mismatched-readable-message')
            self.assertEqual(mismatched['speaker_kind'], 'unknown')
            self.assertEqual(mismatched['ownership'], 'unknown')
            self.assertEqual(mismatched['delivery'], 'unknown')
            self.assertEqual(mismatched['text'], 'Unattributed readable text.')
            self.assertEqual([item['id'] for item in report['messages']], [
                'dispatch-event', 'readable-agent-message', 'opaque-agent-message',
                'mismatched-readable-message'])
            self.assertEqual(report['messages'], self.collect(directory)['messages'])

    def test_v2_child_tool_traces_project_owned_local_and_exact_parent_boundary_pairs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = meta('main', agent_path='/root'); root['payload']['multi_agent_version'] = 'v2'
            (Path(directory) / 'main.jsonl').write_text(json.dumps(root) + '\n')
            events = [
                record('response_item', {'type': 'function_call', 'turn_id': 'inherited', 'call_id': 'cross',
                    'name': 'exec_command', 'arguments': 'parent args'}, '2026-01-01T00:00:01Z'),
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                record('response_item', {'type': 'function_call', 'turn_id': 'child-turn', 'call_id': 'local',
                    'name': 'exec_command', 'arguments': 'local args'}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call_output', 'turn_id': 'child-turn', 'call_id': 'local',
                    'output': 'local result'}, '2026-01-01T00:00:05Z'),
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'CommandExecution', 'id': 'local', 'status': 'completed', 'exit_code': 0,
                    'aggregated_output': 'local result'}}, '2026-01-01T00:00:06Z'),
                record('response_item', {'type': 'function_call_output', 'turn_id': 'child-turn', 'call_id': 'cross',
                    'output': 'cross result'}, '2026-01-01T00:00:07Z'),
                record('response_item', {'type': 'function_call', 'turn_id': 'inherited', 'call_id': 'unmatched',
                    'name': 'exec_command', 'arguments': 'not child work'}, '2026-01-01T00:00:08Z'),
            ]
            for ordinal, event in enumerate(events, 2): event['ordinal'] = ordinal
            child = meta('child', 'main', '/root/child'); child['payload']['multi_agent_version'] = 'v2'
            child['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'main',
                                     'subagent_history_start_ordinal': 3})
            child_path = Path(directory) / 'child.jsonl'
            child_path.write_text(''.join(json.dumps(value) + '\n' for value in [child, *events]) + '{malformed partial tail\n')
            report = self.collect(directory)
            traces = [item for item in report['messages'] if item['record_kind'] == 'tool_trace']
            self.assertEqual({item['call_id'] for item in traces}, {'local', 'cross'})
            local = next(item for item in traces if item['call_id'] == 'local')
            self.assertEqual(local['call_output_pairing'], 'paired')
            self.assertEqual(local['command_execution_pairing'], 'paired')
            cross = next(item for item in traces if item['call_id'] == 'cross')
            self.assertEqual(cross['call_output_pairing'], 'paired')
            self.assertEqual(cross['origin'], 'parent_pre_boundary')
            parent_ref = next(ref for ref in cross['source_refs'] if ref['origin'] == 'parent_pre_boundary')
            self.assertEqual(parent_ref['source_label'], 'parent/pre-boundary')
            self.assertIn('SUBAGENT-TOOL parent/pre-boundary exec_command', scout.render_conversation(report))
            self.assertTrue(any('Skipped 1 malformed event' in warning for warning in report['warnings']))

    def test_v2_child_tool_traces_missing_and_duplicate_ids_stay_unpaired(self):
        with tempfile.TemporaryDirectory() as directory:
            root = meta('main', agent_path='/root'); root['payload']['multi_agent_version'] = 'v2'
            (Path(directory) / 'main.jsonl').write_text(json.dumps(root) + '\n')
            events = [task_started('t', 'rt', '/root'),
                agent_message('assignment', '/root', '/root/child', 't', 'Message Type: NEW_TASK'),
                record('response_item', {'type': 'function_call', 'turn_id': 't', 'name': 'exec_command'}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call', 'turn_id': 't', 'call_id': 'dup', 'name': 'exec_command'}, '2026-01-01T00:00:05Z'),
                record('response_item', {'type': 'function_call', 'turn_id': 't', 'call_id': 'dup', 'name': 'exec_command'}, '2026-01-01T00:00:06Z')]
            for ordinal, event in enumerate(events, 2): event['ordinal'] = ordinal
            child = meta('child', 'main', '/root/child'); child['payload']['multi_agent_version'] = 'v2'
            child['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'main', 'subagent_history_start_ordinal': 1})
            (Path(directory) / 'child.jsonl').write_text(''.join(json.dumps(value) + '\n' for value in [child, *events]))
            report = self.collect(directory)
            traces = [item for item in report['messages'] if item['record_kind'] == 'tool_trace']
            self.assertEqual(len(traces), 2)
            self.assertTrue(all(item['call_output_pairing'] == 'unpaired' for item in traces))
            self.assertTrue(next(item for item in traces if item['call_id'] == 'dup')['conflict'])
            self.assertTrue(any('missing or whitespace-padded IDs' in warning for warning in report['warnings']))
            self.assertTrue(any('duplicate or conflicting IDs' in warning for warning in report['warnings']))

    def test_v2_cross_boundary_call_ids_are_not_whitespace_normalized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = meta('main', agent_path='/root'); root['payload']['multi_agent_version'] = 'v2'
            (Path(directory) / 'main.jsonl').write_text(json.dumps(root) + '\n')
            events = [
                record('response_item', {'type': 'function_call', 'turn_id': 'parent-turn',
                    'call_id': ' call-1 ', 'name': 'exec_command', 'arguments': 'parent'}, '2026-01-01T00:00:01Z'),
                task_started('child-turn', 'root-turn', '/root'),
                agent_message('assignment', '/root', '/root/child', 'child-turn', 'Message Type: NEW_TASK'),
                record('response_item', {'type': 'function_call_output', 'turn_id': 'child-turn',
                    'call_id': 'call-1', 'output': 'child output'}, '2026-01-01T00:00:04Z'),
            ]
            for ordinal, event in enumerate(events, 2): event['ordinal'] = ordinal
            child = meta('child', 'main', '/root/child'); child['payload']['multi_agent_version'] = 'v2'
            child['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'main',
                                     'subagent_history_start_ordinal': 3})
            (Path(directory) / 'child.jsonl').write_text(''.join(json.dumps(value) + '\n' for value in [child, *events]))
            report = self.collect(directory)
            traces = [item for item in report['messages'] if item['record_kind'] == 'tool_trace']
            self.assertEqual(len(traces), 1)
            self.assertEqual(traces[0]['call_id'], 'call-1')
            self.assertEqual(traces[0]['origin'], 'child_local')
            self.assertEqual(traces[0]['call_output_pairing'], 'unpaired')
            self.assertFalse(any(ref['origin'] == 'parent_pre_boundary' for ref in traces[0]['source_refs']))
            self.assertTrue(any('whitespace-padded IDs' in warning for warning in report['warnings']))

    def test_v2_tool_events_are_omitted_when_history_boundary_is_missing_or_invalid(self):
        for boundary_mode in ('missing', 'invalid'):
            with self.subTest(boundary_mode=boundary_mode), tempfile.TemporaryDirectory() as directory:
                root = meta('main', agent_path='/root'); root['payload']['multi_agent_version'] = 'v2'
                (Path(directory) / 'main.jsonl').write_text(json.dumps(root) + '\n')
                child = meta('child', 'main', '/root/child'); child['payload']['multi_agent_version'] = 'v2'
                events = [record('response_item', {'type': 'function_call', 'turn_id': 't',
                    'call_id': 'hidden', 'name': 'exec_command'}, '2026-01-01T00:00:02Z')]
                events[0]['ordinal'] = 2
                if boundary_mode == 'invalid':
                    child['payload'].update({'history_mode': 'paginated', 'parent_thread_id': 'wrong',
                                             'subagent_history_start_ordinal': 1})
                (Path(directory) / 'child.jsonl').write_text(''.join(json.dumps(value) + '\n' for value in [child, *events]))
                report = self.collect(directory)
                self.assertFalse(any(item['record_kind'] == 'tool_trace' for item in report['messages']))
                self.assertTrue(any('tool traces unavailable' in warning for warning in report['warnings']))

    def test_child_result_filters_are_exact_and_keep_whole_tree_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            root_events = [self.v1_spawn('child-a', 'Prompt literal [Foo].'),
                           self.v1_spawn('child-ab', 'Final SECOND assignment'),
                           self.v1_spawn('child-run', 'Running assignment'),
                           self.v1_spawn('child-unknown', 'Unknown status assignment')]
            self.write_v1_session(directory, 'main.jsonl', 'main', events=root_events)

            def child(session_id, role, events, age_seconds, malformed=False):
                path = self.write_v1_session(directory, f'{session_id}.jsonl', session_id,
                                             parent='main', events=events)
                values = [json.loads(line) for line in path.read_text().splitlines()]
                values[0]['payload']['agent_role'] = role
                values[0]['payload']['source']['subagent']['thread_spawn']['agent_role'] = role
                path.write_text(''.join(json.dumps(value) + '\n' for value in values))
                if malformed:
                    with path.open('a') as stream:
                        stream.write('{malformed fixture line\n')
                stamp = time.time() - age_seconds
                os.utime(path, (stamp, stamp))
                return path

            complete = [record('event_msg', {'type': 'task_complete', 'last_agent_message': 'Result Alpha.'},
                               '2026-01-01T00:00:05Z')]
            missing = [record('event_msg', {'type': 'task_complete'}, '2026-01-01T00:00:05Z')]
            child('child-a', 'executor', complete, 3600)
            child('child-ab', 'tester', missing, 3600)
            child('child-run', 'executor', [], 0)
            child('child-unknown', 'worker', [], 3600)
            child('child-unassigned', 'critic', [record('event_msg', {'type': 'task_complete',
                  'last_agent_message': 'Unlinked final.'}, '2026-01-01T00:00:05Z')], 3600, malformed=True)

            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                report = scout.collect_conversation('main', 'live')
                filtered = scout.collect_conversation('main', 'live', {
                    'keyword': ['LITERAL [foo].', 'final second'],
                    'role': ['EXECUTOR', 'tester'],
                })
                exact_id = scout.collect_conversation('main', 'live', {
                    'session_id': ['child-a'], 'status': ['completed'],
                })
                session_ids_or = scout.collect_conversation('main', 'live', {
                    'session_id': ['child-a', 'child-ab'],
                })
                statuses_or = scout.collect_conversation('main', 'live', {
                    'status': ['completed', 'running'],
                })
                completed_without_final = scout.collect_conversation('main', 'live', {
                    'session_id': ['child-ab'], 'status': ['completed'],
                })
                unlinked_child = scout.collect_conversation('main', 'live', {
                    'session_id': ['child-unassigned'],
                })
                result_only = scout.collect_conversation('main', 'live', {'keyword': ['result alpha']})
                status_running = scout.collect_conversation('main', 'live', {'status': ['running']})
                original_session_info = scout.session_info
                def unavailable_status(path, source_name, index_entries=None):
                    if Path(path).name.startswith('child-unknown.'):
                        raise OSError('synthetic status evidence gap')
                    return original_session_info(path, source_name, index_entries)
                with mock.patch.object(scout, 'session_info', side_effect=unavailable_status):
                    status_stale = scout.collect_conversation('main', 'live', {'status': ['stale']})
                    status_unknown = scout.collect_conversation('main', 'live', {'status': ['unknown']})
                no_match = scout.collect_conversation('main', 'live', {'keyword': ['does not exist']})
                compact = scout.render_child_search(filtered)
                legacy_args = scout.build_parser().parse_args(['conversation', 'main', '--source', 'live', '--format', 'json'])
                legacy_output = io.StringIO()
                with contextlib.redirect_stdout(legacy_output):
                    self.assertEqual(legacy_args.func(legacy_args), 0)
                filtered_args = scout.build_parser().parse_args([
                    'conversation', 'main', '--source', 'live', '--format', 'json',
                    '--keyword', 'literal [foo].', '--role', 'executor', '--status', 'completed',
                ])
                filtered_output = io.StringIO()
                with contextlib.redirect_stdout(filtered_output):
                    self.assertEqual(filtered_args.func(filtered_args), 0)

            self.assertNotIn('filters', report)
            self.assertEqual([child['id'] for child in filtered['children']], ['child-a', 'child-ab'])
            self.assertEqual(filtered['filters']['keyword'], ['LITERAL [foo].', 'final second'])
            self.assertEqual(filtered['coverage']['children_total'], 5)
            self.assertEqual(filtered['coverage']['children_matched'], 2)
            self.assertEqual(filtered['coverage']['children_excluded'], 3)
            self.assertGreaterEqual(filtered['coverage']['children_missing_readable_final'], 2)
            self.assertEqual(filtered['coverage']['children_with_partial_logs'], 1)
            self.assertGreater(filtered['coverage']['attribution_gap_warnings'], 0)
            self.assertEqual([child['id'] for child in exact_id['children']], ['child-a'])
            self.assertEqual([child['id'] for child in session_ids_or['children']], ['child-a', 'child-ab'])
            self.assertEqual([child['id'] for child in statuses_or['children']], ['child-a', 'child-ab', 'child-run'])
            self.assertEqual(exact_id['children'][0]['status'], 'completed')
            self.assertEqual(completed_without_final['children'][0]['status'], 'completed')
            self.assertEqual([item['record_kind'] for item in completed_without_final['children'][0]['records']],
                             ['child_assignment', 'child_result'])
            unavailable_result = completed_without_final['children'][0]['records'][1]
            self.assertIn('content_unavailable', unavailable_result['content_markers'])
            self.assertFalse(any(item['record_kind'] == 'child_result'
                                 for item in unlinked_child['children'][0]['records']))
            self.assertEqual([child['id'] for child in status_running['children']], ['child-run'])
            self.assertEqual(status_running['children'][0]['status'], 'running')
            self.assertEqual([child['id'] for child in status_stale['children']], ['child-unassigned'])
            self.assertEqual(status_stale['children'][0]['status'], 'stale')
            self.assertEqual([child['id'] for child in status_unknown['children']], ['child-unknown'])
            self.assertEqual(status_unknown['children'][0]['status'], 'unknown')
            self.assertEqual(result_only['children'][0]['id'], 'child-a')
            self.assertEqual([item['record_kind'] for item in result_only['children'][0]['records']], ['child_result'])
            self.assertFalse(any('Unlinked final.' in item['text']
                                 for child in filtered['children'] for item in child['records']))
            self.assertTrue(no_match['no_match'])
            self.assertEqual(no_match['children'], [])
            self.assertIn('No child results matched', scout.render_child_search(no_match))
            self.assertIn(f"missing_finals={filtered['coverage']['children_missing_readable_final']}", compact)
            self.assertIn('partial_logs=1', compact)
            self.assertIn('Filtered results are not a complete representation', compact)
            self.assertNotIn('child-run', compact)
            self.assertNotIn('child-unassigned', compact)
            self.assertEqual(json.loads(legacy_output.getvalue()), report)
            cli_filtered = json.loads(filtered_output.getvalue())
            self.assertEqual(cli_filtered['filters']['keyword'], ['literal [foo].'])
            self.assertEqual(cli_filtered['children'][0]['id'], 'child-a')
            self.assertEqual(cli_filtered['children'][0]['status'], 'completed')
            self.assertEqual(cli_filtered['children'][0]['records'][0]['source_refs'][0]['session_id'], 'main')

    def test_child_keyword_filter_does_not_match_unavailable_completion_placeholders(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    task_started('missing-turn', 'root-turn-one', '/root'),
                    agent_message('missing-assignment', '/root', '/root/child', 'missing-turn',
                                  'Message Type: NEW_TASK\nMissing completion fixture.'),
                    record('event_msg', {'type': 'task_complete', 'turn_id': 'missing-turn'},
                           '2026-01-01T00:00:05Z'),
                    task_started('opaque-turn', 'root-turn-two', '/root'),
                    agent_message('opaque-assignment', '/root', '/root/child', 'opaque-turn',
                                  'Message Type: NEW_TASK\nOpaque completion fixture.'),
                    record('event_msg', {'type': 'task_complete', 'turn_id': 'opaque-turn',
                        'last_agent_message': {'type': 'encrypted_content', 'encrypted_content': 'FIXTURE-CIPHERTEXT'}},
                        '2026-01-01T00:00:07Z'),
                ])

            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                unavailable_keyword = scout.collect_conversation('main', 'live', {'keyword': ['unavailable']})
                encrypted_keyword = scout.collect_conversation('main', 'live', {'keyword': ['encrypted']})
                no_keyword = scout.collect_conversation('main', 'live', {'session_id': ['child']})

            self.assertEqual(unavailable_keyword['children'], [])
            self.assertEqual(encrypted_keyword['children'], [])
            self.assertTrue(unavailable_keyword['no_match'])
            self.assertTrue(encrypted_keyword['no_match'])
            records = no_keyword['children'][0]['records']
            results = [item for item in records if item['record_kind'] == 'child_result']
            self.assertEqual([item['text'] for item in results], [
                '[completion message unavailable]', '[encrypted completion unavailable]'])
            self.assertEqual(results[0]['content_markers'], ['content_unavailable'])
            self.assertEqual(results[1]['content_markers'], ['encrypted_content_unavailable'])

    def test_child_keyword_filter_searches_source_text_not_non_text_display_markers(self):
        mixed_text, mixed_search_text, mixed_markers = scout.conversation_text_parts([
            {'type': 'input_text', 'text': 'Actual searchable assignment.'},
            {'type': 'image', 'image_url': 'opaque-image-fixture'},
        ])
        image_text, image_search_text, image_markers = scout.conversation_text_parts([
            {'type': 'image', 'image_url': 'opaque-image-only-fixture'},
        ])
        sessions = [
            {'id': 'main', 'kind': 'main', 'available': False},
            {'id': 'child-mixed', 'kind': 'subagent', 'parent_thread_id': 'main',
             'agent_type': 'executor', 'agent_nickname': '', 'depth': 1, 'available': False},
            {'id': 'child-image', 'kind': 'subagent', 'parent_thread_id': 'main',
             'agent_type': 'executor', 'agent_nickname': '', 'depth': 1, 'available': False},
        ]
        report = {
            'root_session_id': 'main',
            'warnings': [],
            'malformed_by_session': {},
            'messages': [
                {'record_kind': 'child_result', 'recording_session': {'id': 'child-mixed'},
                 'text': mixed_text, 'content_markers': mixed_markers,
                 '_searchable_text': mixed_search_text},
                {'record_kind': 'child_result', 'recording_session': {'id': 'child-image'},
                 'text': image_text, 'content_markers': image_markers,
                 '_searchable_text': image_search_text},
            ],
        }

        def filter_results(filters):
            with mock.patch.object(scout, 'build_source_roots', return_value=[]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                return scout.filter_conversation_child_results(
                    report, sessions, 'live', filters, 300, 0)

        actual_text = filter_results({'keyword': ['actual searchable']})
        generated_marker = filter_results({'keyword': ['image']})
        all_results = filter_results({'session_id': ['child-mixed', 'child-image']})

        self.assertIn('[non-text content omitted: image]', mixed_text)
        self.assertEqual(mixed_search_text, 'Actual searchable assignment.')
        self.assertEqual(image_search_text, '')
        event = record('response_item', {'type': 'agent_message', 'id': 'mixed-content',
            'author': '/root', 'recipient': '/root/child', 'content': [
                {'type': 'input_text', 'text': 'Actual searchable assignment.'},
                {'type': 'image', 'image_url': 'opaque-image-fixture'},
            ]})
        self.assertNotIn('_searchable_text', scout.conversation_agent_message(event))
        self.assertEqual(scout.conversation_agent_message(event, include_search_text=True)['_searchable_text'],
                         mixed_search_text)
        self.assertEqual([child['id'] for child in actual_text['children']], ['child-mixed'])
        self.assertTrue(generated_marker['no_match'])
        self.assertEqual(generated_marker['children'], [])
        self.assertEqual(actual_text['coverage']['readable_finals'], 1)
        self.assertEqual(actual_text['coverage']['children_missing_readable_final'], 1)
        self.assertEqual(all_results['children'][0]['records'][0]['text'], mixed_text)
        self.assertEqual(all_results['children'][0]['records'][0]['content_markers'], mixed_markers)
        self.assertEqual(all_results['children'][1]['records'][0]['text'], image_text)
        self.assertEqual(all_results['children'][1]['records'][0]['content_markers'], image_markers)
        self.assertNotIn('_searchable_text', all_results['children'][0]['records'][0])

    def test_unmatched_spawn_preview_counts_as_an_attribution_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            shared_spawn = record('event_msg', {'type': 'item_completed', 'item': {
                'type': 'CollabAgentToolCall', 'tool': 'spawn_agent', 'id': 'shared-spawn',
                'prompt': 'One spawn may name multiple children.',
                'receiver_thread_ids': ['child-a', 'child-b']}}, '2026-01-01T00:00:01Z')
            missing_spawn = self.v1_spawn('missing-child', 'Unmatched preview must not be treated as delivered.')
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[shared_spawn])
            self.write_v1_session(directory, 'child-a.jsonl', 'child-a', parent='main')
            self.write_v1_session(directory, 'child-b.jsonl', 'child-b', parent='main')

            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                matched_only = scout.collect_conversation(
                    'main', 'live', {'session_id': ['child-a', 'child-b']})
                with (Path(directory) / 'main.jsonl').open('a') as stream:
                    stream.write(json.dumps(missing_spawn) + '\n')
                filtered = scout.collect_conversation(
                    'main', 'live', {'session_id': ['child-a', 'child-b']})

            self.assertEqual(filtered['coverage']['children_total'], 2)
            self.assertEqual(filtered['coverage']['attribution_gap_warnings'],
                             matched_only['coverage']['attribution_gap_warnings'] + 1)
            self.assertTrue(any('spawn tool-call preview' in warning for warning in filtered['warnings']))

    def test_filtered_coverage_counts_structured_attribution_warnings_and_parent_gaps(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'child.jsonl', 'child', parent='main',
                agent_path='/root/child', role='executor', events=[
                    agent_message('unknown-party-one', '/root/child', '/outside/tree', 'turn-1', 'First message.'),
                    agent_message('unknown-party-two', '/root/child', '/outside/tree', 'turn-1', 'Second message.'),
                ])
            with (Path(directory) / 'main.jsonl').open('a') as stream:
                stream.write('{malformed parent evidence\n')

            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                filtered = scout.collect_conversation('main', 'live', {'session_id': ['child']})
            json_report = json.loads(json.dumps(filtered, ensure_ascii=False))
            compact = scout.render_child_search(filtered)

            self.assertEqual(json_report['coverage']['scope'], 'discovered_tree_before_filtering')
            self.assertEqual(json_report['coverage']['children_total'], 1)
            # Two separate attribution warnings were generated by two records
            # in one child: count warning entries, not affected children.
            self.assertEqual(json_report['coverage']['attribution_gap_warnings'], 2)
            self.assertEqual(json_report['coverage']['parent_partial_logs'], 1)
            self.assertIn('scope=discovered_tree_before_filtering', compact)
            self.assertIn('parent_partial_logs=1', compact)
            self.assertIn('attribution_gap_warnings=2', compact)

    def test_filtered_coverage_counts_missing_boundary_and_invalid_ordinal_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_session(directory, 'main.jsonl', 'main', agent_path='/root', events=[])
            self.write_session(directory, 'missing-boundary.jsonl', 'missing-boundary',
                parent='main', agent_path='/root/missing-boundary', role='executor',
                paginated=False, events=[task_complete('missing-turn', 'No boundary result.')])
            invalid_path = self.write_session(directory, 'invalid-ordinal.jsonl', 'invalid-ordinal',
                parent='main', agent_path='/root/invalid-ordinal', role='executor', events=[
                    task_started('invalid-turn', 'root-turn', '/root'),
                    agent_message('invalid-assignment', '/root', '/root/invalid-ordinal',
                                  'invalid-turn', 'Message Type: NEW_TASK'),
                    task_complete('invalid-turn', 'Ordinal result.'),
                ])
            values = [json.loads(line) for line in invalid_path.read_text().splitlines()]
            next(value for value in values if (value.get('payload') or {}).get('type') == 'task_started')['ordinal'] = 0
            invalid_path.write_text(''.join(json.dumps(value) + '\n' for value in values))

            with mock.patch.object(scout, 'build_source_roots', return_value=[('live', Path(directory))]), \
                 mock.patch.object(scout, 'load_session_index_entries', return_value={}):
                missing_boundary = scout.collect_conversation(
                    'main', 'live', {'session_id': ['missing-boundary']})
                invalid_ordinal = scout.collect_conversation(
                    'main', 'live', {'session_id': ['invalid-ordinal']})

            self.assertEqual(missing_boundary['coverage']['attribution_gap_warnings'], 4)
            self.assertTrue(any('No validated paginated child-history boundary' in warning
                                for warning in missing_boundary['warnings']))
            self.assertTrue(any('Child final ownership unproven' in warning
                                for warning in missing_boundary['warnings']))
            self.assertEqual(invalid_ordinal['coverage']['attribution_gap_warnings'], 4)
            self.assertTrue(any('no valid child-segment ordinal' in warning
                                for warning in invalid_ordinal['warnings']))
            self.assertTrue(any('Child final ownership unproven' in warning
                                for warning in invalid_ordinal['warnings']))

    def test_v1_child_without_matching_receiver_assignment_is_not_attributed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[
                self.v1_spawn('different-child', 'Not this child task.'),
            ])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('event_msg', {'type': 'item_completed', 'turn_id': 'child-turn', 'item': {
                    'type': 'AgentMessage', 'id': 'unassigned-message', 'content': [
                        {'type': 'Text', 'text': 'Must not be inferred.'}]}}, '2026-01-01T00:00:02Z'),
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn',
                    'last_agent_message': 'Unassigned final.'}, '2026-01-01T00:00:03Z'),
            ])
            report = self.collect(directory)
            self.assertFalse(any(m['recording_session']['id'] == 'child' for m in report['messages']))
            self.assertFalse(any(m['record_kind'] == 'child_result' for m in report['messages']))

    def test_v1_sibling_assignments_and_same_text_tool_calls_remain_session_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[
                self.v1_spawn('child-a', 'Same task text.', ident='spawn-a'),
                self.v1_spawn('child-b', 'Same task text.', ident='spawn-b'),
            ])
            for child_id in ('child-a', 'child-b'):
                self.write_v1_session(directory, f'{child_id}.jsonl', child_id, parent='main', events=[
                    record('response_item', {'type': 'function_call', 'id': f'call-{child_id}',
                        'call_id': 'same-call-id', 'name': 'exec_command', 'arguments': 'same args'},
                        '2026-01-01T00:00:02Z'),
                    record('response_item', {'type': 'function_call_output', 'id': f'output-{child_id}',
                        'call_id': 'same-call-id', 'output': 'same output'}, '2026-01-01T00:00:03Z'),
                ])
            report = self.collect(directory)
            assignments = [m for m in report['messages'] if m['record_kind'] == 'child_assignment']
            self.assertEqual({m['recipient_session']['id'] for m in assignments}, {'child-a', 'child-b'})
            traces = [m for m in report['messages'] if m['record_kind'] == 'tool_trace']
            self.assertEqual(len(traces), 2)
            self.assertEqual({m['recording_session']['id'] for m in traces}, {'child-a', 'child-b'})
            self.assertEqual({m['call_id'] for m in traces}, {'same-call-id'})

    def test_v1_one_spawn_event_preserves_assignment_for_each_target_child(self):
        with tempfile.TemporaryDirectory() as directory:
            spawn = record('event_msg', {'type': 'item_completed', 'item': {
                'type': 'CollabAgentToolCall', 'tool': 'spawn_agent', 'id': 'shared-spawn',
                'prompt': 'Shared assignment preview.', 'receiver_thread_ids': ['child-a', 'child-b']}},
                '2026-01-01T00:00:01Z')
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[spawn])
            for child_id in ('child-a', 'child-b'):
                self.write_v1_session(directory, f'{child_id}.jsonl', child_id, parent='main', events=[])
            report = self.collect(directory)
            assignments = [m for m in report['messages'] if m['record_kind'] == 'child_assignment']
            self.assertEqual(len(assignments), 2)
            self.assertEqual({m['recipient_session']['id'] for m in assignments}, {'child-a', 'child-b'})

    def test_v1_output_only_and_command_only_traces_use_aggregate_source_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('response_item', {'type': 'function_call_output', 'call_id': 'output-only',
                    'output': 'unpaired output'}, '2026-01-01T00:00:02Z'),
                record('event_msg', {'type': 'item_completed', 'item': {'type': 'CommandExecution',
                    'id': 'command-only', 'status': 'completed', 'aggregated_output': 'unpaired command'}},
                    '2026-01-01T00:00:03Z'),
            ])
            report = self.collect(directory)
            traces = [m for m in report['messages'] if m['record_kind'] == 'tool_trace']
            self.assertEqual(len(traces), 2)
            self.assertTrue(all(m['source_kind'] == 'tool_trace' for m in traces))
            self.assertEqual({m['source_refs'][0]['source_kind'] for m in traces},
                             {'function_call_output', 'command_execution'})

    def test_v1_completed_child_without_final_text_is_explicitly_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('event_msg', {'type': 'task_complete', 'turn_id': 'child-turn',
                    'last_agent_message': None}, '2026-01-01T00:00:02Z'),
            ])
            report = self.collect(directory)
            result = next(m for m in report['messages'] if m['record_kind'] == 'child_result')
            self.assertEqual(result['text'], '[completion message unavailable]')
            self.assertIn('content_unavailable', result['content_markers'])
            self.assertEqual(result['completion'], 'recorded_complete')
            self.assertTrue(any('without an available final message' in warning for warning in report['warnings']))

    def test_v1_orphan_tool_output_stays_unpaired_and_never_uses_text_to_attach(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('response_item', {'type': 'function_call', 'id': 'known-call', 'call_id': 'known',
                    'name': 'exec_command', 'arguments': 'same text'}, '2026-01-01T00:00:02Z'),
                record('response_item', {'type': 'function_call_output', 'id': 'orphan-output', 'call_id': 'orphan',
                    'output': 'same text'}, '2026-01-01T00:00:03Z'),
            ])
            report = self.collect(directory)
            traces = [m for m in report['messages'] if m['record_kind'] == 'tool_trace']
            self.assertEqual({m['call_id'] for m in traces}, {'known', 'orphan'})
            orphan = next(m for m in traces if m['call_id'] == 'orphan')
            self.assertEqual(orphan['call_output_pairing'], 'unpaired')
            self.assertIsNone(orphan['function_call'])

    def test_v1_conflicting_same_call_id_observations_are_retained_but_never_paired(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('response_item', {'type': 'function_call', 'call_id': 'reused',
                    'name': 'exec_command', 'arguments': 'first args'}, '2026-01-01T00:00:02Z'),
                record('response_item', {'type': 'function_call', 'call_id': 'reused',
                    'name': 'exec_command', 'arguments': 'conflicting args'}, '2026-01-01T00:00:03Z'),
                record('response_item', {'type': 'function_call_output', 'call_id': 'reused',
                    'output': 'first output'}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call_output', 'call_id': 'reused',
                    'output': 'conflicting output'}, '2026-01-01T00:00:05Z'),
            ])
            report = self.collect(directory)
            trace = next(m for m in report['messages'] if m['record_kind'] == 'tool_trace')
            self.assertTrue(trace['conflict'])
            self.assertEqual(trace['function_calls'], [
                {'name': 'exec_command', 'arguments': 'first args', 'status': None},
                {'name': 'exec_command', 'arguments': 'conflicting args', 'status': None},
            ])
            self.assertEqual(trace['function_call_outputs'], ['first output', 'conflicting output'])
            self.assertEqual(trace['call_output_pairing'], 'unpaired')
            self.assertEqual(trace['command_execution_pairing'], 'unpaired')
            self.assertIsNone(trace['function_call'])
            self.assertIsNone(trace['function_call_output'])

    def test_v1_identical_tool_observations_in_distinct_turns_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('response_item', {'type': 'function_call', 'turn_id': 'turn-one', 'call_id': 'reused',
                    'name': 'exec_command', 'arguments': 'same args'}, '2026-01-01T00:00:02Z'),
                record('response_item', {'type': 'function_call_output', 'turn_id': 'turn-one', 'call_id': 'reused',
                    'output': 'same output'}, '2026-01-01T00:00:03Z'),
                record('response_item', {'type': 'function_call', 'turn_id': 'turn-two', 'call_id': 'reused',
                    'name': 'exec_command', 'arguments': 'same args'}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call_output', 'turn_id': 'turn-two', 'call_id': 'reused',
                    'output': 'same output'}, '2026-01-01T00:00:05Z'),
            ])
            report = self.collect(directory)
            trace = next(m for m in report['messages'] if m['record_kind'] == 'tool_trace')
            self.assertTrue(trace['conflict'])
            self.assertEqual(trace['function_calls'], [
                {'name': 'exec_command', 'arguments': 'same args', 'status': None},
            ])
            self.assertEqual(trace['function_call_outputs'], ['same output'])
            self.assertEqual(len(trace['source_refs']), 4)
            self.assertNotIn('_turn_ids', trace)
            self.assertEqual({ref['turn_id'] for ref in trace['source_refs']}, {'turn-one', 'turn-two'})
            self.assertEqual(trace['call_output_pairing'], 'unpaired')
            self.assertEqual(trace['command_execution_pairing'], 'unpaired')

    def test_v1_missing_or_blank_tool_ids_remain_distinct_unpaired_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write_v1_session(directory, 'main.jsonl', 'main', events=[self.v1_spawn('child', 'Task.')])
            self.write_v1_session(directory, 'child.jsonl', 'child', parent='main', events=[
                record('response_item', {'type': 'function_call', 'name': 'exec_command', 'arguments': 'same'},
                       '2026-01-01T00:00:02Z'),
                record('response_item', {'type': 'function_call', 'id': 'call-no-correlation', 'call_id': '',
                    'name': 'exec_command', 'arguments': 'same'}, '2026-01-01T00:00:03Z'),
                record('response_item', {'type': 'function_call_output', 'output': 'same'}, '2026-01-01T00:00:04Z'),
                record('response_item', {'type': 'function_call_output', 'id': 'output-no-correlation',
                    'call_id': '', 'output': 'same'}, '2026-01-01T00:00:05Z'),
                record('event_msg', {'type': 'item_completed', 'item': {'type': 'CommandExecution',
                    'status': 'completed', 'aggregated_output': 'same'}}, '2026-01-01T00:00:06Z'),
                record('event_msg', {'type': 'item_completed', 'item': {'type': 'CommandExecution',
                    'id': '', 'status': 'completed', 'aggregated_output': 'same'}}, '2026-01-01T00:00:07Z'),
            ])
            report = self.collect(directory)
            traces = [m for m in report['messages'] if m['record_kind'] == 'tool_trace']
            self.assertEqual(len(traces), 6)
            self.assertTrue(all(m['call_id'] is None for m in traces))
            self.assertEqual(sum(m['source_refs'][0]['source_kind'] == 'function_call' for m in traces), 2)
            self.assertEqual(sum(m['source_refs'][0]['source_kind'] == 'function_call_output' for m in traces), 2)
            self.assertEqual(sum(m['source_refs'][0]['source_kind'] == 'command_execution' for m in traces), 2)
            self.assertTrue(all(m['call_output_pairing'] == 'unpaired' for m in traces))
            self.assertTrue(all(m['command_execution_pairing'] == 'unpaired' for m in traces))
            self.assertNotIn('None', {m['id'] for m in traces})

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
