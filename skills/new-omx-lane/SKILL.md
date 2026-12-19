---
name: new-omx-lane
description: Start an interactive OMX task in a dedicated tmux window; use when the task needs the Codex TUI or user interaction, not for non-interactive jobs.
---

# New interactive OMX lane

Start the user's request in its own interactive Codex TUI inside a new tmux window.

## Choose the window and directory

- Reuse the current tmux session when running inside tmux. Create a tmux session only when none is available and the user still asked for a tmux lane.
- Use the exact directory the user named. Otherwise use the current working directory. Confirm it exists, inspect its repository identity when relevant, and tell the user which directory the lane will use.
- Keep the window name short and unique, such as `fix-pr20`. If it already exists, choose another short name; do not replace or reuse its pane.
- Start the lane in the selected directory. `-w` / `--worktree` creates a worktree; use it only when the user explicitly requests a new worktree.

## Launch and submit the prompt

1. Start `omx --direct` in the new window so the Codex TUI stays in that window. If the user asks to suppress the launch-time update check, start it with `OMX_AUTO_UPDATE=0`; keep that setting scoped to this launch. Otherwise leave the update behavior unchanged.
2. Load the exact user task into a fresh, named tmux buffer. Display and verify the buffer before pasting. Clear the new pane's composer with `C-u`, paste the named buffer with bracketed paste, delete the buffer, then submit with `Enter`.
3. If buffer creation or verification fails, do not paste or submit. If Codex shows an update question, relay it to the user and wait for their answer; never choose one for them.
4. Capture the pane after submission. Confirm that the prompt was accepted and the TUI is working on it; an empty composer alone is not proof.

Keep user task text literal when it contains `$` or shell metacharacters. Do not use `--madmax` or bypass approval/sandbox settings unless the user explicitly asks for that execution mode.

## Report

Give the tmux session/window, exact working directory, launch command, and evidence that the task was accepted. Report any update prompt or launch blocker without guessing at a response.
