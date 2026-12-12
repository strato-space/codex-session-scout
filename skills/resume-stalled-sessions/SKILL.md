---
name: resume-stalled-sessions
description: Recover a stalled Codex or OMX turn when its exact session and failure evidence can be verified; use for an interrupted live session, not post-restart session discovery.
---

# Resume stalled sessions

Use the repository's [Codex Session Scout](../codex-session-scout/SKILL.md) commands and evidence rules. Identify the exact target session before acting; Scout-derived status is not proof of process liveness or task completion.

Inspect all relevant tmux sessions, windows, and panes, including every relevant OMX Leader pane even when its composer is unfocused. Capture pane content and scrollback, then correlate observations with the exact Scout session identity and its logs. Do not rely only on the visible/focused pane: a `403` HTML response or `Goal stalled` may be in scrollback or another Leader pane.

Choose the recovery action conservatively:

- Use `/goal resume` only when a saved goal is positively verified as valid, incomplete, and identity-matched to the target session.
- Use `continue` only when exact evidence establishes an interrupted non-goal turn. A missing, complete, mismatched, or unverifiable goal does not establish a non-goal.
- Otherwise stop and report; do not guess, kill processes, or delete state.

Correlate every 403 with the exact session's pane/log evidence. Retry at most once, and only when positive evidence establishes a transient, non-auth cause. A permanent/auth-related or uncertain 403 means stop and report immediately; never blindly retry. Stop immediately if a newly observed 403 is evidenced as permanent/auth-related.

After a recovery action, monitor stage/evidence advancement at most three checks across five minutes. At the first check showing no advancement, stop and report immediately; do not wait for the remaining checks. Three checks/five minutes is only a hard ceiling when no earlier stop condition occurs.

Report the exact session, task, stage, action, result, supporting evidence (including 403 classification when relevant), and actual monitoring check count/time limit. State any evidence or coverage limits; distinguish observed progress from an inferred outcome.
