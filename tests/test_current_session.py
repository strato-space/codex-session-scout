import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
loader = importlib.machinery.SourceFileLoader("scout_current_session", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
scout = importlib.util.module_from_spec(spec)
loader.exec_module(scout)


def event(kind, payload, timestamp="2026-12-27T00:00:00Z"):
    return {"type": kind, "timestamp": timestamp, "payload": payload}


def session_meta(session_id, cwd, *, parent=None, role=None, timestamp="2026-12-27T00:00:00Z"):
    payload = {"id": session_id, "cwd": cwd, "timestamp": timestamp,
               "thread_source": "subagent" if parent else "user"}
    if parent:
        payload.update({"parent_thread_id": parent, "agent_role": role or "executor",
                        "source": {"subagent": {"thread_spawn": {
                            "parent_thread_id": parent, "agent_role": role or "executor"}}}})
    return event("session_meta", payload, timestamp)


def user_message(text, ident="user-1"):
    return event("event_msg", {"type": "item_completed", "item": {
        "type": "UserMessage", "id": ident,
        "content": [{"type": "text", "text": text}]}})


def assistant_message(text, phase="commentary", ident="assistant-1"):
    return event("response_item", {"type": "message", "role": "assistant", "phase": phase,
        "id": ident, "content": [{"type": "output_text", "text": text}]})


def write_session(root, session_id, cwd, events=(), *, parent=None, role=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"rollout-{session_id}.jsonl"
    lines = [session_meta(session_id, cwd, parent=parent, role=role), *events]
    path.write_text("".join(json.dumps(item) + "\n" for item in lines), encoding="utf-8")
    return path


def uuid7_at(timestamp):
    milliseconds = int(timestamp.timestamp() * 1000)
    value = (milliseconds << 80) | (7 << 76) | (2 << 62) | 0x123456789ABCDEF
    result = str(uuid.UUID(int=value))
    assert uuid.UUID(result).version == 7
    return result


def write_dated_session(root, session_id, created_at, cwd, events=(), *, parent=None, role=None):
    stamp = created_at.astimezone(timezone.utc)
    directory = Path(root) / stamp.strftime("%Y") / stamp.strftime("%m") / stamp.strftime("%d")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"rollout-{stamp.strftime('%Y-%m-%dT%H-%M-%S')}-{session_id}.jsonl"
    lines = [session_meta(session_id, cwd, parent=parent, role=role), *events]
    path.write_text("".join(json.dumps(item) + "\n" for item in lines), encoding="utf-8")
    return path


def tool_call(name, arguments, call_id="call-1"):
    return {"type": "response_item", "payload": {"type": "function_call", "name": name,
            "call_id": call_id, "arguments": json.dumps(arguments)}}


class CurrentSessionTests(unittest.TestCase):
    def run_identity(self, root, *, session_id=None, thread_id=None, cwd="/work", now=None):
        with mock.patch.object(scout, "build_source_roots", return_value=[("live", Path(root))]):
            return scout.lookup_current_session_identity(
                session_id=session_id, thread_id=thread_id, cwd=cwd,
                source="live", now=now or datetime.now(timezone.utc),
            )

    def test_exact_environment_ids_are_distinct_and_suppress_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            root_id = "abcdef01-1234-5678-90ab-abcdef012345"
            child_id = "abcdef02-1234-5678-90ab-abcdef012345"
            root = write_session(sessions, root_id, "/work", [user_message("start")])
            child = write_session(sessions, child_id, "/work", [], parent=root_id, role="executor")
            os.utime(root, (1_797_000_000, 1_797_000_000))
            os.utime(child, (1_797_000_001, 1_797_000_001))
            with mock.patch.object(Path, "rglob", side_effect=AssertionError("recursive path walk")), \
                 mock.patch.object(scout.os, "scandir", side_effect=AssertionError("directory enumeration")), \
                 mock.patch.object(scout, "iter_session_paths", side_effect=AssertionError("broad header scan")):
                result = self.run_identity(sessions, session_id=root_id, thread_id=child_id)

        self.assertEqual(result["root"]["provenance"], "CODEX_SESSION_ID")
        self.assertEqual(result["root"]["id"], root_id)
        self.assertEqual(result["root"]["record"]["agent_type"], "user")
        self.assertEqual(result["active_thread"]["provenance"], "CODEX_THREAD_ID")
        self.assertEqual(result["lookup"]["exact_path_lookup_status"], "resolved")
        self.assertEqual(result["active_thread"]["record"]["agent_type"], "executor")
        self.assertFalse(result["active_thread"]["restorable_target"])
        self.assertIsNone(result["cwd_leader_candidate"])
        self.assertFalse(result["lookup"]["optional_index_used"])

    def test_exact_v7_ids_resolve_dated_nested_rollouts_without_enumeration(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            created_at = datetime(2026, 12, 27, 8, 41, 12, tzinfo=timezone.utc)
            root_id = uuid7_at(created_at)
            thread_id = uuid7_at(created_at.replace(second=14))
            root_path = write_dated_session(sessions, root_id, created_at, "/work")
            child_path = write_dated_session(sessions, thread_id, created_at.replace(second=14), "/work",
                                             parent=root_id, role="executor")
            with mock.patch.object(Path, "rglob", side_effect=AssertionError("recursive path walk")), \
                 mock.patch.object(scout.os, "scandir", side_effect=AssertionError("directory enumeration")), \
                 mock.patch.object(scout, "iter_session_paths", side_effect=AssertionError("broad header scan")):
                result = self.run_identity(sessions, session_id=root_id, thread_id=thread_id)

        self.assertEqual(Path(result["root"]["record"]["path"]), root_path)
        self.assertEqual(Path(result["active_thread"]["record"]["path"]), child_path)
        self.assertEqual(result["root"]["id"], root_id)
        self.assertEqual(result["active_thread"]["id"], thread_id)
        self.assertFalse(result["lookup"]["fallback_used"])
        self.assertEqual(result["lookup"]["exact_path_lookup_status"], "resolved")

    def test_unsupported_exact_layout_is_unknown_without_tree_walk_or_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            root_id = "abcdef08-1234-5678-90ab-abcdef012345"
            thread_id = "abcdef09-1234-5678-90ab-abcdef012345"
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(Path, "rglob", side_effect=AssertionError("recursive path walk")), \
                 mock.patch.object(scout.os, "scandir", side_effect=AssertionError("directory enumeration")), \
                 mock.patch.object(scout, "iter_session_paths", side_effect=AssertionError("broad header scan")):
                result = scout.lookup_current_session_identity(session_id=root_id, thread_id=thread_id, cwd="/work")

        self.assertEqual(result["root"]["id"], root_id)
        self.assertEqual(result["active_thread"]["id"], thread_id)
        self.assertFalse(result["root"]["found_locally"])
        self.assertFalse(result["active_thread"]["found_locally"])
        self.assertEqual(result["lookup"]["exact_path_lookup_status"], "incomplete_unresolved")
        self.assertFalse(result["lookup"]["fallback_used"])
        self.assertTrue(any("no full scan was performed" in item for item in result["missing_or_unknown"]))

    def test_missing_id_gets_newest_user_leader_fallback_but_not_subagent(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            older = write_session(sessions, "older", "/work", [user_message("old")])
            newer = write_session(sessions, "newer", "/work", [user_message("new")])
            write_session(sessions, "child", "/work", [], parent="older", role="executor")
            write_session(sessions, "unrelated", "/elsewhere", [user_message("wrong cwd")])
            os.utime(older, (1_797_000_000, 1_797_000_000))
            os.utime(newer, (1_797_000_010, 1_797_000_010))
            result = self.run_identity(sessions, session_id="older", thread_id="")

        self.assertEqual(result["root"]["id"], "older")
        self.assertEqual(result["cwd_leader_candidate"]["id"], "newer")
        self.assertEqual(result["cwd_leader_candidate"]["provenance"], "cwd-latest Leader fallback")
        self.assertTrue(result["lookup"]["fallback_used"])
        self.assertFalse(result["root"]["id"] == result["cwd_leader_candidate"]["id"])
        self.assertTrue(any("CODEX_THREAD_ID is missing" in item for item in result["missing_or_unknown"]))

    def test_thread_only_retains_exact_thread_and_adds_leader_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            leader_id = "abcdef04-1234-5678-90ab-abcdef012345"
            child_id = "abcdef05-1234-5678-90ab-abcdef012345"
            leader = write_session(sessions, leader_id, "/work")
            child = write_session(sessions, child_id, "/work", [], parent=leader_id, role="executor")
            os.utime(leader, (1_797_000_000, 1_797_000_000))
            os.utime(child, (1_797_000_010, 1_797_000_010))
            result = self.run_identity(sessions, session_id="", thread_id=child_id)

        self.assertIsNone(result["root"])
        self.assertEqual(result["active_thread"]["id"], child_id)
        self.assertEqual(result["active_thread"]["record"]["agent_type"], "executor")
        self.assertFalse(result["active_thread"]["restorable_target"])
        self.assertEqual(result["cwd_leader_candidate"]["id"], leader_id)
        self.assertTrue(result["cwd_leader_candidate"]["restorable_target"])

    def test_equal_root_and_thread_ids_keep_separate_identity_labels(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            session_id = "abcdef03-1234-5678-90ab-abcdef012345"
            write_session(sessions, session_id, "/work", [user_message("same root and thread")])
            result = self.run_identity(sessions, session_id=session_id, thread_id=session_id)

        self.assertEqual(result["root"]["provenance"], "CODEX_SESSION_ID")
        self.assertEqual(result["active_thread"]["provenance"], "CODEX_THREAD_ID")
        self.assertEqual(result["root"]["id"], result["active_thread"]["id"])
        self.assertIsNone(result["cwd_leader_candidate"])

    def test_no_user_leader_does_not_fall_back_to_child_or_other_cwd(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            write_session(sessions, "root", "/other", [], parent="parent", role="executor")
            write_session(sessions, "user-elsewhere", "/elsewhere", [user_message("other")])
            result = self.run_identity(sessions, session_id="", thread_id="", cwd="/work")

        self.assertIsNone(result["cwd_leader_candidate"])
        self.assertTrue(any("No local agent_type=user Leader" in item for item in result["missing_or_unknown"]))

    def test_missing_selected_archive_root_makes_negative_fallback_unknown(self):
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp) / "sessions"
            archive = Path(temp) / "archived"
            write_session(live, "other-cwd", "/elsewhere", [user_message("not a match")])
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", live), ("archived", archive)]):
                result = scout.lookup_current_session_identity(session_id="", thread_id="", cwd="/work", source="all")

        self.assertIsNone(result["cwd_leader_candidate"])
        self.assertEqual(result["lookup"]["fallback_status"], "incomplete_coverage")
        self.assertTrue(any("no absence is inferred" in item for item in result["missing_or_unknown"]))
        self.assertTrue(result["lookup"]["coverage_by_source"]["archived"]["warnings"])

    def test_missing_selected_archive_root_preserves_positive_leader_as_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp) / "sessions"
            archive = Path(temp) / "archived"
            leader = write_session(live, "leader-candidate", "/work", [user_message("candidate")])
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", live), ("archived", archive)]):
                result = scout.lookup_current_session_identity(session_id="", thread_id="", cwd="/work", source="all")

        self.assertEqual(result["cwd_leader_candidate"]["id"], "leader-candidate")
        self.assertFalse(result["cwd_leader_candidate"]["restorable_target"])
        self.assertIsNone(result["restorable_target"])
        self.assertEqual(result["lookup"]["fallback_status"], "incomplete_coverage")
        self.assertTrue(any("prevents confirming it is the newest" in item
                            for item in result["missing_or_unknown"]))

    def test_incomplete_cwd_fallback_keeps_resolved_exact_root_as_restore_target(self):
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp) / "sessions"
            archive = Path(temp) / "archived"
            root_id = "abcdef10-1234-5678-90ab-abcdef012345"
            write_session(live, root_id, "/work", [user_message("exact root")])
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", live), ("archived", archive)]):
                result = scout.lookup_current_session_identity(session_id=root_id, thread_id="", cwd="/work", source="all")

        self.assertTrue(result["root"]["found_locally"])
        self.assertTrue(result["restorable_target"]["found_locally"])
        self.assertEqual(result["restorable_target"]["id"], root_id)
        self.assertFalse(result["cwd_leader_candidate"]["restorable_target"])
        self.assertEqual(result["lookup"]["fallback_status"], "incomplete_coverage")

    def test_incomplete_fallback_timeout_is_unknown_not_negative(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            root_id = "abcdef06-1234-5678-90ab-abcdef012345"
            write_session(sessions, root_id, "/work")
            fake_now = [100.0]
            observed_deadlines = []

            def timed_out(_source_roots, deadline, _on_error=None):
                observed_deadlines.append(deadline)
                fake_now[0] = deadline + 0.001
                if fake_now[0] >= deadline:
                    raise scout.FullTextTimeout()
                yield  # pragma: no cover - keep this a generator for the iterator contract

            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(scout.time, "monotonic", side_effect=lambda: fake_now[0]), \
                 mock.patch.object(scout, "iter_newest_first_session_paths", side_effect=timed_out):
                result = scout.lookup_current_session_identity(session_id=root_id, thread_id="", cwd="/work")

        self.assertEqual(observed_deadlines, [100.0 + 4.25])
        self.assertEqual(result["root"]["id"], root_id)
        self.assertTrue(result["root"]["found_locally"])
        self.assertIsNone(result["cwd_leader_candidate"])
        self.assertEqual(result["lookup"]["fallback_status"], "incomplete_timeout")
        self.assertTrue(any("timed out" in item and "no absence is inferred" in item
                            for item in result["missing_or_unknown"]))
        self.assertFalse(any("No local agent_type=user Leader" in item
                             for item in result["missing_or_unknown"]))

    def test_unreadable_fallback_record_keeps_negative_result_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            root_id = "abcdef07-1234-5678-90ab-abcdef012345"
            write_session(sessions, root_id, "/work")
            unreadable = sessions / "unreadable.jsonl"
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(scout, "iter_newest_first_session_paths", return_value=[("live", unreadable)]):
                result = scout.lookup_current_session_identity(session_id=root_id, thread_id="", cwd="/work")

        self.assertIsNone(result["cwd_leader_candidate"])
        self.assertEqual(result["lookup"]["fallback_status"], "incomplete_coverage")
        self.assertTrue(any("unreadable records" in item and "no absence is inferred" in item
                            for item in result["missing_or_unknown"]))

    def test_brief_selects_main_visible_messages_and_keeps_actions_separate_from_mentions(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            write_session(sessions, "root", "/work", [
                user_message("Please review scout-23.1, PR #33, and https://example.test/docs."),
                assistant_message("First main reply."),
                tool_call("exec_command", {"cmd": "bd show scout-23"}),
                event("response_item", {"type": "function_call_output", "call_id": "call-1",
                                         "output": "Read-only local result for scout-23"}),
                assistant_message("A plain note mentioning bd show scout-24 is not an invocation."),
                assistant_message("Latest commentary."),
                event("event_msg", {"type": "task_complete", "last_agent_message": "Latest commentary."}),
            ])
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(scout, "load_session_index_entries", return_value={}):
                brief = scout.current_session_brief("root", "live")

        self.assertEqual(brief["messages"]["first_user"]["text"], "Please review scout-23.1, PR #33, and https://example.test/docs.")
        self.assertEqual(brief["messages"]["first_main_agent_reply"]["text"], "First main reply.")
        self.assertEqual(brief["messages"]["latest_main_agent_message"]["text"], "Latest commentary.")
        self.assertTrue(brief["messages"]["no_final_answer_recorded"])
        beads = next(item for item in brief["references"] if item["kind"] == "beads_issue" and item["id"] == "scout-23")
        self.assertEqual(beads["classification"], "recorded_action")
        beads_mention = next(item for item in brief["references"] if item["kind"] == "beads_issue" and item["id"] == "scout-24")
        self.assertEqual(beads_mention["classification"], "mention")
        pr_ref = next(item for item in brief["references"] if item["kind"] == "pull_request" and item["id"] == "33")
        self.assertEqual(pr_ref["classification"], "mention")
        self.assertEqual(brief["links"][0]["url"], "https://example.test/docs")
        self.assertTrue(brief["actions"][0]["invocation_recorded"])
        self.assertEqual(brief["actions"][0]["outcome"], "not_inferred")
        root_coverage = next(item for item in brief["coverage"]["message_and_tool_sources"]
                             if item["session_id"] == "root")
        self.assertEqual(root_coverage["source"], "live")
        self.assertEqual(root_coverage["record_kind_counts"]["message_text"], 4)
        self.assertEqual(root_coverage["record_kind_counts"]["tool_invocation"], 1)
        self.assertEqual(root_coverage["record_kind_counts"]["tool_result"], 1)
        self.assertGreaterEqual(root_coverage["record_kind_counts"]["opaque_record"], 1)
        self.assertEqual(root_coverage["record_kind_counts"]["unreadable_record"], 0)

    def test_brief_counts_malformed_records_as_unreadable_coverage(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            root = write_session(sessions, "root", "/work", [user_message("Please inspect scout-23")])
            with root.open("a", encoding="utf-8") as stream:
                stream.write("{malformed json\n")
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(scout, "load_session_index_entries", return_value={}):
                brief = scout.current_session_brief("root", "live")

        root_coverage = brief["coverage"]["message_and_tool_sources"][0]
        self.assertEqual(root_coverage["status"], "partial")
        self.assertEqual(root_coverage["malformed_records"], 1)
        self.assertEqual(root_coverage["record_kind_counts"]["unreadable_record"], 1)

    def test_final_answer_is_preferred_and_child_text_is_not_main_reply(self):
        with tempfile.TemporaryDirectory() as temp:
            sessions = Path(temp) / "sessions"
            write_session(sessions, "root", "/work", [
                user_message("User request."),
                assistant_message("Main commentary."),
                assistant_message("Completed response.", "final_answer", "final-1"),
                event("event_msg", {"type": "task_complete", "last_agent_message": "Completed response."}),
            ])
            write_session(sessions, "child", "/work", [assistant_message("Child-only commentary.")],
                          parent="root", role="executor")
            with mock.patch.object(scout, "build_source_roots", return_value=[("live", sessions)]), \
                 mock.patch.object(scout, "load_session_index_entries", return_value={}):
                brief = scout.current_session_brief("root", "live")

        self.assertEqual(brief["messages"]["latest_answer"]["text"], "Completed response.")
        self.assertEqual(brief["messages"]["final_answer"]["phase"], "final_answer")
        self.assertFalse(brief["messages"]["no_final_answer_recorded"])
        self.assertNotEqual(brief["messages"]["latest_main_agent_message"]["text"], "Child-only commentary.")
        child_coverage = next(item for item in brief["coverage"]["message_and_tool_sources"]
                              if item["session_id"] == "child")
        self.assertEqual(child_coverage["record_kind_counts"]["message_text"], 1)
        self.assertEqual(child_coverage["source"], "live")

    def test_parser_exposes_current_session_text_and_json(self):
        parser = scout.build_parser()
        text_args = parser.parse_args(["current-session", "--source", "live"])
        json_args = parser.parse_args(["current-session", "--source", "all", "--format", "json"])
        self.assertEqual(text_args.command, "current-session")
        self.assertEqual(text_args.format, "text")
        self.assertEqual(json_args.format, "json")


if __name__ == "__main__":
    unittest.main()
