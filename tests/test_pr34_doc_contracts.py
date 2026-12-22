"""Regression checks for PR #34's handoff and resume guidance contracts."""

import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
CLOSE_SKILL = ROOT / "skills/close-session/SKILL.md"
SCOUT_SKILL = ROOT / "skills/codex-session-scout/SKILL.md"


class PR34DocumentationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.close_text = CLOSE_SKILL.read_text(encoding="utf-8")
        cls.scout_text = SCOUT_SKILL.read_text(encoding="utf-8")

    def test_scriptable_push_and_ci_work_is_not_user_unblock(self):
        self.assertIn("recoverable failures or scriptable retries in Pending/Next", self.close_text)
        self.assertIn("use `Unblock` only when progress genuinely requires user-only input or action", self.close_text)
        self.assertIn("failed Phase 2 pushes or CI checks accurately", self.close_text)
        self.assertNotIn("Classify failed Phase 2 pushes or CI checks as `Unblock`", self.close_text)
        self.assertIn("A deadline that requires a user-only action or decision also goes under", self.close_text)
        self.assertIn("a deadline that only requires the next agent to follow up stays in the task store", self.close_text)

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
