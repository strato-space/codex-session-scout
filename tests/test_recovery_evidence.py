import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
loader = importlib.machinery.SourceFileLoader("recovery_scout", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
scout = importlib.util.module_from_spec(spec)
loader.exec_module(scout)


def ev(name, turn="turn-a", **fields):
    payload = {"type": name, **fields}
    if turn is not None:
        payload["turn_id"] = turn
    return {"type": "event_msg", "timestamp": "2026-12-13T01:00:00Z", "payload": payload}


def wrapper(text, *, session="target-session", turn="turn-a", source_ref="target.jsonl:7"):
    return {
        "target_session_id": session,
        "turn_id": turn,
        "source_kind": "session_log",
        "source_ref": source_ref,
        "timestamp": "2026-12-13T01:00:00Z",
        "raw_excerpt": text,
    }


def history(session="operator-session", records=None, coverage="complete"):
    return {"operator_session_id": session, "source": "scout_fetch",
            "source_ref": f"codex-session-scout fetch {session} --format json",
            "coverage": coverage, "searched": True, "records": records or []}


class RecoveryEvidenceTests(unittest.TestCase):
    def scan(self, events, malformed=False):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            lines = [json.dumps(event) for event in events]
            if malformed:
                lines.insert(1, "{broken")
            path.write_text("\n".join(lines) + "\n")
            return scout.recovery_evidence(path, "target-session")

    def retry(self, evidence, *, now=None, current=None, prior=None, searched=True, **kwargs):
        return scout.recovery_action_gate(
            "retry", "target-session", "turn-a", evidence,
            now=now or datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc),
            operator_history=current if current is not None else history(),
            prior_histories=prior or [], prior_history_search_complete=searched, **kwargs,
        )

    def test_large_recovery_log_uses_partial_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text('{"padding":"' + 'x' * 1000 + '"}\n' +
                            json.dumps(ev("task_started")) + "\n" +
                            json.dumps(ev("task_failed")) + "\n")
            with mock.patch.object(scout, "RECOVERY_READ_LIMIT", 400):
                report = scout.recovery_evidence(path, "target-session")
            self.assertEqual(report["coverage"]["status"], "partial")
            self.assertEqual(report["latest_turn_id"], "turn-a")
            self.assertEqual(report["latest_failure"]["line_basis"], "tail_relative")

    def test_quota_reset_forms_preserve_reset(self):
        for excerpt in (
            "usage limit reset at 2026-12-13T02:00:00Z",
            "QUOTA LIMIT resets at 2026-12-13T02:00:00+02:00",
            "usage limit reset: 2026-12-13T02:00:00.123Z",
            "quota limit reset=2026-12-13T02:00:00-05:00",
            "quota limit reset 2026-12-13T02:00:00Z",
        ):
            with self.subTest(excerpt=excerpt):
                observation = scout.classify_recovery_excerpt(wrapper(excerpt))[0]
                self.assertEqual(observation["kind"], "quota_limit")
                self.assertEqual(observation["reset_at"], scout._RESET_TIMESTAMP.search(excerpt).group("value"))

    def test_positive_quota_with_invalid_reset_stays_explicitly_unresolved(self):
        for excerpt in (
            "usage limit",
            "quota limit reset in 2 hours",
            "quota limit reset at tomorrow",
            "quota limit reset at 2026-02-31T02:00:00Z",
            "quota limit at 2026-12-13T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z reset at 2026-12-13T03:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z and 2026-12-13T03:00:00Z",
            'quota limit "reset at 2026-12-13T02:00:00Z"',
            "quota limit with no reset at 2026-12-13T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z (contradictory)",
            "quota limit reset at 2026-12-13T02:00:00Z not valid",
            "quota limit reset at 2026-12-13T02:00:00Z invalid",
            "quota limit reset at 2026-12-13T02:00:00Z not true",
            "quota limit reset at 2026-12-13T02:00:00Z uncertain",
            "quota limit reset at 2026-12-13T02:00:00Z unknown",
            "quota limit reset at 2026-12-13T02:00:00Z not confirmed",
            "quota limit reset at 2026-12-13T02:00:00Z unconfirmed",
            "quota limit reset at 2026-12-13T02:00:00Z not verified",
            "quota limit reset at 2026-12-13T02:00:00Z unverified",
            "quota limit reset at 2026-12-13T02:00:00Z unreliable",
            "quota limit reset at 2026-12-13T02:00:00Z not trustworthy",
            "quota limit reset at 2026-12-13T02:00:00Z ambiguous",
            "quota limit reset at 2026-12-13T02:00:00Z false",
            "quota limit reset at 2026-12-13T02:00:00Z incorrect",
            "quota limit reset at 2026-12-13T02:00:00Z not actually true",
            "quota limit reset at 2026-12-13T02:00:00Z questionable",
            "quota limit reset at 2026-12-13T02:00:00Z untrue",
            "quota limit reset at 2026-12-13T02:00:00Z disputed",
            "quota limit reset at 2026-12-13T02:00:00Z not the case",
            "quota limit reset at 2026-12-13T02:00:00Z unsubstantiated",
            "quota limit reset at 2026-12-13T02:00:00Z not available",
            "quota limit reset at 2026-12-13T02:00:00Z unavailable",
            "quota limit reset at 2026-12-13T02:00:00Z not established",
            "quota limit reset at 2026-12-13T02:00:00Z unestablished",
            "quota limit reset at 2026-12-13T02:00:00Z not present",
            "quota limit reset at 2026-12-13T02:00:00Z not provided",
            "quota limit reset at 2026-12-13T02:00:00Z not specified",
            "quota limit reset at 2026-12-13T02:00:00Z not yet available",
            "quota limit reset at 2026-12-13T02:00:00Z not currently available",
            "quota limit reset at 2026-12-13T02:00:00Z may not be available",
            "quota limit reset at 2026-12-13T02:00:00Z might not yet be available",
            "quota limit reset at 2026-12-13T02:00:00Z could not currently be established",
            "quota limit reset at 2026-12-13T02:00:00Z not necessarily available",
            "quota limit reset at 2026-12-13T02:00:00Z not definitively available",
        ):
            with self.subTest(excerpt=excerpt):
                observation = scout.classify_recovery_excerpt(wrapper(excerpt))[0]
                self.assertEqual(observation["kind"], "quota_unresolved")
                self.assertIsNone(observation["reset_at"])

    def test_quoted_or_negated_quota_phrase_remains_unknown_not_quota(self):
        for excerpt in (
            "limit reset at 2026-12-13T02:00:00Z",
            "not a quota limit reset at 2026-12-13T02:00:00Z",
            "service did not report quota limit reset at 2026-12-13T02:00:00Z",
            "'quota limit' reset at 2026-12-13T02:00:00Z",
        ):
            with self.subTest(excerpt=excerpt):
                self.assertEqual(scout.classify_recovery_excerpt(wrapper(excerpt))[0]["kind"], "unknown")

    def test_http_403_requires_status_and_html_in_same_evidence_item(self):
        for status in ("HTTP 403", "HTTP/1.0 403", "HTTP/1.1 403"):
            observation = scout.classify_recovery_excerpt(wrapper(status + "\n<!DOCTYPE html><html>blocked"))[0]
            self.assertEqual(observation["kind"], "http_403_html")
            self.assertEqual(observation["cause"], "unknown")
            self.assertFalse(observation["retry_eligible"])
        for excerpt in ("403 Forbidden\n<html>blocked", "<html>403 only"):
            self.assertEqual(scout.classify_recovery_excerpt(wrapper(excerpt))[0]["kind"], "unknown")
        self.assertEqual(scout.classify_recovery_excerpt(wrapper("HTTP/1.1 403 Forbidden"))[0]["kind"], "http_403_unknown")

    def test_403_retry_requires_same_source_transient_and_non_auth_markers(self):
        ambiguous = wrapper("HTTP/1.1 403 Forbidden\n<html>edge denied")
        unrelated = wrapper("communication interrupted and not auth-related", source_ref="other.jsonl:8")
        gate = self.retry([ambiguous, unrelated])
        self.assertFalse(gate["eligible"])
        self.assertIn("403 HTML", gate["reason"])
        combined = wrapper("HTTP/1.1 403 Forbidden\n<html>communication interrupted; not auth-related")
        item = scout.classify_recovery_excerpt(combined)[0]
        self.assertTrue(item["retry_eligible"])
        gate = self.retry([combined])
        self.assertTrue(gate["eligible"])
        self.assertEqual(gate["retry_reason"], "http_403_transient_non_auth")

    def test_ambiguous_403_stays_unknown_and_blocks_after_quota_reset(self):
        quota = wrapper("usage limit resets at 2026-12-13T00:00:00Z", source_ref="quota.jsonl:1")
        denied = wrapper("HTTP 403\n<html>edge denied", source_ref="denied.jsonl:2")
        gate = self.retry([quota, denied])
        self.assertFalse(gate["eligible"])
        self.assertIn("independent", gate["reason"])
        bare_status = wrapper("HTTP 403 Forbidden", source_ref="bare.jsonl:3")
        self.assertFalse(self.retry([quota, bare_status])["eligible"])

    def test_conflicting_quota_resets_and_unknown_clock_block(self):
        evidence = [wrapper("usage limit reset at 2026-12-13T02:00:00Z", source_ref="a:1"),
                    wrapper("quota limit reset at 2026-12-13T03:00:00Z", source_ref="b:2")]
        self.assertFalse(self.retry(evidence)["eligible"])
        self.assertFalse(self.retry([evidence[0]], now=datetime(2026, 12, 13, 2, 0))["eligible"])

    def test_quota_reset_boundary_before_equal_after(self):
        evidence = [wrapper("usage limit reset at 2026-12-13T02:00:00Z")]
        before = self.retry(evidence, now=datetime(2026, 12, 13, 1, 59, tzinfo=timezone.utc))
        equal = self.retry(evidence, now=datetime(2026, 12, 13, 2, 0, tzinfo=timezone.utc))
        after = self.retry(evidence, now=datetime(2026, 12, 13, 2, 1, tzinfo=timezone.utc))
        self.assertFalse(before["eligible"])
        self.assertTrue(equal["eligible"])
        self.assertTrue(after["eligible"])

    def test_quota_reset_time_blocks_otherwise_eligible_403_retry(self):
        quota = wrapper("usage limit reset at 2026-12-13T02:00:00Z", source_ref="quota.jsonl:1")
        transient_403 = wrapper("HTTP 403\n<html>communication interrupted; non-auth", source_ref="403.jsonl:1")
        result = self.retry([quota, transient_403], now=datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc))
        self.assertFalse(result["eligible"])

    def test_positive_quota_with_unresolved_reset_blocks_communication_retry(self):
        for unresolved in (
            "usage limit",
            "quota limit reset in 2 hours",
            "quota limit reset at tomorrow",
            "quota limit reset at 2026-02-31T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z reset at 2026-12-13T03:00:00Z",
            'quota limit "reset at 2026-12-13T02:00:00Z"',
            "quota limit with no reset at 2026-12-13T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z (contradictory)",
            "quota limit reset at 2026-12-13T02:00:00Z not valid",
            "quota limit reset at 2026-12-13T02:00:00Z invalid",
            "quota limit reset at 2026-12-13T02:00:00Z not true",
            "quota limit reset at 2026-12-13T02:00:00Z uncertain",
            "quota limit reset at 2026-12-13T02:00:00Z unknown",
            "quota limit reset at 2026-12-13T02:00:00Z not confirmed",
            "quota limit reset at 2026-12-13T02:00:00Z unconfirmed",
            "quota limit reset at 2026-12-13T02:00:00Z not verified",
            "quota limit reset at 2026-12-13T02:00:00Z unverified",
            "quota limit reset at 2026-12-13T02:00:00Z unreliable",
            "quota limit reset at 2026-12-13T02:00:00Z not trustworthy",
            "quota limit reset at 2026-12-13T02:00:00Z ambiguous",
            "quota limit reset at 2026-12-13T02:00:00Z false",
            "quota limit reset at 2026-12-13T02:00:00Z incorrect",
            "quota limit reset at 2026-12-13T02:00:00Z not actually true",
            "quota limit reset at 2026-12-13T02:00:00Z questionable",
            "quota limit reset at 2026-12-13T02:00:00Z untrue",
            "quota limit reset at 2026-12-13T02:00:00Z disputed",
            "quota limit reset at 2026-12-13T02:00:00Z not the case",
            "quota limit reset at 2026-12-13T02:00:00Z unsubstantiated",
            "quota limit reset at 2026-12-13T02:00:00Z not available",
            "quota limit reset at 2026-12-13T02:00:00Z unavailable",
            "quota limit reset at 2026-12-13T02:00:00Z not established",
            "quota limit reset at 2026-12-13T02:00:00Z unestablished",
            "quota limit reset at 2026-12-13T02:00:00Z not present",
            "quota limit reset at 2026-12-13T02:00:00Z not provided",
            "quota limit reset at 2026-12-13T02:00:00Z not specified",
            "quota limit reset at 2026-12-13T02:00:00Z not yet available",
            "quota limit reset at 2026-12-13T02:00:00Z not currently available",
            "quota limit reset at 2026-12-13T02:00:00Z may not be available",
            "quota limit reset at 2026-12-13T02:00:00Z might not yet be available",
            "quota limit reset at 2026-12-13T02:00:00Z could not currently be established",
            "quota limit reset at 2026-12-13T02:00:00Z not necessarily available",
            "quota limit reset at 2026-12-13T02:00:00Z not definitively available",
        ):
            with self.subTest(unresolved=unresolved):
                result = self.retry([wrapper(unresolved), wrapper("communication interrupted", source_ref="comm.jsonl:2")])
                self.assertFalse(result["eligible"])
                self.assertIn("unresolved reset", result["reason"])
                self.assertIn("quota_unresolved", {item["kind"] for item in result["observations"]})
                self.assertIn("communication_interruption", {item["kind"] for item in result["observations"]})

    def test_positive_quota_with_unresolved_reset_blocks_otherwise_eligible_403_retry(self):
        eligible_403 = wrapper("HTTP 403\n<html>communication interrupted; not auth-related", source_ref="403.jsonl:2")
        for unresolved in (
            "usage limit",
            "quota limit reset in 2 hours",
            "quota limit reset at tomorrow",
            "quota limit reset at 2026-02-31T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z reset at 2026-12-13T03:00:00Z",
            'quota limit "reset at 2026-12-13T02:00:00Z"',
            "quota limit with no reset at 2026-12-13T02:00:00Z",
            "quota limit reset at 2026-12-13T02:00:00Z (contradictory)",
            "quota limit reset at 2026-12-13T02:00:00Z not valid",
            "quota limit reset at 2026-12-13T02:00:00Z invalid",
            "quota limit reset at 2026-12-13T02:00:00Z not true",
            "quota limit reset at 2026-12-13T02:00:00Z uncertain",
            "quota limit reset at 2026-12-13T02:00:00Z unknown",
            "quota limit reset at 2026-12-13T02:00:00Z not confirmed",
            "quota limit reset at 2026-12-13T02:00:00Z unconfirmed",
            "quota limit reset at 2026-12-13T02:00:00Z not verified",
            "quota limit reset at 2026-12-13T02:00:00Z unverified",
            "quota limit reset at 2026-12-13T02:00:00Z unreliable",
            "quota limit reset at 2026-12-13T02:00:00Z not trustworthy",
            "quota limit reset at 2026-12-13T02:00:00Z ambiguous",
            "quota limit reset at 2026-12-13T02:00:00Z false",
            "quota limit reset at 2026-12-13T02:00:00Z incorrect",
            "quota limit reset at 2026-12-13T02:00:00Z not actually true",
            "quota limit reset at 2026-12-13T02:00:00Z questionable",
            "quota limit reset at 2026-12-13T02:00:00Z untrue",
            "quota limit reset at 2026-12-13T02:00:00Z disputed",
            "quota limit reset at 2026-12-13T02:00:00Z not the case",
            "quota limit reset at 2026-12-13T02:00:00Z unsubstantiated",
            "quota limit reset at 2026-12-13T02:00:00Z not available",
            "quota limit reset at 2026-12-13T02:00:00Z unavailable",
            "quota limit reset at 2026-12-13T02:00:00Z not established",
            "quota limit reset at 2026-12-13T02:00:00Z unestablished",
            "quota limit reset at 2026-12-13T02:00:00Z not present",
            "quota limit reset at 2026-12-13T02:00:00Z not provided",
            "quota limit reset at 2026-12-13T02:00:00Z not specified",
            "quota limit reset at 2026-12-13T02:00:00Z not yet available",
            "quota limit reset at 2026-12-13T02:00:00Z not currently available",
            "quota limit reset at 2026-12-13T02:00:00Z may not be available",
            "quota limit reset at 2026-12-13T02:00:00Z might not yet be available",
            "quota limit reset at 2026-12-13T02:00:00Z could not currently be established",
            "quota limit reset at 2026-12-13T02:00:00Z not necessarily available",
            "quota limit reset at 2026-12-13T02:00:00Z not definitively available",
        ):
            with self.subTest(unresolved=unresolved):
                result = self.retry([wrapper(unresolved), eligible_403])
                self.assertFalse(result["eligible"])
                self.assertIn("unresolved reset", result["reason"])
                self.assertIn("http_403_html", {item["kind"] for item in result["observations"]})
                self.assertIn("quota_unresolved", {item["kind"] for item in result["observations"]})
                self.assertIn("communication_interruption", {item["kind"] for item in result["observations"]})

    def test_unknown_relevant_evidence_blocks_quota_sole_blocker(self):
        valid_quota = wrapper("usage limit reset at 2026-12-13T00:00:00Z", source_ref="quota.jsonl:1")
        unknown = wrapper("HTTP/1.1 500", source_ref="other.jsonl:3")
        result = self.retry([valid_quota, unknown])
        self.assertFalse(result["eligible"])
        self.assertIn("unknown", {item["kind"] for item in result["observations"]})

    def test_unknown_cause_after_reset_stays_distinct_and_blocks_retry(self):
        for suffix in (
            "; cause unknown",
            " cause unknown",
            "; cause is not known",
            " cause is not known",
            "; cause not known",
            " cause not known",
            "; reason is not known",
            " reason is not known",
            "; cause might not be known",
            " cause might not be known",
            "; reason may be unknown",
            " reason may be unknown",
            "; cause could not be established",
            " cause could not be established",
            "; cause is possibly unknown",
            " cause is possibly unknown",
            "; cause might possibly not be known",
            " cause might possibly not be known",
            "; cause is not certain",
            " cause is not certain",
            "; cause cannot be determined",
            " cause cannot be determined",
        ):
            with self.subTest(suffix=suffix):
                evidence = [wrapper("quota limit reset at 2026-12-13T00:00:00Z" + suffix)]
                observations = scout.classify_recovery_excerpt(evidence[0])
                kinds = {item["kind"] for item in observations}
                self.assertIn("quota_limit", kinds)
                self.assertIn("unknown", kinds)
                self.assertNotIn("quota_unresolved", kinds)
                result = self.retry(evidence)
                self.assertFalse(result["eligible"])
                result_kinds = {item["kind"] for item in result["observations"]}
                self.assertIn("quota_limit", result_kinds)
                self.assertIn("unknown", result_kinds)
                self.assertNotIn("quota_unresolved", result_kinds)

    def test_unknown_event_shape_stays_unknown_and_blocks_quota_sole_blocker(self):
        valid_quota = wrapper("usage limit reset at 2026-12-13T00:00:00Z", source_ref="quota.jsonl:1")
        unknown = wrapper("relevant structured record", source_ref="event.jsonl:3")
        unknown["raw_event"] = {"type": "event_msg", "payload": {"type": "rate_limit_notice"}}
        result = self.retry([valid_quota, unknown])
        self.assertFalse(result["eligible"])
        self.assertIn("unknown", {item["kind"] for item in result["observations"]})

    def test_communication_interruption_is_distinct_and_generic_abort_stays_unknown(self):
        observation = scout.classify_recovery_excerpt(wrapper("communication interrupted"))[0]
        self.assertEqual(observation["kind"], "communication_interruption")
        self.assertTrue(self.retry([wrapper("communication interrupted")])["eligible"])
        self.assertFalse(self.retry([wrapper("turn_aborted; temporary problem")])["eligible"])
        self.assertFalse(self.retry([wrapper("not connection reset")])["eligible"])

    def test_connection_reset_is_retryable_but_bare_reset_stays_unknown(self):
        evidence = [wrapper("connection reset")]
        observations = scout.classify_recovery_excerpt(evidence[0])
        kinds = {item["kind"] for item in observations}
        self.assertIn("communication_interruption", kinds)
        self.assertNotIn("unknown", kinds)
        result = self.retry(evidence)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["advisory_history_check"]["status"], "no_match_in_searched_histories")
        self.assertNotIn("unknown", {item["kind"] for item in result["observations"]})

        bare_reset = self.retry([wrapper("reset")])
        self.assertFalse(bare_reset["eligible"])
        self.assertIn("unknown", {item["kind"] for item in bare_reset["observations"]})

    def test_recovery_evidence_returns_last_structured_failure_with_provenance(self):
        event = ev("task_failed", last_agent_message="quota issue")
        event["timestamp"] = "2026-12-13T01:23:45Z"
        report = self.scan([ev("task_started"), event])
        self.assertEqual(report["coverage"]["status"], "complete")
        self.assertEqual(report["latest_turn_id"], "turn-a")
        self.assertEqual(report["latest_failure"]["event_type"], "task_failed")
        self.assertEqual(report["latest_failure"]["session_id"], "target-session")
        self.assertEqual(report["latest_failure"]["source"], "session_log")
        self.assertEqual(report["latest_failure"]["line"], 2)
        self.assertEqual(report["latest_failure"]["timestamp"], "2026-12-13T01:23:45Z")
        self.assertEqual(report["latest_failure"]["cause"], "unknown")
        self.assertEqual(report["latest_failure"]["raw_event"], event)

    def test_later_completion_or_turn_does_not_surface_stale_failure_as_current(self):
        report = self.scan([ev("task_started", "old"), ev("task_failed", "old"),
                            ev("task_started", "new"), ev("task_complete", "new")])
        self.assertEqual(report["latest_turn_id"], "new")
        self.assertIsNone(report["latest_failure"])
        self.assertEqual(report["history"][0]["relation"], "historical")
        self.assertEqual(report["latest_terminal"]["event_type"], "task_complete")

    def test_error_bearing_task_complete_is_failure_and_preserves_signal(self):
        event = ev("task_complete", error="HTTP 403\n<html>denied")
        report = self.scan([ev("task_started"), event])
        self.assertEqual(report["latest_work_outcome"], "failed")
        self.assertEqual(report["latest_failure"]["raw_error"], event["payload"]["error"])
        self.assertEqual(report["latest_failure"]["http_status"], 403)
        decision = scout.recovery_action_decision(report)
        self.assertEqual(decision["action"], "restore_and_continue")
        self.assertEqual(decision["max_automatic_attempts"], 1)

    def test_report_exposes_in_progress_evidence_and_action_candidate(self):
        started = ev("task_started", "work-turn")
        report = self.scan([started])
        self.assertEqual(report["latest_work_outcome"], "in_progress")
        evidence = report["latest_work_evidence"]
        self.assertEqual((evidence["turn_id"], evidence["event_type"], evidence["line"]),
                         ("work-turn", "task_started", 1))
        action = report["recovery_action"]
        self.assertEqual(action["action"], "restore_and_continue")
        self.assertEqual(action["decision_status"], "candidate_pending_runtime_and_activity_age")
        self.assertFalse(action["runtime_liveness_checked"])
        self.assertEqual(action["evidence_ref"], report["session_path"] + ":1")

    def test_structured_terminal_error_preserves_raw_status_and_limit_reset(self):
        error = {"message": "HTTP/1.1 403 Forbidden; usage limit reset at 2026-12-13T02:00:00Z"}
        report = self.scan([ev("task_started"), ev("task_complete", error=error)])
        terminal = report["latest_terminal"]
        self.assertEqual(terminal["raw_error"], error)
        self.assertEqual(terminal["http_status"], 403)
        self.assertEqual(terminal["quota_reset_at"], "2026-12-13T02:00:00Z")
        self.assertEqual(report["recovery_action"]["action"], "restore_and_continue")
        self.assertEqual(report["recovery_action"]["evidence"]["http_status"], 403)

    def test_numeric_structured_error_status_is_preserved(self):
        error = {"status": 403, "message": "denied"}
        report = self.scan([ev("task_started"), ev("task_complete", error=error)])
        self.assertEqual(report["latest_terminal"]["raw_error"], error)
        self.assertEqual(report["latest_terminal"]["http_status"], 403)
        self.assertEqual(report["recovery_action"]["action"], "restore_and_continue")

    def test_freshness_boundary_is_explicit(self):
        done = self.scan([ev("task_started"), ev("task_complete")])
        fresh = scout.recovery_action_decision(done, age_hours=24)
        stale = scout.recovery_action_decision(done, age_hours=24.01)
        self.assertEqual(fresh["fresh_hours"], 24)
        self.assertEqual(fresh["freshness"], "fresh")
        self.assertIn("<= 24h", fresh["reason"])
        self.assertEqual(stale["freshness"], "stale")
        self.assertIn("> 24h", stale["reason"])

    def test_negated_and_quoted_quota_phrases_do_not_authorize_continuation(self):
        for error in ("not usage limit", '"usage limit"'):
            with self.subTest(error=error):
                report = self.scan([ev("task_started"), ev("task_failed", error=error)])
                self.assertEqual(report["latest_work_outcome"], "failed")
                self.assertEqual(report["recovery_action"]["action"], "restore_only")

    def test_conflicting_limit_reset_markers_are_preserved_and_block_action(self):
        error = ("usage limit reset at 2026-12-13T02:00:00Z; "
                 "reset at 2026-12-13T03:00:00Z")
        report = self.scan([ev("task_started"), ev("task_failed", error=error)])
        terminal = report["latest_terminal"]
        self.assertEqual(terminal["quota_reset_candidates"],
                         ["2026-12-13T02:00:00Z", "2026-12-13T03:00:00Z"])
        self.assertEqual(report["recovery_action"]["action"], "restore_only")
        self.assertIn("conflicting", report["recovery_action"]["reason"])

    def test_unknown_events_are_scoped_to_latest_turn(self):
        older_unknown = self.scan([ev("task_started", "old"), ev("mystery", "old"),
                                   ev("task_started", "new"), ev("task_failed", "new", error="HTTP 403")])
        self.assertEqual(older_unknown["recovery_action"]["action"], "restore_and_continue")
        current_unknown = self.scan([ev("task_started", "new"), ev("mystery", "new"),
                                     ev("task_failed", "new", error="HTTP 403")])
        self.assertEqual(current_unknown["recovery_action"]["action"], "restore_only")

    def test_later_success_supersedes_older_error(self):
        report = self.scan([ev("task_started", "old"), ev("task_failed", "old", error="HTTP 403"),
                            ev("task_started", "new"), ev("task_complete", "new")])
        self.assertEqual(report["latest_work_outcome"], "succeeded")
        self.assertIsNone(report["latest_failure"])
        self.assertEqual(scout.recovery_action_decision(report)["action"], "restore_only")

    def test_in_progress_and_ambiguous_evidence_actions(self):
        in_progress = self.scan([ev("task_started", "turn-a")])
        self.assertEqual(in_progress["latest_work_outcome"], "in_progress")
        self.assertEqual(scout.recovery_action_decision(in_progress)["action"], "restore_and_continue")
        partial = self.scan([ev("task_started", "turn-a")], malformed=True)
        self.assertEqual(scout.recovery_action_decision(partial)["action"], "restore_only")

    def test_idle_closed_success_restore_only_and_live_duplicate_skip(self):
        done = self.scan([ev("task_started"), ev("task_complete")])
        for state in ("idle", "closed"):
            self.assertEqual(scout.recovery_action_decision(done, session_state=state)["action"], "restore_only")
        self.assertEqual(scout.recovery_action_decision(done, already_live=True)["action"], "skip_live")

    def test_exhausted_limit_honors_reset_and_bounds_continuation(self):
        report = self.scan([ev("task_started"), ev("task_failed", error="usage limit reset at 2026-12-13T02:00:00Z")])
        early = scout.recovery_action_decision(report, now=datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc))
        self.assertEqual(early["action"], "restore_only")
        ready = scout.recovery_action_decision(report, now=datetime(2026, 12, 13, 2, 0, tzinfo=timezone.utc))
        self.assertEqual(ready["action"], "restore_and_continue")
        self.assertEqual(ready["max_automatic_attempts"], 1)

        no_reset = self.scan([ev("task_started"), ev("task_failed", error="usage limit exhausted")])
        self.assertEqual(scout.recovery_action_decision(no_reset)["action"], "restore_and_continue")
        failed_attempt = scout.recovery_action_decision(report, automatic_attempt_failed=True)
        self.assertEqual(failed_attempt["action"], "restore_only")
        self.assertFalse(failed_attempt["automatic_retry_allowed"])

    def test_unidentified_new_turn_clears_previous_failure_until_identity_is_restored(self):
        uncorrelated = self.scan([ev("task_started", "old"), ev("task_failed", "old"),
                                  ev("task_started", None)])
        self.assertIsNone(uncorrelated["latest_turn_id"])
        self.assertIsNone(uncorrelated["latest_failure"])
        self.assertEqual(uncorrelated["history"][0]["relation"], "unassigned")

        restored = self.scan([ev("task_started", "old"), ev("task_failed", "old"),
                              ev("task_started", None), ev("task_started", "new"),
                              ev("task_failed", "new")])
        self.assertEqual(restored["latest_turn_id"], "new")
        self.assertEqual(restored["latest_failure"]["turn_id"], "new")
        self.assertEqual(restored["latest_failure"]["event_type"], "task_failed")
        self.assertEqual(restored["history"][0]["relation"], "historical")

    def test_empty_complete_scan_has_limits_and_unknown_types_are_listed(self):
        report = self.scan([ev("task_started", "a"), ev("rate_limit_notice", "a")])
        self.assertIsNone(report["latest_failure"])
        self.assertIn("rate_limit_notice", report["coverage"]["unrecognized_event_types"])
        self.assertIn("empty matches do not prove", report["coverage"]["limits"][0])

    def test_partial_malformed_scan_reports_coverage_warning(self):
        report = self.scan([ev("task_started"), ev("task_failed")], malformed=True)
        self.assertEqual(report["coverage"]["status"], "partial")
        self.assertEqual(report["coverage"]["malformed_lines"], 1)
        self.assertTrue(report["coverage"]["warnings"])
        self.assertEqual(report["latest_failure"]["event_type"], "task_failed")

    def test_unassigned_terminal_is_not_promoted(self):
        report = self.scan([ev("task_failed", turn=None)])
        self.assertIsNone(report["latest_failure"])
        self.assertEqual(report["history"][0]["relation"], "unassigned")
        explicit_but_unanchored = self.scan([ev("task_failed", "turn-a")])
        self.assertIsNone(explicit_but_unanchored["latest_failure"])
        self.assertEqual(explicit_but_unanchored["history"][0]["relation"], "unassigned")

    def test_cli_emits_additive_json_envelope_without_changing_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text(json.dumps(ev("task_started")) + "\n" + json.dumps(ev("task_failed")) + "\n")
            with mock.patch.object(scout, "find_session_by_id", return_value=path):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    args = scout.build_parser().parse_args(["recovery-evidence", "target-session", "--format", "json"])
                    self.assertEqual(args.func(args), 0)
                result = json.loads(out.getvalue())
                self.assertEqual(result["session_id"], "target-session")
                self.assertIn("coverage", result)
                self.assertEqual(err.getvalue(), "")

    def test_goal_and_non_goal_actions_require_exact_positive_evidence(self):
        goal = {"valid": True, "complete": False, "goal_id": "goal-1", "session_id": "target-session"}
        self.assertTrue(scout.recovery_action_gate("goal_resume", "target-session", "turn-a", goal=goal)["eligible"])
        goal["session_id"] = "other"
        self.assertFalse(scout.recovery_action_gate("goal_resume", "target-session", "turn-a", goal=goal)["eligible"])
        evidence = {"interrupted": True, "session_id": "target-session", "turn_id": "turn-a", "goal_state": "no_goal",
                    "source_kind": "session_log", "source_ref": "target.jsonl:9", "timestamp": "2026-12-13T01:00:00Z"}
        self.assertTrue(scout.recovery_action_gate("continue", "target-session", "turn-a", interrupted_non_goal=evidence)["eligible"])
        evidence["goal_state"] = "unknown"
        self.assertFalse(scout.recovery_action_gate("continue", "target-session", "turn-a", interrupted_non_goal=evidence)["eligible"])

    def test_action_gate_blocks_duplicates_children_and_unknown_identity(self):
        self.assertFalse(scout.recovery_action_gate("continue", "", "turn-a")["eligible"])
        self.assertFalse(scout.recovery_action_gate("continue", "target-session", "turn-a", duplicate=True)["eligible"])
        self.assertFalse(scout.recovery_action_gate("continue", "target-session", "turn-a", child_session=True)["eligible"])
        mismatched = wrapper("communication interrupted", session="other-session")
        self.assertFalse(self.retry([mismatched])["eligible"])

    def test_unverifiable_searched_history_blocks_retry_recommendation(self):
        evidence = [wrapper("communication interrupted")]
        self.assertFalse(self.retry(evidence, current=history(coverage="partial"))["eligible"])
        self.assertFalse(self.retry(evidence, searched=False)["eligible"])
        self.assertFalse(self.retry(evidence, prior=[history(coverage="unavailable")])["eligible"])

    def test_advisory_retry_history_blocks_transient_after_quota_receipt(self):
        receipt = {"type": "recovery_attempt_receipt", "operator_session_id": "operator-session",
                   "target_session_id": "target-session", "turn_id": "turn-a",
                   "recovery_episode_id": "caller-supplied-unrelated-id", "action": "quota_retry",
                   "recorded_at": "2026-12-13T01:00:00Z", "authorization_evidence_refs": [],
                   "retry_budget_consumed": True}
        current = history(records=[{"payload": receipt}])
        result = self.retry([wrapper("communication interrupted")], current=current)
        self.assertFalse(result["eligible"])
        check = result["advisory_history_check"]
        self.assertEqual(check["status"], "matching_receipt_found")
        self.assertEqual(check["matched_receipts"][0]["receipt"]["action"], "quota_retry")
        self.assertEqual(check["searched_histories"][0]["operator_session_id"], "operator-session")
        self.assertEqual(check["matched_receipts"][0]["source"], "scout_fetch")
        self.assertIn("source_ref", check["matched_receipts"][0])

    def test_readable_prior_operator_session_receipt_blocks_retry(self):
        receipt = {"type": "recovery_attempt_receipt", "target_session_id": "target-session",
                   "turn_id": "turn-a", "action": "transient_retry", "retry_budget_consumed": True}
        prior = history(session="old-operator-session", records=[receipt])
        self.assertFalse(self.retry([wrapper("usage limit reset at 2026-12-13T00:00:00Z")], prior=[prior])["eligible"])

    def test_incomplete_receipt_linkage_blocks_budget(self):
        current = history(records=[{"recovery_attempt_receipt": {"type": "recovery_attempt_receipt",
                                                                     "target_session_id": "target-session"}}])
        result = self.retry([wrapper("communication interrupted")], current=current)
        self.assertFalse(result["eligible"])
        self.assertIn("unknown", result["reason"])

    def test_clear_history_advisory_reports_no_matching_receipt(self):
        result = self.retry([wrapper("communication interrupted")])
        self.assertTrue(result["eligible"])
        self.assertTrue(result["advisory"])
        check = result["advisory_history_check"]
        self.assertEqual(check["summary"], "no matching receipt found in searched histories")
        self.assertIn("not proof", check["limitation"])
        self.assertIn("no exhaustive discovery", check["prior_search_scope"])
        self.assertNotIn("retry_budget_consumed", result)
        self.assertEqual(result["recommendation_scope"], "exact target session+turn across explicitly searched histories only")
        self.assertEqual(check["searched_histories"], [{
            "history_role": "current",
            "operator_session_id": "operator-session", "source": "scout_fetch",
            "source_ref": "codex-session-scout fetch operator-session --format json",
            "coverage": "complete", "searched": True,
        }])

    def test_no_matching_receipt_report_is_scoped_to_explicit_searched_histories(self):
        current = history(session="current-operator")
        prior = history(session="prior-operator")
        result = self.retry([wrapper("communication interrupted")], current=current, prior=[prior])
        check = result["advisory_history_check"]
        self.assertEqual(check["summary"], "no matching receipt found in searched histories")
        self.assertEqual([entry["operator_session_id"] for entry in check["searched_histories"]],
                         ["current-operator", "prior-operator"])
        self.assertEqual([entry["history_role"] for entry in check["searched_histories"]], ["current", "prior"])
        self.assertTrue(all(entry["source"] == "scout_fetch" and entry["coverage"] == "complete"
                            and entry["searched"] for entry in check["searched_histories"]))
        self.assertIn("not proof", check["limitation"])

    def test_monitoring_stops_at_stall_and_ceiling(self):
        self.assertFalse(scout.monitoring_check_gate(1, 30, False)["continue"])
        self.assertFalse(scout.monitoring_check_gate(3, 60, True)["continue"])
        self.assertFalse(scout.monitoring_check_gate(1, 300, True)["continue"])
        self.assertTrue(scout.monitoring_check_gate(1, 30, True)["continue"])


if __name__ == "__main__":
    unittest.main()
