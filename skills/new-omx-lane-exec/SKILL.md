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

## Run the task

1. Use `omx exec` so the non-interactive run receives OMX's repository guidance. Pass the selected directory with `--cd` and provide the prompt as an argument or through stdin (`-`). For a long prompt, prefer a temporary file with restrictive permissions and feed it to stdin rather than embedding it in shell command text.
2. If the user asks to suppress the launch-time update check, set `OMX_AUTO_UPDATE=0` for this process only. Otherwise leave update behavior unchanged.
3. Start the command in the new tmux window and keep the output visible. Capture the final message and exit status before reporting completion.
4. Resolve important ambiguity with the user before launch. If the run reaches a human-only decision, stop and report that blocker; do not invent an answer or claim the task completed.

Do not use `--madmax` or bypass approval/sandbox settings unless the user explicitly requests that execution mode.

## Report

Give the tmux session/window, exact working directory, command, final result, exit status, and any blocker or validation gap.
