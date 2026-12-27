"""Contract checks for the Codex/OMX coordinated update skill."""

import unittest
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).parents[1]
SKILL = ROOT / "skills/codex-omx-update/SKILL.md"
PROTOCOL = ROOT / "skills/codex-omx-update/references/update-protocol.md"
INTERFACE = ROOT / "skills/codex-omx-update/agents/openai.yaml"
HELPER = ROOT / "skills/codex-omx-update/scripts/update_manifest.py"
SPEC = importlib.util.spec_from_file_location("codex_omx_update_manifest", HELPER)
manifest_api = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manifest_api)


def stopped_target(manifest, session_id="12345678-1234-1234-1234-123456789abc", **overrides):
    values = {
        "session_id": session_id,
        "runtime": "codex",
        "cwd": "/tmp/work tree",
        "tmux_session": "omx-review",
        "window_index": "4",
        "window_name": "codex",
        "pane": "%7",
        "disposition": "stopped",
        "evidence": "capture-pane:line-18; scout:session.jsonl:31",
        "observed_at": "2026-12-27T18:00:00Z",
        "stop_method": "already-stopped",
    }
    values.update(overrides)
    manifest_api.add_target(manifest, **values)


def pending_target(manifest, session_id="12345678-1234-1234-1234-123456789abc", stop_method="graceful-exit"):
    stopped_target(manifest, session_id=session_id, disposition="stop_pending", stop_method=stop_method)


def record_installations(manifest):
    for tool in ("codex", "omx"):
        manifest_api.record_installation(
            manifest, tool=tool, method="npm", scope="user-prefix",
            version=f"{tool} 1.0", evidence=f"{tool} --version and install metadata",
        )


def complete_update_sequence(manifest):
    while True:
        step = manifest_api.start_update(manifest, pre_version="tool 1.0")
        manifest_api.finish_update(manifest, exit_code=0, post_version="tool 1.1")
        if step["name"] == manifest_api.SEQUENCES[manifest["mode"]][-1]:
            break


class CodexOmxUpdateSkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.skill = SKILL.read_text(encoding="utf-8")
        cls.protocol = PROTOCOL.read_text(encoding="utf-8")
        cls.interface = INTERFACE.read_text(encoding="utf-8")

    def test_discovery_and_reference_routing(self):
        self.assertIn("name: codex-omx-update", self.skill)
        self.assertIn("Use for explicit requests to update Codex/OMX", self.skill)
        self.assertIn("Read [the update protocol](references/update-protocol.md)", self.skill)
        self.assertIn("Codex OMX Update", self.interface)
        self.assertIn("$codex-omx-update", self.interface)

    def test_identity_types_are_separate_and_ambiguous_evidence_fails_closed(self):
        corpus = self.skill + self.protocol
        for phrase in (
            "Codex session UUID, OMX runtime, tmux pane, and process as separate identities",
            "log-derived and does not prove process liveness or composer readiness",
            "matching full UUID and cwd plus direct pane binding evidence",
            "Treat unrecognized, duplicate, stale, or contradictory records as unknown and skip them",
            "root/Leader as the only resume target",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, corpus)

    def test_graceful_stop_is_bounded_and_update_barrier_precedes_commands(self):
        barrier = self.protocol.split("## 2. Establish the all-target stop barrier", 1)[1].split("## 3.", 1)[0]
        updates = self.protocol.split("## 3. Record install provenance and update", 1)[1]
        self.assertIn("at most three checks over five minutes", barrier)
        self.assertIn("send `/exit` once to that exact pane", barrier)
        self.assertLess(self.protocol.index("## 2. Establish the all-target stop barrier"), self.protocol.index("## 3. Record install provenance and update"))
        self.assertIn("blocks the update barrier", self.skill)
        for cause in ("quota/usage-limit notice", "HTTP 403", "communication/network/server error"):
            self.assertIn(cause, barrier)
        self.assertIn("A quota notice and a separate 403 remain distinct", barrier)
        self.assertIn("Do not invoke either updater until every intended eligible root is verified stopped", barrier)
        self.assertIn("If any intended target cannot be proven stopped within the bound", barrier)
        self.assertIn("codex update", updates)

    def test_force_requires_one_verified_exact_interrupt_and_preserves_manifest(self):
        force = self.protocol.split("### Explicit `--force`", 1)[1].split("## 3.", 1)[0]
        self.assertIn("running TUI's current interrupt hint or its effective keymap", force)
        self.assertIn("Send one supported interrupt action to the exact pane", force)
        self.assertIn("Do not send Esc twice", force)
        self.assertIn("verify that the same full session/turn stopped", force)
        self.assertIn("durable manifest", force)
        self.assertIn("Do not send Esc twice, send a follow-up `/exit`", force)
        self.assertIn("finish the recorded action as `stop-blocked`", force)
        self.assertIn("`--force` permits a verified, exact-target interruption", self.skill)

    def test_updates_are_ordered_and_failure_does_not_resume_sessions(self):
        stable = self.protocol.split("### Stable/default", 1)[1].split("### Preview", 1)[0]
        expected = ["codex update", "codex doctor", "omx update --stable", "omx doctor"]
        indices = [stable.index(command) for command in expected]
        self.assertEqual(indices, sorted(indices))
        self.assertIn("Each step must exit successfully before the next step", stable)
        self.assertIn("do not auto-resume sessions", stable)
        self.assertIn("Preserve plugin versus user/legacy mode and its scope", self.protocol)
        self.assertIn("Do not edit user-authored `AGENTS.md`", self.protocol)
        self.assertIn("dirty worktrees", self.protocol)

    def test_dev_channel_is_install_method_aware_and_force_combines(self):
        preview = self.protocol.split("### Preview (`--dev`)", 1)[1].split("## 4.", 1)[0]
        self.assertIn("Codex has no portable `codex update --dev` command", preview)
        self.assertIn("For an npm-managed Codex install only", preview)
        self.assertIn("alpha dist-tag", preview)
        self.assertIn("never create a second Codex installation", preview)
        self.assertIn("When both `--dev` and `--force` are requested", preview)
        self.assertIn("`--force` never bypasses install-method", preview)

    def test_resume_is_exact_idempotent_and_after_all_health_checks(self):
        resume = self.protocol.split("## 4. Resume once, by exact identity", 1)[1]
        self.assertIn("only after all requested Codex and OMX update and doctor steps succeeded", resume)
        self.assertIn("`omx resume FULL_SESSION_UUID`", resume)
        self.assertIn("`codex resume FULL_SESSION_UUID`", resume)
        self.assertIn("original cwd and full UUID", resume)
        self.assertIn("Do not use `-w`, a partial ID, or the child ID", resume)
        self.assertIn("A previously recorded successful resume must not run again", resume)
        self.assertIn("Do not retry an uncertain start", resume)

    def test_upstream_issue_create_is_separately_authorized(self):
        self.assertIn("Creating an upstream issue is a separate external write", self.protocol)
        self.assertIn("requires explicit user authorization", self.protocol)
        self.assertIn("Leave scout-29's upstream-issue acceptance unmet", self.protocol)
        self.assertIn("Do not create it as part of this skill's normal update flow", self.skill)

    def test_manifest_and_simulation_safety(self):
        for phrase in (
            "Persist a new private manifest at `$CODEX_HOME/omx-update/",
            "creates each manifest exclusively",
            "serializes each manifest mutation with an OS lock",
            "owner-only permissions",
            "a manifest is a crash-recovery record",
            "Tests for this skill must use fake Codex/OMX/tmux/Scout data only",
            "must not call update endpoints, access real session panes, touch global installs, or rewrite user data",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.protocol)

    def test_manifest_file_is_private_unique_and_does_not_replace_existing_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = codex_home / "omx-update" / "run.json"
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                with self.assertRaisesRegex(manifest_api.ManifestError, "absolute"):
                    manifest_api._write_new(Path("relative.json"), manifest_api.new_manifest("stable", False))
                manifest_api._write_new(path, manifest_api.new_manifest("stable", False))
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError):
                    manifest_api._write_new(path, manifest_api.new_manifest("dev", True))
                self.assertEqual(manifest_api._load(path)["mode"], "stable")
                alias = path.with_name("alias.json")
                alias.symlink_to(path)
                with self.assertRaisesRegex(manifest_api.ManifestError, "symlink"):
                    manifest_api._load(alias)

    def test_manifest_rejects_repo_paths_outside_codex_home_and_insecure_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                with self.assertRaisesRegex(manifest_api.ManifestError, "direct child of CODEX_HOME"):
                    manifest_api._write_new(Path(temporary) / "outside.json", manifest_api.new_manifest("stable", False))
            with patch.dict(os.environ, {"CODEX_HOME": str(ROOT)}):
                with self.assertRaisesRegex(manifest_api.ManifestError, "outside the active repository"):
                    manifest_api._write_new(ROOT / "omx-update" / "run.json", manifest_api.new_manifest("stable", False))
            insecure_home = Path(temporary) / "insecure-home"
            insecure_dir = insecure_home / "omx-update"
            insecure_dir.mkdir(parents=True, mode=0o700)
            insecure_dir.chmod(0o755)
            with patch.dict(os.environ, {"CODEX_HOME": str(insecure_home)}):
                with self.assertRaisesRegex(manifest_api.ManifestError, "owner-only"):
                    manifest_api._write_new(insecure_dir / "run.json", manifest_api.new_manifest("stable", False))
            self.assertEqual(insecure_dir.stat().st_mode & 0o777, 0o755)

    def test_cli_records_a_fake_sequence_without_executing_external_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = str(codex_home / "omx-update" / "run.json")
            output = io.StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}), redirect_stdout(output):
                self.assertEqual(manifest_api.main(["create", path, "--mode", "stable"]), 0)
                for tool in ("codex", "omx"):
                    self.assertEqual(manifest_api.main([
                        "installation", path, "--tool", tool, "--method", "test",
                        "--scope", "temporary-fixture", "--version", f"{tool} fixture",
                        "--evidence", "synthetic-test-record",
                    ]), 0)
                self.assertEqual(manifest_api.main([
                    "target", path, "--session-id", "12345678-1234-1234-1234-123456789abc",
                    "--runtime", "codex", "--cwd", "/tmp/work", "--tmux-session", "fixture",
                    "--window-index", "1", "--window-name", "codex", "--pane", "%1",
                    "--disposition", "stopped", "--evidence", "synthetic-pane-proof",
                    "--observed-at", "2026-12-27T18:00:00Z", "--stop-method", "already-stopped",
                ]), 0)
                self.assertEqual(manifest_api.main([
                    "seal-inventory", path, "--evidence", "synthetic-inventory-proof",
                ]), 0)
                self.assertEqual(manifest_api.main([
                    "start-update", path, "--pre-version", "fixture 1.0",
                ]), 0)
            self.assertIn('["codex", "update"]', output.getvalue())
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                saved = manifest_api._load(Path(path))
            self.assertEqual(saved["update_steps"][0]["status"], "started")
            self.assertNotIn("exit_code", saved["update_steps"][0])

    def test_concurrent_update_claims_are_serialized_across_processes(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = codex_home / "omx-update" / "run.json"
            manifest = manifest_api.new_manifest("stable", False)
            stopped_target(manifest)
            record_installations(manifest)
            manifest_api.seal_inventory(manifest, "synthetic complete inventory")
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                manifest_api._write_new(path, manifest)
            command = [sys.executable, str(HELPER), "start-update", str(path), "--pre-version", "fixture 1.0"]
            env = dict(os.environ, CODEX_HOME=str(codex_home))
            processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                         for _ in range(2)]
            results = [process.communicate(timeout=10) + (process.returncode,) for process in processes]
            self.assertEqual(sorted(result[2] for result in results), [0, 2])
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                saved = manifest_api._load(path)
            self.assertEqual([step["name"] for step in saved["update_steps"]], ["codex_update"])

    def test_concurrent_resume_claims_are_serialized_and_once_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = codex_home / "omx-update" / "run.json"
            manifest = manifest_api.new_manifest("stable", False)
            stopped_target(manifest)
            record_installations(manifest)
            manifest_api.seal_inventory(manifest, "synthetic complete inventory")
            complete_update_sequence(manifest)
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                manifest_api._write_new(path, manifest)
            session_id = "12345678-1234-1234-1234-123456789abc"
            command = [sys.executable, str(HELPER), "start-resume", str(path), "--session-id", session_id]
            env = dict(os.environ, CODEX_HOME=str(codex_home))
            processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                         for _ in range(2)]
            results = [process.communicate(timeout=10) + (process.returncode,) for process in processes]
            self.assertEqual(sorted(result[2] for result in results), [0, 2])
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                saved = manifest_api._load(path)
            self.assertEqual(len(saved["resume_attempts"]), 1)
            self.assertEqual(saved["targets"][0]["resume_state"], "intent_recorded")

    def test_stop_barrier_requires_complete_inventory_and_exact_identity(self):
        manifest = manifest_api.new_manifest("stable", False)
        with self.assertRaisesRegex(manifest_api.ManifestError, "stop barrier"):
            manifest_api.start_update(manifest, pre_version="codex 1")
        with self.assertRaisesRegex(manifest_api.ManifestError, "full session UUID"):
            stopped_target(manifest, session_id="short")
        with self.assertRaisesRegex(manifest_api.ManifestError, "absolute"):
            stopped_target(manifest, cwd="relative/work")
        stopped_target(manifest, disposition="blocked", stop_method=None)
        record_installations(manifest)
        with self.assertRaisesRegex(manifest_api.ManifestError, "blocked/unknown"):
            manifest_api.seal_inventory(manifest, "scout list and pane inventory")

    def test_stop_pending_persists_across_crash_and_requires_fresh_completion(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = codex_home / "omx-update" / "run.json"
            env = dict(os.environ, CODEX_HOME=str(codex_home))
            create = subprocess.run([sys.executable, str(HELPER), "create", str(path), "--mode", "stable", "--force"],
                                    capture_output=True, text=True, env=env, check=False)
            self.assertEqual(create.returncode, 0, create.stderr)
            for tool in ("codex", "omx"):
                result = subprocess.run([
                    sys.executable, str(HELPER), "installation", str(path), "--tool", tool,
                    "--method", "fake", "--scope", "fixture", "--version", "1.0", "--evidence", "fixture",
                ], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
            intent = [sys.executable, str(HELPER), "target", str(path), "--session-id",
                      "12345678-1234-1234-1234-123456789abc", "--runtime", "codex", "--cwd", "/tmp/work",
                      "--tmux-session", "fixture", "--window-index", "1", "--window-name", "codex",
                      "--pane", "%1", "--disposition", "stop-pending",
                      "--stop-method", "force:verified-keymap-interrupt",
                      "--evidence", "synthetic pre-action identity proof", "--observed-at", "2026-12-27T18:00:00Z"]
            result = subprocess.run(intent, capture_output=True, text=True, env=env, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            # Simulate process loss after the durable intent and before observing an outcome.
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                saved = manifest_api._load(path)
            self.assertEqual(saved["targets"][0]["disposition"], "stop_pending")
            seal = subprocess.run([sys.executable, str(HELPER), "seal-inventory", str(path), "--evidence", "fixture"],
                                  capture_output=True, text=True, env=env, check=False)
            self.assertEqual(seal.returncode, 2)
            self.assertIn("blocked/unknown", seal.stderr)
            finish = subprocess.run([
                sys.executable, str(HELPER), "finish-stop", str(path), "--session-id",
                "12345678-1234-1234-1234-123456789abc", "--disposition", "stopped",
                "--evidence", "synthetic fresh post-action stopped proof", "--observed-at", "2026-12-27T18:01:00Z",
            ], capture_output=True, text=True, env=env, check=False)
            self.assertEqual(finish.returncode, 0, finish.stderr)
            sealed = subprocess.run([sys.executable, str(HELPER), "seal-inventory", str(path), "--evidence", "fixture"],
                                    capture_output=True, text=True, env=env, check=False)
            self.assertEqual(sealed.returncode, 0, sealed.stderr)
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                saved = manifest_api._load(path)
            self.assertEqual(saved["targets"][0]["disposition"], "stopped")
            self.assertEqual(saved["targets"][0]["stop_result_evidence"], "synthetic fresh post-action stopped proof")
            with self.assertRaisesRegex(manifest_api.ManifestError, "persisted stop_pending intent"):
                manifest_api.finish_stop(saved, session_id="12345678-1234-1234-1234-123456789abc",
                                         disposition="stopped", evidence="duplicate", observed_at="2026-12-27T18:02:00Z")

    def test_stop_blocked_is_durable_and_cannot_seal_inventory(self):
        manifest = manifest_api.new_manifest("stable", False)
        pending_target(manifest)
        manifest_api.finish_stop(manifest, session_id="12345678-1234-1234-1234-123456789abc",
                                 disposition="stop_blocked", evidence="synthetic uncertain outcome",
                                 observed_at="2026-12-27T18:01:00Z")
        record_installations(manifest)
        with self.assertRaisesRegex(manifest_api.ManifestError, "blocked/unknown"):
            manifest_api.seal_inventory(manifest, "synthetic inventory")
        manifest_api._validate_manifest(manifest)

    def test_schema_v1_pre_two_phase_stopped_records_remain_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            codex_home = Path(temporary) / "codex"
            path = codex_home / "omx-update" / "legacy.json"
            manifest = manifest_api.new_manifest("stable", False)
            pending_target(manifest)
            manifest_api.finish_stop(manifest, session_id="12345678-1234-1234-1234-123456789abc",
                                     disposition="stopped", evidence="legacy final observation",
                                     observed_at="2026-12-27T18:01:00Z")
            for key in ("stop_result_evidence", "stop_result_at"):
                manifest["targets"][0].pop(key)
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}):
                manifest_api._write_new(path, manifest)
                loaded = manifest_api._load(path)
            self.assertEqual(loaded["targets"][0]["disposition"], "stopped")
            self.assertNotIn("stop_result_evidence", loaded["targets"][0])

    def test_stale_or_invalid_stop_transitions_fail_closed(self):
        manifest = manifest_api.new_manifest("stable", False)
        stopped_target(manifest)
        with self.assertRaisesRegex(manifest_api.ManifestError, "persisted stop_pending intent"):
            manifest_api.finish_stop(manifest, session_id="12345678-1234-1234-1234-123456789abc",
                                     disposition="stopped", evidence="synthetic", observed_at="2026-12-27T18:01:00Z")
        pending_target(manifest, session_id="87654321-4321-4321-4321-cba987654321")
        with self.assertRaisesRegex(manifest_api.ManifestError, "stopped or stop_blocked"):
            manifest_api.finish_stop(manifest, session_id="87654321-4321-4321-4321-cba987654321",
                                     disposition="completed", evidence="synthetic", observed_at="2026-12-27T18:01:00Z")
        invalid = manifest_api.new_manifest("stable", False)
        pending_target(invalid)
        invalid["targets"][0]["disposition"] = "stopped"
        with self.assertRaisesRegex(manifest_api.ManifestError, "missing post-action evidence"):
            manifest_api._validate_manifest(invalid)

    def test_stable_update_sequence_failure_and_crash_are_fail_closed(self):
        manifest = manifest_api.new_manifest("stable", False)
        stopped_target(manifest)
        record_installations(manifest)
        manifest_api.seal_inventory(manifest, "complete Scout root set and pane checks")
        first = manifest_api.start_update(manifest, pre_version="codex 1.0")
        self.assertEqual(first["name"], "codex_update")
        self.assertEqual(first["command"], ["codex", "update"])
        with self.assertRaisesRegex(manifest_api.ManifestError, "unresolved started"):
            manifest_api.start_update(manifest, pre_version="codex 1.0")
        manifest_api.finish_update(manifest, exit_code=0, post_version="codex 1.1")
        doctor = manifest_api.start_update(manifest, pre_version="codex 1.1")
        self.assertEqual(doctor["name"], "codex_doctor")
        manifest_api.finish_update(manifest, exit_code=1, post_version="codex 1.1")
        self.assertIsNone(manifest_api.next_update_step(manifest))
        with self.assertRaisesRegex(manifest_api.ManifestError, "gated"):
            manifest_api.start_resume(manifest, "12345678-1234-1234-1234-123456789abc")

    def test_resume_uses_exact_runtime_cwd_and_cannot_repeat(self):
        manifest = manifest_api.new_manifest("stable", False)
        stopped_target(manifest, runtime="omx", stop_method="already-stopped")
        record_installations(manifest)
        manifest_api.seal_inventory(manifest, "complete inventory")
        complete_update_sequence(manifest)
        session_id = "12345678-1234-1234-1234-123456789abc"
        attempt = manifest_api.start_resume(manifest, session_id)
        self.assertEqual(attempt["cwd"], "/tmp/work tree")
        self.assertEqual(attempt["argv"], ["omx", "resume", session_id])
        with self.assertRaisesRegex(manifest_api.ManifestError, "do not retry"):
            manifest_api.start_resume(manifest, session_id)
        manifest_api.finish_resume(manifest, session_id=session_id, exit_code=0,
                                   verified_session_id="different-root", verified_cwd="/tmp/work tree")
        self.assertEqual(attempt["status"], "unknown")
        with self.assertRaisesRegex(manifest_api.ManifestError, "do not retry"):
            manifest_api.start_resume(manifest, session_id)

    def test_preview_force_manifest_uses_alpha_selector_and_exact_force_evidence(self):
        manifest = manifest_api.new_manifest("dev", True)
        with self.assertRaisesRegex(manifest_api.ManifestError, "specific force"):
            pending_target(manifest, stop_method="force:")
        pending_target(manifest, stop_method="force:verified-keymap-interrupt")
        manifest_api.finish_stop(manifest, session_id="12345678-1234-1234-1234-123456789abc",
                                 disposition="stopped", evidence="synthetic verified interrupt result",
                                 observed_at="2026-12-27T18:01:00Z")
        record_installations(manifest)
        manifest["installations"]["codex"]["scope"] = "prefix:/fixture/npm-prefix"
        manifest_api.seal_inventory(manifest, "verified root and single interrupt outcome")
        step = manifest_api.start_update(
            manifest,
            pre_version="codex 1.0",
            command=["npm", "install", "-g", "--prefix", "/fixture/npm-prefix", "@openai/codex@alpha"],
        )
        self.assertEqual(step["name"], "codex_preview_update")
        self.assertIn("@openai/codex@alpha", step["command"])

    def test_preview_install_command_must_match_recorded_codex_method_and_scope(self):
        for scope, command in (
            ("prefix:/fixture/npm-prefix", ["npm", "install", "-g", "@openai/codex@alpha"]),
            ("global", ["npm", "install", "-g", "--prefix", "/other", "@openai/codex@alpha"]),
        ):
            manifest = manifest_api.new_manifest("dev", False)
            stopped_target(manifest)
            record_installations(manifest)
            manifest["installations"]["codex"]["scope"] = scope
            manifest_api.seal_inventory(manifest, "synthetic inventory")
            with self.subTest(scope=scope, command=command), self.assertRaisesRegex(
                manifest_api.ManifestError, "recorded npm install scope"
            ):
                manifest_api.start_update(manifest, pre_version="codex 1.0", command=command)

        manifest = manifest_api.new_manifest("dev", False)
        stopped_target(manifest)
        record_installations(manifest)
        manifest["installations"]["codex"]["method"] = "pnpm"
        manifest_api.seal_inventory(manifest, "synthetic inventory")
        with self.assertRaisesRegex(manifest_api.ManifestError, "existing npm installation"):
            manifest_api.start_update(
                manifest, pre_version="codex 1.0",
                command=["npm", "install", "-g", "@openai/codex@alpha"],
            )

    def test_force_flow_has_one_persisted_action_and_no_unrecorded_followup(self):
        force = self.protocol.split("### Explicit `--force`", 1)[1].split("## 3.", 1)[0]
        self.assertIn("action intent in the durable manifest", force)
        self.assertIn("one supported interrupt action", force)
        self.assertIn("Do not send Esc twice, send a follow-up `/exit`", force)
        self.assertIn("finish the recorded action as `stop-blocked`", force)


if __name__ == "__main__":
    unittest.main()
