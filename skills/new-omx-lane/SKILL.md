---
name: new-omx-lane
description: Start an interactive OMX task in a dedicated tmux window; use when the task needs the Codex TUI or user interaction, not for non-interactive jobs.
---

# New interactive OMX lane

Start the user's request in its own interactive Codex TUI inside a new tmux window.

## Choose the window and directory

- Before launch, inspect the immediate children of `~/tools` and identify the exact Git repository relevant to the task from its root and remote identity. Do not use Codex Session Scout to locate repositories; use Scout only to match new Codex sessions to tmux windows. Set `REPO_DIR` to the selected repository root. If the task names a directory inside that repository, use that exact directory as `DIR`; otherwise use `REPO_DIR`. Confirm `DIR` exists and tell the user which directory the lane will use.
- Check the selected repository's status, then update it with `git -C "$REPO_DIR" pull` before launching OMX. Preserve existing local edits; if the pull cannot complete safely, stop before launch and report the blocker.
- Inspect the selected repository for a configured issue tracker before launch (for example, `.beads/` and `bd`). Search for an existing matching issue, verify and reuse it when found or supplied, and register the task only when no matching issue exists. Do not create a duplicate issue. Put the issue ID and title on the first line of the prompt sent to OMX, followed by the user's original request unchanged. If no issue tracker is configured, send the original request unchanged. If registration is blocked, report the blocker before launch.
- Reuse the current tmux session when running inside tmux. Create a tmux session only when none is available and the user still asked for a tmux lane.
- Keep the window name short and unique, such as `fix-pr20`. If it already exists, choose another short name; do not replace or reuse its pane.
- Never stop, replace, or otherwise interrupt a process in an existing window (including an active task such as `analyze-names`); create a separate dedicated window. `-w` / `--worktree` creates a worktree; use it only when the user explicitly requests a new worktree.

## Launch: tmux first, OMX second

1. Create a shell-only pane in the selected directory, at the last position in its tmux session, and capture its exact tmux window ID. In an existing session, insert after the highest-numbered window using the `:$` target. A new session has only this window, so it is already last. If `$TMUX_PANE` is set, derive the session from that pane. If `$TMUX_PANE` is absent while `$TMUX` is set, fail closed because reuse is requested without a reliable active pane. Only when both are absent, define a unique session name before creation. Use this fail-closed pattern with the selected `DIR` and collision-free `SLUG`:

   ```sh
   if [ -n "${TMUX_PANE:-}" ]; then
     SESSION_NAME=$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}') || {
       echo 'Cannot resolve the session from TMUX_PANE.' >&2; exit 1;
     }
     [ -n "$SESSION_NAME" ] || { echo 'Resolved session name is empty.' >&2; exit 1; }
     WINDOW_TARGET=$(tmux new-window -a -t "$SESSION_NAME:\$" -n "$SLUG" -c "$DIR" -P -F '#{window_id}' /bin/sh) || {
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

   LAST_WINDOW_TARGET=$(tmux display-message -p -t "$SESSION_NAME:\$" '#{window_id}') || {
     echo 'Cannot verify the last window in the tmux session.' >&2; exit 1;
   }
   [ "$LAST_WINDOW_TARGET" = "$WINDOW_TARGET" ] || {
     echo 'The new window is not last in its tmux session.' >&2; exit 1;
   }
   ```

   The command substitution captures each created window ID once. Empty/invalid capture, failed last-window verification, or any creation failure is fatal and must stop before marker operations. On the no-session path, attach to the explicitly named session after capture and validation. Do not start `omx` as the `new-window` or `new-session` command.
2. Verify the pane is a shell in the exact directory. Record the current session IDs for that directory and the launch start time before starting OMX, so the new session can be distinguished from older candidates. Scout is only for matching the launched Codex session to its tmux window.
3. Load only `OMX_AUTO_UPDATE=0 omx` into a fresh, named tmux buffer. This starts the interactive Codex TUI and lets OMX manage its tmux/HUD split in the dedicated window. `OMX_AUTO_UPDATE=0` is the supported launch-time update-check suppression documented by the installed OMX README. Do not pass `--direct` or set `OMX_LAUNCH_POLICY=direct`: local OMX help and implementation define direct mode as disabling OMX tmux/HUD management. Do not use shell `exec`; the shell must remain the pane's parent process.
4. If buffer creation or verification fails, do not paste or submit. If Codex shows an update question, relay its exact text to the user and wait for their answer; never choose one for them. Do not deliver the task until the update question has been resolved by the user.
5. Build the exact prompt payload as the issue ID and title on the first line, a blank line, then the user's unchanged request bytes, including any final newline. If no issue tracker is configured, use only the unchanged request bytes. Treat the payload as data rather than shell source. From the controlling shell, encode it as Base64 ASCII and pass only that encoded data to a short Python stdlib decoder (for example via a quoted data-only input); do not interpolate the request into a shell command. Decode with `base64.b64decode(..., validate=True)`, write the bytes to a temporary file, read them back, and require byte-for-byte equality plus a matching Base64 re-encoding before proceeding. Load that file into a fresh named tmux buffer with `tmux load-buffer -b "$TASK_BUFFER" "$TASK_FILE"`. Verify the named buffer with `tmux show-buffer -b "$TASK_BUFFER"`, save it to a second temporary file with `tmux save-buffer -b "$TASK_BUFFER" "$CHECK_FILE"`, and require `cmp -s "$TASK_FILE" "$CHECK_FILE"`. If any verification fails, do not paste or submit.
6. Only after the byte checks pass, clear the target TUI composer with `tmux send-keys -t "$WINDOW_TARGET" C-u`, bracketed-paste the named buffer with `tmux paste-buffer -t "$WINDOW_TARGET" -b "$TASK_BUFFER" -p -d`, and submit with `tmux send-keys -t "$WINDOW_TARGET" Enter`. Do not type shell commands in the foreground OMX pane. Capture the full post-submit pane scrollback (for example, `tmux capture-pane -p -S - -t "$WINDOW_TARGET"`) and verify that the exact task appears in the submitted conversation outside the composer and that the composer is clear or assistant activity is visible. Composer-only text, an update prompt, byte mismatch, or ambiguous/partial evidence is not success: do not claim acceptance; relay any update question verbatim and wait, never answer it.
7. Once the post-submit evidence proves the exact task was accepted, confirm the TUI is working. Then list recent sessions with Codex Session Scout and compare them to the pre-launch snapshot. Capture the one new root session whose recorded `cwd` and start time match this launch. If zero or multiple candidates match, report the candidates and mark the session ID unresolved; never guess from a window name or prompt text.
8. Store the confirmed ID on the exact captured window target with `tmux set-option -w -t "$WINDOW_TARGET" @codex_session_id "$SESSION_ID"`, then verify it with `tmux show-options -w -t "$WINDOW_TARGET" @codex_session_id`. Use the same `WINDOW_TARGET` value captured from tmux's creation output for both operations; never recompute it or substitute the current window. If session lookup, creation, or capture failed, do not attempt either marker operation. Report the full ID, slug window name, and `omx resume $SESSION_ID` command.

The pane is an interactive shell with OMX running in the foreground. When the Codex TUI exits, control returns to that shell and the tmux window remains available for `tmux attach`/`tmux select-window` and later resume.

Use the configured Scout installation to capture the ID after launch:

```sh
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list \
  --view ops --active-within 10m --format json
```

Compare full IDs, exact `cwd`, and `started_at` against the pre-launch snapshot. Require exactly one new matching root before setting the tmux marker.

## Window naming

Use a short lowercase kebab-case slug based on the task or issue, such as `fix-pr20` or `autopilot-scout-13`. Keep it around 8–18 characters. Check for collisions first and append a small numeric suffix (`-2`, `-3`) if needed; do not use long hashes or replace an existing pane.

Keep user task text literal when it contains `$` or shell metacharacters. Do not use `--madmax` or bypass approval/sandbox settings unless the user explicitly asks for that execution mode.

## Report

Give the tmux session/window, exact working directory, launch command, and evidence that the task was accepted. Report any update prompt or launch blocker without guessing at a response.
