---
name: new-omx-lane-exec
description: Run a non-interactive OMX task in a dedicated tmux window; use when Codex should execute to completion without an interactive TUI, not for tasks that need user answers.
---

# New non-interactive OMX lane

Run the user's task through `omx exec` in its own tmux window so output and the exit status remain visible.

## Choose the window and directory

- Reuse the current tmux session when running inside tmux. Create a tmux session only when none is available and the user still asked for a tmux lane.
- Use the exact directory the user named. Otherwise use the current working directory. Confirm it exists, inspect its repository identity when relevant, and tell the user which directory the lane will use.
- Keep the window name short and unique. Do not replace or reuse an existing pane.
- Run in the selected directory. `--worktree` creates a new worktree; use it only when the user explicitly requests one.

## Launch: tmux first, OMX second

1. Create a shell-only pane in the selected directory. In an existing tmux session, use `tmux new-window -t "$TMUX_SESSION" -n "$SLUG" -c "$DIR" /bin/sh`. If no tmux session exists, create one with `tmux new-session -d -s "$TMUX_SESSION" -n "$SLUG" -c "$DIR" /bin/sh`, then attach to it. Do not start `omx exec` as the `new-window` or `new-session` command.
2. Verify the pane is a shell in the exact directory. Record the current session IDs for that directory and the launch start time before starting OMX.
3. Use `omx exec` so the non-interactive run receives OMX's repository guidance. Pass the selected directory with `--cd` and the prompt with stdin (`-`). For a long prompt, put it in a temporary file with restrictive permissions. Load the exact command into a fresh named tmux buffer, show and verify it, clear the shell line with `C-u`, paste with bracketed paste, then submit with `Enter`. If requested, scope `OMX_AUTO_UPDATE=0` to this `omx exec` process only. Do not use shell `exec`; the shell must remain the pane's parent process.
4. Include `--json` so the output contains Codex's `thread.started` event and exact `thread_id`. Capture that ID and verify it against the post-launch Scout list by exact `cwd` and launch time. If the JSON event is absent, use the same pre/post Scout comparison as the fallback; if zero or multiple roots match, report candidates and leave the ID unresolved.
5. Store the confirmed ID on the tmux window with `tmux set-option -w -t "$WINDOW" @codex_session_id "$SESSION_ID"`, verify with `tmux show-options -w -t "$WINDOW" @codex_session_id`, then capture the final message and exit status before reporting completion.
6. If the run reaches a human-only decision, stop and report that blocker; do not invent an answer or claim the task completed.

The pane is an interactive shell with `omx exec` running in the foreground. When the command exits, the exit-status marker and shell prompt remain visible, and the tmux window stays available for inspection or resume.

Use the configured Scout installation to capture and verify the session ID:

```sh
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list \
  --view ops --active-within 10m --format json
```

Compare full IDs, exact `cwd`, and `started_at` against the pre-launch snapshot. Require exactly one new matching root before setting the tmux marker.

## Window naming

Use a short lowercase kebab-case slug based on the task or issue, such as `fix-pr20` or `check-goals`. Keep it around 8–18 characters. Check for collisions first and append a small numeric suffix (`-2`, `-3`) if needed; do not use long hashes or replace an existing pane.

For `omx exec`, print the process exit status after the command without replacing the shell:

```sh
omx exec --cd "$DIR" --json - < "$PROMPT_FILE"
status=$?
printf '\n[omx-exit-status=%s]\n' "$status"
```

Do not use `--madmax` or bypass approval/sandbox settings unless the user explicitly requests that execution mode.

## Report

Give the tmux session/window, exact working directory, command, final result, exit status, and any blocker or validation gap.
