import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "skills/codex-session-scout/scripts/codex-session-scout"
LOADER = importlib.machinery.SourceFileLoader("codex_session_scout_changes", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
scout = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(scout)


def git(root, *args):
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = "2001-01-01T00:00:00+00:00"
    env["GIT_COMMITTER_DATE"] = "2001-01-01T00:00:00+00:00"
    return subprocess.run(["git", "-C", str(root), *args], check=True, env=env,
                          capture_output=True, text=True).stdout.strip()


def create_repo(parent, name="repo"):
    root = Path(parent) / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    git(root, "config", "user.name", "Fixture Author")
    git(root, "config", "user.email", "fixture@example.test")
    return root


def commit_file(root, filename, content, subject, trailers=()):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    git(root, "add", filename)
    args = ["commit", "-m", subject]
    if trailers:
        args.extend(["-m", "\n".join(trailers)])
    git(root, *args)
    return git(root, "rev-parse", "HEAD")


def command_result(call_id, command, *, cwd=None, status=None, exit_code=None, output=None, turn="turn-a"):
    item = {"type": "CommandExecution", "id": call_id, "command": command}
    if cwd is not None:
        item["cwd"] = str(cwd)
    if status is not None:
        item["status"] = status
    if exit_code is not None:
        item["exit_code"] = exit_code
    if output is not None:
        item["aggregated_output"] = output
    return {"type": "response_item", "payload": {
        **item, "internal_chat_message_metadata_passthrough": {"turn_id": turn},
    }}


def session_events(session_id, events, cwd=None):
    values = [{"type": "session_meta", "payload": {"id": session_id, "cwd": str(cwd) if cwd else None}}]
    return values + events


class SessionChangesTests(unittest.TestCase):
    def invoke(self, id_to_path, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(scout, "find_session_by_id",
                               side_effect=lambda _source, session_id: id_to_path.get(session_id)):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                args = scout.build_parser().parse_args(["changes", *argv])
                code = args.func(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def write_session(self, path, session_id, events, cwd=None):
        path.write_text("".join(json.dumps(value) + "\n" for value in session_events(session_id, events, cwd)))
        return path

    def test_entire_cli_absent_is_unavailable_without_running_commands(self):
        with mock.patch.object(scout.shutil, 'which', return_value=None), \
             mock.patch.object(scout.subprocess, 'run') as run:
            report = scout._entire_audit('/selected/repo', ['local-session'])
        self.assertEqual(report['status'], 'unavailable')
        self.assertEqual(report['sessions'][0]['captured'], True)
        self.assertTrue(report['sessions'][0]['unknown'])
        self.assertIsNone(report['sessions'][0]['imported'])
        run.assert_not_called()

    def test_entire_refuses_unconfirmed_dry_run_and_requires_explicit_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 's.jsonl'
            self.write_session(path, 's', [])
            code, out, err = self.invoke({'s': path}, 's', '--entire')
            self.assertEqual(code, 2)
            self.assertIn('requires an explicit --repo', err)
            with mock.patch.object(scout.shutil, 'which', return_value='/bin/entire'), \
                 mock.patch.object(scout, '_entire_run', return_value=(0, 'Codex import has no dry-run mode', '')) as run:
                result = scout._entire_audit(directory, ['s'])
            self.assertEqual(result['status'], 'unsupported')
            self.assertTrue(result['sessions'][0]['unknown'])
            run.assert_called_once_with('/bin/entire', ['import', 'codex', '--help'], directory, timeout=10)

    def test_entire_dry_run_inventory_matches_and_age_limited_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            responses = {
                ('version',): (0, 'Entire CLI v0.13.5', ''),
                ('checkpoint', 'list', '--json', '--session', 'imported'): (0, '[{"id":"cp1","session_ids":["imported"]}]', ''),
                ('import', 'codex', '--dry-run', '--session', 'imported'): (0, 'Would import 0 turn(s) from 1 session(s) (1 already imported).', ''),
                ('checkpoint', 'list', '--json', '--session', 'new'): (0, '[]', ''),
                ('import', 'codex', '--dry-run', '--session', 'new'): (0, 'Would import 12 turn(s) from 1 session(s) (0 already imported).', ''),
                ('checkpoint', 'list', '--json', '--session', 'old'): (0, '[]', ''),
                ('import', 'codex', '--dry-run', '--session', 'old'): (0, 'Would import 0 turn(s) from 0 session(s) (0 already imported).', ''),
            }
            def fake_run(binary, arguments, repo, timeout=30):
                key = tuple(arguments)
                if key == ('import', 'codex', '--help'):
                    return 0, 'Flags: --dry-run Report what would be imported without writing', ''
                return responses[key]
            with mock.patch.object(scout.shutil, 'which', return_value='/bin/entire'), \
                 mock.patch.object(scout, '_entire_run', side_effect=fake_run):
                report = scout._entire_audit(directory, ['imported', 'new', 'old'])
        self.assertEqual(report['status'], 'available')
        imported, eligible, unknown = report['sessions']
        self.assertTrue(imported['imported']); self.assertFalse(imported['eligible'])
        self.assertTrue(eligible['eligible']); self.assertFalse(eligible['imported'])
        self.assertTrue(eligible['unlinked'])
        self.assertTrue(unknown['unknown']); self.assertIsNone(unknown['missing'])
        self.assertEqual(report['source_counts']['local_captured'], 3)
        self.assertEqual(report['source_counts']['dry_run_eligible_turns'], 12)
        self.assertTrue(any('age limit' in message for message in report['coverage']))

    def test_exact_session_trailers_link_many_sessions_and_multiple_commits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = create_repo(directory)
            sha_one = commit_file(root, "one.txt", "one\n", "first change", ["Codex-Session: session-one", "Session-ID: session-two"])
            sha_two = commit_file(root, "two.txt", "two\n", "second change", ["Codex-Session-ID: session-one"])
            paths = {}
            for session_id in ("session-one", "session-two"):
                path = Path(directory) / f"{session_id}.jsonl"
                paths[session_id] = self.write_session(
                    path, session_id,
                    [command_result(f"{session_id}-root", "git status --short", cwd=root, status="success", exit_code=0)],
                    cwd=root,
                )
            code, out, err = self.invoke(paths, "session-one", "session-two", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            report = json.loads(out)
            first, second = report["sessions"]
            self.assertEqual({link["sha"] for link in first["links"]}, {sha_one, sha_two})
            self.assertEqual({link["sha"] for link in second["links"]}, {sha_one})
            self.assertTrue(all(link["association"] == "direct" for link in first["links"] + second["links"]))
            one_link = next(link for link in first["links"] if link["sha"] == sha_one)
            self.assertEqual(one_link["repository_root"], str(root.resolve()))
            self.assertEqual(one_link["subject"], "first change")
            self.assertIn("main", one_link["refs"])
            self.assertIn("one.txt", one_link["changed_files"])
            self.assertIn("1 file changed", one_link["diff_stat"])
            self.assertEqual(one_link["evidence"][0]["kind"], "commit-trailer")
            code, out, err = self.invoke(paths, "session-one")
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"DIRECT {sha_one}", out)
            self.assertIn("link-evidence=commit-trailer", out)

    def test_exact_command_ids_resolve_per_invocation_across_repositories(self):
        with tempfile.TemporaryDirectory() as directory:
            root_a = create_repo(directory, "repo-a")
            root_b = create_repo(directory, "repo-b")
            root_c = create_repo(directory, "repo-c")
            bare_root = Path(directory) / "repo-c.git"
            sha_a = commit_file(root_a, "a.txt", "a\n", "repo A commit")
            sha_a2 = commit_file(root_a, "a2.txt", "a2\n", "repo A output commit")
            sha_b = commit_file(root_b, "b.txt", "b\n", "repo B commit")
            sha_c = commit_file(root_c, "c.txt", "c\n", "repo C commit")
            subprocess.run(["git", "clone", "--bare", str(root_c), str(bare_root)],
                           check=True, capture_output=True, text=True)
            path = Path(directory) / "multi.jsonl"
            events = [
                command_result("show-a", f"git show {sha_a}", cwd=root_a, status="success", exit_code=0),
                command_result("show-b", f"git --git-dir={root_b}/.git --work-tree={root_b} show {sha_b}",
                               status="success", exit_code=0, turn="turn-b"),
                command_result("rev-parse-a", "git rev-parse HEAD", cwd=root_a,
                               status="success", exit_code=0, output=sha_a2 + "\n", turn="turn-c"),
                command_result("show-c", f"git -C {root_c} show {sha_c}",
                               status="success", exit_code=0, turn="turn-d"),
                command_result("show-bare", f"git --git-dir={bare_root} show {sha_c}",
                               status="success", exit_code=0, turn="turn-e"),
            ]
            path = self.write_session(path, "multi", events, cwd=root_a)
            code, out, err = self.invoke({"multi": path}, "multi", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            links = json.loads(out)["sessions"][0]["links"]
            self.assertEqual({link["sha"] for link in links}, {sha_a, sha_a2, sha_b, sha_c})
            by_sha = {link["sha"]: link for link in links}
            self.assertEqual(by_sha[sha_a]["repository_root"], str(root_a.resolve()))
            self.assertEqual(by_sha[sha_b]["repository_root"], str(root_b.resolve()))
            self.assertEqual(by_sha[sha_a]["association"], "direct")
            self.assertIn("recorded-command-argument", {e["kind"] for e in by_sha[sha_b]["evidence"]})
            self.assertTrue(by_sha[sha_b]["evidence"][0]["explicit_git_dir"])
            self.assertTrue(by_sha[sha_b]["evidence"][0]["explicit_work_tree"])
            self.assertEqual(by_sha[sha_a2]["repository_root"], str(root_a.resolve()))
            self.assertIn("recorded-command-output", {e["kind"] for e in by_sha[sha_a2]["evidence"]})
            worktree_link = next(link for link in links if link["repository_root"] == str(root_c.resolve()))
            self.assertTrue(worktree_link["evidence"][0]["explicit_git_c"])
            bare_link = next(link for link in links if link["repository_root"] == str(bare_root.resolve()))
            self.assertEqual(bare_link["sha"], sha_c)
            self.assertEqual(bare_link["history_status"], "verified")

    def test_unconfirmed_sha_is_candidate_and_session_cwd_is_not_repo_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = create_repo(directory)
            sha = commit_file(root, "tracked.txt", "content\n", "known commit")
            path = Path(directory) / "candidate.jsonl"
            # The command result has no cwd; session cwd is intentionally not used.
            path = self.write_session(path, "candidate", [command_result("attempt", f"git show {sha}")], cwd=root)
            code, out, err = self.invoke({"candidate": path}, "candidate", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            session = json.loads(out)["sessions"][0]
            self.assertEqual(session["session_cwd"], str(root.resolve()))
            link = session["links"][0]
            self.assertEqual(link["association"], "candidate")
            self.assertIsNone(link["repository_root"])
            self.assertEqual(link["history_status"], "unknown")
            self.assertTrue(any("session cwd was not substituted" in gap for gap in session["gaps"]))

    def test_conflicting_command_result_remains_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = create_repo(directory)
            sha = commit_file(root, "file.txt", "content\n", "known commit")
            path = Path(directory) / "conflict.jsonl"
            path = self.write_session(path, "conflict", [
                command_result("conflict", f"git show {sha}", cwd=root,
                               status="failed", exit_code=0),
            ])
            code, out, err = self.invoke({"conflict": path}, "conflict", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            link = json.loads(out)["sessions"][0]["links"][0]
            self.assertEqual(link["association"], "candidate")
            self.assertEqual(link["history_status"], "verified")
            self.assertEqual(link["evidence"][0]["outcome"], "conflict")

    def test_exact_sha_without_local_history_is_reported_as_candidate_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = create_repo(directory)
            missing_sha = "deadbeef" * 5
            path = Path(directory) / "missing-history.jsonl"
            path = self.write_session(path, "missing-history", [
                command_result("attempt", f"git show {missing_sha}", cwd=root,
                               status="success", exit_code=0),
            ])
            code, out, err = self.invoke({"missing-history": path}, "missing-history", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            session = json.loads(out)["sessions"][0]
            link = session["links"][0]
            self.assertEqual(link["association"], "candidate")
            self.assertNotEqual(link["history_status"], "verified")
            self.assertTrue(any("could not be verified" in gap for gap in session["gaps"]))

    def test_promisor_missing_blob_stays_unknown_without_remote_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            source = create_repo(directory, "source")
            commit_sha = commit_file(source, "large.txt", "promised blob contents\n", "partial clone commit")
            blob_sha = git(source, "rev-parse", f"{commit_sha}:large.txt")
            remote = Path(directory) / "remote.git"
            partial = Path(directory) / "partial"
            subprocess.run(["git", "clone", "--bare", str(source), str(remote)],
                           check=True, capture_output=True, text=True)
            git(remote, "config", "uploadpack.allowFilter", "true")
            remote_url = remote.as_uri()
            subprocess.run([
                "git", "-c", "protocol.file.allow=always", "clone", "--filter=blob:none",
                "--no-checkout", remote_url, str(partial),
            ], check=True, capture_output=True, text=True)
            self.assertEqual(git(partial, "config", "--get", "remote.origin.promisor"), "true")

            def object_inventory():
                result = subprocess.run(
                    ["git", "-C", str(partial), "cat-file", "--batch-all-objects", "--batch-check=%(objectname)"],
                    capture_output=True, text=True, env=scout._readonly_git_environment(), check=True,
                )
                return set(result.stdout.splitlines())

            self.assertNotIn(blob_sha, object_inventory())
            session_path = Path(directory) / "promisor.jsonl"
            session_path = self.write_session(session_path, "promisor", [
                command_result("show-commit", f"git show {commit_sha}", cwd=partial,
                               status="success", exit_code=0),
            ], cwd=source)
            code, out, err = self.invoke({"promisor": session_path}, "promisor", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            session = json.loads(out)["sessions"][0]
            link = session["links"][0]
            self.assertEqual(link["history_status"], "verified")
            self.assertEqual(link["diff_stat_status"], "unknown")
            self.assertTrue(any("diff/stat details unavailable" in gap for gap in session["gaps"]))
            self.assertTrue(link["coverage_warnings"])
            self.assertNotIn(blob_sha, object_inventory())

    def test_unlinked_session_and_user_selected_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = create_repo(directory)
            sha = commit_file(root, "file.txt", "content\n", "selected commit")
            path = Path(directory) / "unlinked.jsonl"
            path = self.write_session(path, "unlinked", [
                command_result("status", f"git status --short -- {sha}", cwd=root, status="success", exit_code=0),
                command_result("blob", "git show HEAD:file.txt", cwd=root, status="success", exit_code=0,
                               output=f"commit {sha}\nAuthor: Documentation Header\n"),
            ], cwd=root)
            code, out, err = self.invoke({"unlinked": path}, "unlinked", "--format", "json")
            self.assertEqual((code, err), (0, ""))
            unlinked = json.loads(out)["sessions"][0]
            self.assertEqual(unlinked["association"], "unlinked")
            self.assertTrue(unlinked["gaps"])

            code, out, err = self.invoke({"unlinked": path}, "unlinked", "--commit", sha,
                                         "--repo", str(root), "--format", "json")
            self.assertEqual((code, err), (0, ""))
            selected = json.loads(out)["sessions"][0]["links"][0]
            self.assertEqual(selected["association"], "user-selected")
            self.assertEqual(selected["sha"], sha)
            self.assertEqual(selected["history_status"], "verified")

    def test_ambiguous_user_selected_commit_requires_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            root_a = create_repo(directory, "repo-a")
            root_b = create_repo(directory, "repo-b")
            sha_a = commit_file(root_a, "a.txt", "a\n", "same identity")
            # Create an identical SHA in a second independent repository.
            sha_b = commit_file(root_b, "a.txt", "a\n", "same identity")
            self.assertEqual(sha_a, sha_b)
            path = Path(directory) / "ambiguous.jsonl"
            path = self.write_session(path, "ambiguous", [
                command_result("root-a", "git status", cwd=root_a, status="success", exit_code=0),
                command_result("root-b", "git status", cwd=root_b, status="success", exit_code=0, turn="turn-b"),
            ])
            code, out, err = self.invoke({"ambiguous": path}, "ambiguous", "--commit", sha_a, "--format", "json")
            self.assertEqual((code, err), (0, ""))
            session = json.loads(out)["sessions"][0]
            self.assertEqual(session["association"], "unlinked")
            self.assertTrue(any("ambiguous across multiple recorded repositories" in gap for gap in session["gaps"]))


if __name__ == "__main__":
    unittest.main()
