"""Regression checks for PR #34's handoff and resume guidance contracts."""

import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
CLOSE_SKILL = ROOT / "skills/close-session/SKILL.md"
README = ROOT / "README.md"
SCOUT_SKILL = ROOT / "skills/codex-session-scout/SKILL.md"


class PR34DocumentationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.close_text = CLOSE_SKILL.read_text(encoding="utf-8")
        cls.readme_text = README.read_text(encoding="utf-8")
        cls.scout_text = SCOUT_SKILL.read_text(encoding="utf-8")

    def test_scriptable_push_and_ci_work_is_not_user_unblock(self):
        self.assertIn("recoverable failures or scriptable retries in Pending/Next", self.close_text)
        self.assertIn("use `Unblock` only when progress genuinely requires user-only input or action", self.close_text)
        self.assertIn("failed Phase 2 pushes or CI checks accurately", self.close_text)
        self.assertNotIn("Classify failed Phase 2 pushes or CI checks as `Unblock`", self.close_text)
        self.assertIn("A deadline that requires a user-only action or decision also goes under", self.close_text)
        self.assertIn("a deadline that only requires the next agent to follow up stays in the task store", self.close_text)

    def test_close_session_removes_all_archive_policy(self):
        self.assertNotRegex(self.close_text, r"(?i)\barchiv\w*\b")
        self.assertNotIn("Archive/Keep", self.close_text)

    def test_readme_does_not_claim_close_session_recommends_archiving(self):
        self.assertIn("commit session-owned changes when safe", self.readme_text)
        self.assertNotIn("recommend whether to archive the session", self.readme_text)

    def test_beads_sync_precedes_landing_and_main_import_follows_verified_merge(self):
        sync = self.close_text.index("Run `bd sync` to export/synchronize")
        conflict = self.close_text.index("If a JSONL conflict occurs", sync)
        commit = self.close_text.index("Compare the Beads JSONL before and after sync", conflict)
        merge_check = self.close_text.index("After the merge is verified, fetch `origin/main`", commit)
        main_pull = self.close_text.index("pull --ff-only origin main", merge_check)
        import_sync = self.close_text.index("`bd sync --import` there", main_pull)
        verify = self.close_text.index("Verify the import with `bd sync --status`", import_sync)
        self.assertLess(sync, conflict)
        self.assertLess(conflict, commit)
        self.assertLess(commit, merge_check)
        self.assertLess(merge_check, main_pull)
        self.assertLess(main_pull, import_sync)
        self.assertLess(import_sync, verify)
        self.assertIn("A feature-branch push alone is not sufficient", self.close_text)
        self.assertIn("status --porcelain` is empty", self.close_text)
        self.assertIn("stage only this close-out's verified issue updates", self.close_text)
        self.assertIn("cannot be isolated safely", self.close_text)

    def test_beads_conflicts_and_no_git_paths_fail_safely(self):
        self.assertIn("bd config get conflict.strategy", self.close_text)
        self.assertIn("Use `bd sync --resolve` only when the configured strategy is known to preserve both sides", self.close_text)
        self.assertIn("`ours` or `theirs`", self.close_text)
        self.assertIn("Do not run `git pull`, `git push`, `bd sync`, Git commit", self.close_text)

    def test_global_skill_update_is_last_after_merge_and_beads_import(self):
        merge = self.close_text.index("After the merge is verified, fetch `origin/main`")
        import_sync = self.close_text.index("`bd sync --import` there", merge)
        phase2 = self.close_text.index("## Phase 2 Git completion")
        update = self.close_text.index("`npx skills update -g`", phase2)
        final_summary = self.close_text.index("Only then report the final summary", update)
        self.assertLess(merge, import_sync)
        self.assertLess(phase2, update)
        self.assertLess(import_sync, update)
        self.assertLess(update, final_summary)

    def test_ambiguous_attribution_does_not_imply_unfinished_turn(self):
        self.assertIn("determine completion and attribution", self.scout_text)
        self.assertIn("`ambiguous_shared_turn` describes attribution", self.scout_text)
        self.assertIn("so ambiguity alone does not mean the last turn", self.scout_text)
        self.assertIn("failed or justify rerunning it", self.scout_text)
        self.assertIn("If the last turn has no final answer, treat the thread as unfinished", self.scout_text)

    def test_fetch_network_and_local_ref_side_effects_are_explicit(self):
        self.assertIn("If project/network policy permits, fetch and compare commits", self.scout_text)
        self.assertIn("`fetch` uses the network and writes fetched objects and remote-tracking ref updates", self.scout_text)
        self.assertIn("do not run it where those effects are disallowed", self.scout_text)


if __name__ == "__main__":
    unittest.main()
