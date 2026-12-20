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

1. Create a shell-only pane in the selected directory and capture its exact tmux window ID. If `$TMUX_PANE` is set, derive the session from that pane. If `$TMUX_PANE` is absent while `$TMUX` is set, fail closed because this is an in-tmux reuse path without a reliable active pane. Only when both are absent, define a unique session name first, for example `SESSION_NAME="omx-${SLUG}-$$"`. Use this fail-closed pattern (with the caller's selected `DIR` and collision-free `SLUG`):

   ```sh
   if [ -n "${TMUX_PANE:-}" ]; then
     SESSION_NAME=$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}') || {
       echo 'Cannot resolve the session from TMUX_PANE.' >&2; exit 1;
     }
     [ -n "$SESSION_NAME" ] || { echo 'Resolved session name is empty.' >&2; exit 1; }
     WINDOW_TARGET=$(tmux new-window -t "$SESSION_NAME:" -n "$SLUG" -c "$DIR" -P -F '#{window_id}' /bin/sh) || {
       echo 'tmux new-window failed.' >&2; exit 1;
     }
   elif [ -n "${TMUX:-}" ]; then
     echo 'TMUX is set but TMUX_PANE is missing; refusing ambiguous session reuse.' >&2
     exit 1
   else
     SESSION_NAME="omx-${SLUG}-$$"
     WINDOW_TARGET=$(tmux new-session -d -s "$SESSION_NAME" -n "$SLUG" -c "$DIR" -P -F '#{window_id}' /bin/sh) || {
       echo 'tmux new-session failed.' >&2; exit 1;
     }
   fi

   case "$WINDOW_TARGET" in
     @*) WINDOW_NUMBER=${WINDOW_TARGET#@} ;;
     *) echo 'tmux returned an invalid window target.' >&2; exit 1 ;;
   esac
   case "$WINDOW_NUMBER" in
     ''|*[!0-9]*) echo 'tmux returned an invalid window ID.' >&2; exit 1 ;;
   esac
   ```

   The command substitution captures each created window ID once. An empty/invalid capture or any creation failure is fatal and must stop before marker operations. On the no-session path, attach to the explicitly created session after capture and validation. Do not start `omx exec` as the `new-window` or `new-session` command.
2. Verify the pane is a shell in the exact directory. Record the current session IDs for that directory and the launch start time before starting OMX.
3. Use `omx exec` so the non-interactive run receives OMX's repository guidance. Pass the selected directory with `--cd` and the prompt with stdin (`-`). For a long prompt, put it in a temporary file with restrictive permissions. Load the exact command into a fresh named tmux buffer, show and verify it, clear the shell line with `C-u`, paste with bracketed paste, then submit with `Enter`. If requested, scope `OMX_AUTO_UPDATE=0` to this `omx exec` process only. Do not use shell `exec`; the shell must remain the pane's parent process.
4. Include `--json` so the output contains Codex's `thread.started` event and exact `thread_id`. Capture that ID and verify it against the post-launch Scout list by exact `cwd` and launch time. If the JSON event is absent, use the same pre/post Scout comparison as the fallback; if zero or multiple roots match, report candidates and leave the ID unresolved.
5. Store the confirmed ID on the exact captured window target with `tmux set-option -w -t "$WINDOW_TARGET" @codex_session_id "$SESSION_ID"`, then verify with `tmux show-options -w -t "$WINDOW_TARGET" @codex_session_id`. Use the same `WINDOW_TARGET` value captured from tmux's creation output for both operations; never recompute it or substitute the current window. If session lookup, creation, or capture failed, do not attempt either marker operation. Finally capture the final message and exit status before reporting completion.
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
