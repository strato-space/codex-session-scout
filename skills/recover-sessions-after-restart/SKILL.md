---
name: recover-sessions-after-restart
description: Find post-restart Codex sessions, group child threads under their root, and reopen selected threads without sending a new prompt.
---

# Recover sessions after restart

Use this skill after a restart. Scout labels come from logs and do not prove that a session is live or that its Codex Goal is complete.

## Find roots and show candidates

1. Discover sessions with Codex Session Scout:
   ~~~sh
   uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --view ops --active-within 24h --format json
   ~~~
   For each possible root, keep the full ID, session path, recorded cwd, runtime, and latest task/turn status. Run recovery-evidence FULL_ID --format json. If evidence is partial or a failure detail is missing, inspect fetch FULL_ID --format json.

2. Group children under the real root. Use forked_from_id, history_base.thread_id, thread_source, exact parent-thread metadata, or the matching Team ID and leader invocation. Side chats and workers are not independent recovery candidates. If the root cannot be established, mark the record unresolved and do not open it.

3. Keep Codex Desktop separate from Codex CLI. Do not infer Desktop from source=vscode alone. Group CLI roots by project and show an existing worktree nested under that project. Never create a worktree during recovery.

4. Show candidates before opening them when requested. Include exact cwd and whether the root task is complete, failed/interrupted, live, or unresolved. Use this layout:
   ~~~text
   Codex Desktop
   - FULL_ID — title [status] — cwd: /exact/path

   Codex CLI
   - /project/path
     - Worktree: /existing/worktree/path
       - FULL_ID — title [status] — cwd: /exact/path
         - side chat: IDs
         - worker: IDs
   ~~~
   Act only on the root the user selects.

## Open the selected root

- Recheck that the exact ID is not already live or duplicated. Do not use a title or a derived Scout label as proof.
- State the recorded cwd before launch. Launch from that exact existing directory. Do not pass -w or create a worktree.
- Use the Desktop app's own resume route for Desktop. For CLI/OMX, use the repository helper with the exact ID, session path, and cwd:
  ~~~sh
  python3 ~/.agents/skills/recover-sessions-after-restart/scripts/launch_locked.py \
    --session-id FULL_ID \
    --session-path /exact/session/path/FULL_ID.jsonl \
    --cwd /exact/recorded/session/cwd \
    --window-name resume-root \
    -- omx resume FULL_ID
  ~~~
  Use codex resume FULL_ID only for a pure Codex CLI session. Do not route a known OMX session through direct Codex resume.
- Opening a completed task is for inspection: leave its composer empty. Continue only a task with positive evidence that it did not complete. Never send a new prompt as part of recovery. A terminal 403, quota, or other recorded failure is not a retry signal.
- Inspect the live tmux pane after launch. Read every dialog before acting; do not overlook a Resume Paused Goal prompt. Confirm the full ID, title, cwd, and empty composer.

## Resume Paused Goal

A Codex Goal is separate from the task/turn status and from the OMX plan.

Before choosing Resume Goal, inspect native Codex Goal evidence for the exact root: the latest thread_goal_updated status and objective in the session, plus the current Codex dialog when available. The dialog "Resume paused goal?" with the action "Mark it active and continue when idle" is direct evidence that the native Goal is paused. A task/turn marked failed or complete (including an HTTP 403) does not establish that the Goal is complete. OMX goals.json and ledger.jsonl are supplemental evidence, not the native Codex Goal status.

If the native Goal is paused and its own evidence shows unfinished work, and the user selected that Goal to continue, choose Resume Goal in the dialog. If native evidence shows the Goal is complete or its status is unclear, leave it paused and report the evidence. After choosing Resume Goal, verify the dialog closed and do not type or send a prompt.

## Report

Report the selected root ID, runtime, exact launch directory, short tmux window, outcome, and child sessions grouped under the root. Distinguish opening a composer from continuing a task, and report any failure evidence without retrying.
