from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILLS = (
    ROOT / "skills/codex-session-scout/SKILL.md",
    ROOT / "skills/new-omx-lane/SKILL.md",
    ROOT / "skills/recover-sessions-after-restart/SKILL.md",
)


class SkillResourcePathTests(unittest.TestCase):
    def test_skill_docs_use_portable_roots_not_install_specific_paths(self):
        docs = {path: path.read_text() for path in SKILLS}
        for path, text in docs.items():
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertNotRegex(
                    text,
                    r"~/.agents/skills/(?:codex-session-scout|recover-sessions-after-restart)",
                )
                self.assertNotIn(".codex/plugins/cache/", text)
                self.assertIn("CLAUDE_SKILL_DIR", text)
                self.assertIn("active skill", text.lower())
                self.assertIn("Do not", text)

        normalized_docs = {
            path: re.sub(r"\s+", " ", text).lower() for path, text in docs.items()
        }
        self.assertIn('SCOUT_SCRIPT="$SKILL_DIR/scripts/codex-session-scout"', docs[SKILLS[0]])
        for path in SKILLS:
            with self.subTest(invocation_contract=path.relative_to(ROOT)):
                normalized = normalized_docs[path]
                self.assertIn("prepend this resolver block in the same shell invocation", normalized)
                self.assertIn("do not run", normalized.lower())
                self.assertIn("shell variables do not carry between separate tool calls", normalized)
                self.assertIn('uv run "$scout_script"', normalized)
        for path in SKILLS[1:]:
            self.assertIn(
                'SCOUT_SCRIPT="$SKILL_DIR/../codex-session-scout/scripts/codex-session-scout"',
                docs[path],
            )
            self.assertRegex(docs[path], r"\[ ! -x \"\$SCOUT_SCRIPT\" \]")
            self.assertIn("check the plugin installation", docs[path])

        self.assertIn('LAUNCH_SCRIPT="$SKILL_DIR/scripts/launch_locked.py"', docs[SKILLS[2]])
        self.assertIn("--codex-home ~/.codex", docs[SKILLS[0]])
        self.assertIn("--cwd /home/strato-space/copilot", docs[SKILLS[0]])

    def test_current_session_usage_documents_partial_and_timeout_semantics(self):
        text = (ROOT / "skills/codex-session-scout/SKILL.md").read_text()
        self.assertIn('uv run "$SCOUT_SCRIPT" current-session', text)
        self.assertIn("CODEX_SESSION_ID", text)
        self.assertIn("CODEX_THREAD_ID", text)
        self.assertIn("agent_type=user", text)
        self.assertIn("lookup.fallback_status=incomplete_timeout", text)
        self.assertIn("no absence is inferred", text)
        self.assertIn("not as “no Leader session found.”", text)

    def test_relative_resource_layout_survives_relocation_and_spaces(self):
        with tempfile.TemporaryDirectory(prefix="Scout plugin install with spaces ") as temp:
            plugin = Path(temp) / "marketplace plugin"
            skills = plugin / "skills"
            scout = skills / "codex-session-scout"
            new_lane = skills / "new-omx-lane"
            recovery = skills / "recover-sessions-after-restart"
            (scout / "scripts").mkdir(parents=True)
            new_lane.mkdir()
            (recovery / "scripts").mkdir(parents=True)
            scout_script = scout / "scripts/codex-session-scout"
            launch_script = recovery / "scripts/launch_locked.py"
            scout_script.write_text("#!/bin/sh\nexit 0\n")
            launch_script.write_text("pass\n")
            scout_script.chmod(0o755)

            # The package works from its installed location without a standalone
            # ~/.agents/skills copy; spaces remain one quoted path argument.
            home = Path(temp) / "user home"
            home.mkdir()
            self.assertFalse((home / ".agents/skills").exists())
            checks = (
                (scout, "scripts/codex-session-scout", scout_script),
                (new_lane, "../codex-session-scout/scripts/codex-session-scout", scout_script),
                (recovery, "../codex-session-scout/scripts/codex-session-scout", scout_script),
                (recovery, "scripts/launch_locked.py", launch_script),
            )

            for skill_dir, relative, expected in checks:
                with self.subTest(skill=skill_dir.name, relative=relative):
                    shell = (
                        f'RESOURCE="$SKILL_DIR/{relative}"; '
                        '[ -f "$RESOURCE" ] && printf "%s" "$RESOURCE"'
                    )
                    result = subprocess.run(
                        ["sh", "-c", shell],
                        env={**os.environ, "SKILL_DIR": str(skill_dir)},
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(Path(result.stdout).resolve(), expected.resolve())

    def test_missing_resource_guidance_is_actionable(self):
        for path in SKILLS:
            with self.subTest(path=path.relative_to(ROOT)):
                text = path.read_text()
                self.assertIn("Cannot find the bundled", text)
                self.assertIn("resolve this installed skill root", text)
                self.assertRegex(text, r"\[ ! -x \"\$SCOUT_SCRIPT\" \]")


if __name__ == "__main__":
    unittest.main()
