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

- Immediately before launch, check the default server with `tmux list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. Discover conventional socket files with `find "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)" -type s -print`; preserve its diagnostics and check its exit status. A find error, unreadable/absent directory that prevents accounting, or empty result without a successful inventory makes the scan incomplete. For each result stored as `SOCKET`, query `tmux -S "$SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. When `$TMUX` is set, extract its socket (the value is `socket,pid,index`) with `TMUX_SOCKET=${TMUX%%,*}` and query `tmux -S "$TMUX_SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. Inspect current-user tmux server command lines using `ps -U "$(id -u)" -ww -o pid=,ppid=,ruid=,uid=,command=` for additional `-S PATH` arguments. For each current-user tmux server PID, inspect Unix socket records with `lsof -nP -a -p "$PID" -U -Fn`; strip the leading `n` from each name record and query each concrete socket path using `tmux -S "$SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. If lsof errors or no unique socket path can be obtained, mark the scan incomplete. These checks do not guarantee arbitrary custom socket locations are discoverable: if a live server/socket cannot be located or queried, or you cannot establish that active `-S` locations were inventoried, mark the scan incomplete and continue with `resume` plus an explicit warning.
- Use the pane PIDs and a fresh current-user snapshot from `ps -U "$(id -u)" -ww -o pid=,ppid=,ruid=,uid=,command=` (do not use `-a` or `-x`). For each pane PID, recursively follow rows whose PPID is that PID or a discovered child PID to inspect its process tree; also consider all current-user Codex/OMX runtime candidates. Retain PID/PPID and real/effective UID fields.
- A positive duplicate requires the same actual live Codex/OMX runtime to have the exact canonical full session identity as a runtime session selector/native session record AND authoritative association to the selected absolute session path. For CLI candidates, `resume FULL_ID` counts only when it is the recognized argument sequence of the actual Codex/OMX runtime PID itself; never accept a wrapper/helper/ancestor argv or matching prompt substring. If that PID exposes no such selector, require its native session-specific ID record; otherwise evidence is ambiguous and requires warning plus `resume`. On macOS, inspect that candidate PID's open-file records with `lsof -nP -a -p PID -Fn`; strip the leading `n` from each `-Fn` record and compare the remaining name to the selected absolute path exactly; an equivalent native session-specific record is acceptable. Helper arguments, ancestors, and ordinary prompt/argv text are not proof. Confirmed ID+path match means skip launch. A complete scan with no match proceeds normally. Missing, unreadable, or ambiguous evidence—or incomplete socket/process enumeration—means continue with `resume` and explicitly report a warning, never a clean negative. The scan-to-launch check has an unavoidable TOCTOU race.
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
- The helper's lock coordinates cooperating helper calls only; it is not host-wide enforcement and does not protect against manual or other non-cooperating launches. The scan-to-launch check also has an unavoidable TOCTOU race.
- Opening a completed task is for inspection: leave its composer empty. Continue only a task with positive evidence that it did not complete. Never send a new prompt as part of recovery. A terminal 403, quota, or other recorded failure is not a retry signal.
- Inspect the live tmux pane after launch. Read every dialog before acting; do not overlook a Resume Paused Goal prompt. Confirm the full ID, title, cwd, and empty composer.

## Saved Goals

This workflow opens the session with tmux and `resume` only; it never activates saved Goals. If a Resume Goal dialog appears, leave it paused. Never send `continue` to a session without a Goal.

## Report

Report the selected root ID, runtime, exact launch directory, short tmux window, outcome, and child sessions grouped under the root. Distinguish opening a composer from continuing a task, and report any failure evidence without retrying.
