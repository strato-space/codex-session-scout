---
name: recover-sessions-after-restart
description: Find post-restart Codex sessions, group child threads under their root, and reopen selected threads without sending a new prompt.
---

# Recover sessions after restart

Use this skill after a restart. Scout labels come from logs and do not prove that a session is live or that its Codex Goal is complete.

For discovery and active-session checks, start with the relevant cwd or exact
session IDs and a 24-hour activity window. Never search full session files
without a time or directory constraint. Inspect exact IDs for evidence once
identified. Expand the time window or directory scope only if no relevant
results are found, retaining a bound. Use full-file search only when explicitly
requested and appropriate.

## Resolve bundled tools

Resolve this loaded skill's directory first. The Scout executable is at the
relative sibling path `../codex-session-scout/scripts/codex-session-scout`; the
launch helper is at `scripts/launch_locked.py`. Claude Code plugin skills expand
`${CLAUDE_SKILL_DIR}` in skill markdown. Codex does not document a
skill-directory environment variable, so use the actual source path of this
loaded skill shown in the active skill entry/context and set `SKILL_DIR` to its
containing directory. Do not assume Claude substitutions work in Codex, and do
not guess a home/cache/version path.

```sh
SKILL_DIR="${CLAUDE_SKILL_DIR:-}"
# On Codex, set SKILL_DIR from the exact active skill source path in context.
SCOUT_SCRIPT="$SKILL_DIR/../codex-session-scout/scripts/codex-session-scout"
LAUNCH_SCRIPT="$SKILL_DIR/scripts/launch_locked.py"
if [ -z "$SKILL_DIR" ] || [ ! -x "$SCOUT_SCRIPT" ] || [ ! -f "$LAUNCH_SCRIPT" ]; then
  printf 'Cannot find the bundled Scout or recovery helper relative to the loaded skill; resolve this installed skill root and check the plugin installation.\n' >&2
  exit 2
fi
```

Every command example below is a fragment. Prepend this resolver block in the
same shell invocation; shell variables do not carry between separate tool
calls. Do not run a fragment by itself.
For host substitution details, see the
[Claude Code skill directory variables](https://code.claude.com/docs/en/skills#available-string-substitutions)
and [Codex plugin resource layout](https://developers.openai.com/plugins/build/plugins#path-rules).

## Find roots and show candidates

1. Discover sessions with Codex Session Scout:
   ~~~sh
   uv run "$SCOUT_SCRIPT" list --view ops --active-within 24h --cwd /relevant/project --format json
   ~~~
   For each possible root, keep the full ID, session path, recorded cwd, runtime, and latest task/turn status. Run recovery-evidence FULL_ID --format json. If evidence is partial or a failure detail is missing, inspect a bounded tail of the exact session log. Use full fetch only when explicitly requested and appropriate.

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

## Latest-work outcome and recovery action

Keep three things distinct: session/runtime state, the latest relevant turn outcome, and the recovery action. A terminal `task_complete` says only that the turn ended; check `payload.error` on every terminal event, including `task_complete`. Preserve each material terminal signal with source, exact session/turn identity, event type, raw error, HTTP status, quota/limit evidence, and reset time when available. Derive action from the latest relevant work only; older failures do not override a later success.

Classify each candidate as `restore_only`, `restore_and_continue`, `skip_live`, or `unresolved`, and show the evidence/reason. An in-progress latest turn (start without a terminal) is restored and continued through the appropriate native `resume`/`continue` or positively verified native Goal-resume mechanism. Never replay the original user prompt as a new task. Idle/closed sessions and fresh latest successes are restored only: send no prompt, continue, resume, or other work-triggering command. Conflicting/insufficient evidence means restore only and report why. Keep duplicate-runtime checks; never launch a second runtime when positively shown already live.

“Fresh” means at most 24 hours since latest relevant activity (the existing recovery-discovery window); this threshold is explicit and is not evidence that the task succeeded. A stale/older success still does not authorize replay or continuation.

A latest-turn HTTP 403 or positively evidenced, non-quoted/non-negated exhausted usage/quota limit is eligible for one bounded automatic continuation. Honor a valid recorded timezone-qualified reset and do not continue before it. If no valid reset is recorded, do not wait indefinitely: perform the one bounded continuation and report reset timing unresolved. Conflicting/multiple reset times and other conflicting/insufficient evidence resolve to restore-only. Preserve raw evidence, status, reset candidates, identity, and source. If the automatic continuation fails (including another 403), preserve/report the new failure and stop retries in that recovery pass. This post-restart rule supersedes older advisory-only or permanent/auth-403 stop restrictions below; it does not authorize a second attempt.

## Open the selected root

- Immediately before launch, check the default server with `tmux list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. Discover conventional socket files with `find "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)" -type s -print`; preserve its diagnostics and check its exit status. A find error, unreadable/absent directory that prevents accounting, or empty result without a successful inventory makes the scan incomplete. For each result stored as `SOCKET`, query `tmux -S "$SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. When `$TMUX` is set, extract its socket (the value is `socket,pid,index`) with `TMUX_SOCKET=${TMUX%%,*}` and query `tmux -S "$TMUX_SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. Inspect current-user tmux server command lines using `ps -U "$(id -u)" -ww -o pid=,ppid=,ruid=,uid=,command=` for additional `-S PATH` arguments. For each current-user tmux server PID, inspect Unix socket records with `lsof -nP -a -p "$PID" -U -Fn`; strip the leading `n` from each name record and query each concrete socket path using `tmux -S "$SOCKET" list-panes -a -F '#{session_name}:#{window_index}.#{pane_index} #{pane_pid}'`. If lsof errors or no unique socket path can be obtained, mark the scan incomplete. These checks do not guarantee arbitrary custom socket locations are discoverable.
- If a live server/socket cannot be located or queried, or you cannot establish that active `-S` locations were inventoried, mark the scan incomplete. Incomplete, missing, unreadable, or ambiguous evidence means continue with `resume` and explicitly report a warning that names the failed/unknown inventory step, says arbitrary sockets/processes may be outside the probes, and acknowledges that a duplicate may remain. Do not describe this as a clean negative, a unique session, or an exactly-once guarantee. Adversarial check: if `lsof` fails and custom-socket coverage is unknown, `resume` is still permitted but the warning must state that gap and residual risk; if a positive same-ID-and-path duplicate is found, skip launch even when another part of the scan is incomplete.
- Use the pane PIDs and a fresh current-user snapshot from `ps -U "$(id -u)" -ww -o pid=,ppid=,ruid=,uid=,command=` (do not use `-a` or `-x`). For each pane PID, recursively follow rows whose PPID is that PID or a discovered child PID to inspect its process tree; also consider all current-user Codex/OMX runtime candidates. Retain PID/PPID and real/effective UID fields.
- A positive duplicate requires the same actual live Codex/OMX runtime to have the exact canonical full session identity as a runtime session selector/native session record AND authoritative association to the selected absolute session path. For CLI candidates, `resume FULL_ID` counts only when it is the recognized argument sequence of the actual Codex/OMX runtime PID itself; never accept a wrapper/helper/ancestor argv or matching prompt substring. If that PID exposes no such selector, require its native session-specific ID record; otherwise evidence is ambiguous and requires warning plus `resume`. On macOS, inspect that candidate PID's open-file records with `lsof -nP -a -p PID -Fn`; strip the leading `n` from each `-Fn` record and compare the remaining name to the selected absolute path exactly; an equivalent native session-specific record is acceptable. Helper arguments, ancestors, and ordinary prompt/argv text are not proof. Confirmed ID+path match means skip launch; a warning never overrides positive duplicate evidence. A complete scan with no match proceeds normally. The scan-to-launch check has an unavoidable TOCTOU race.
- State the recorded cwd before launch. Launch from that exact existing directory. Do not pass -w or create a worktree.
- Use the Desktop app's own resume route for Desktop. For CLI/OMX, use the repository helper with the exact ID, session path, and cwd:
  ~~~sh
  python3 "$LAUNCH_SCRIPT" \
    --session-id FULL_ID \
    --session-path /exact/session/path/FULL_ID.jsonl \
    --cwd /exact/recorded/session/cwd \
    --window-name resume-root \
    -- omx resume FULL_ID
  ~~~
  Use codex resume FULL_ID only for a pure Codex CLI session. Do not route a known OMX session through direct Codex resume.
- The helper's lock coordinates cooperating helper calls only; it is not host-wide enforcement and does not protect against manual or other non-cooperating launches. The scan-to-launch check also has an unavoidable TOCTOU race.
- For `restore_only`, opening/restoring is inspection only: leave its composer empty and send no work-triggering command. For `restore_and_continue`, use only the authorized native resume/continue/Goal-resume action and never send a new prompt. A latest-terminal 403 or exhausted limit is eligible for exactly one bounded automatic continuation as specified above; older failures do not determine the action.
- Inspect the live tmux pane after launch. Read every dialog before acting; do not overlook a Resume Paused Goal prompt. Confirm the full ID, title, cwd, and empty composer.

## Saved Goals

- Task/turn status and native Goal state are separate evidence. A task failure (including 403/quota) does not by itself prove that the Goal is complete or that it should be retried.
- If a Resume Paused Goal dialog appears, inspect both the current native Goal objective/status and the dialog. Confirm the Goal belongs to the selected root, is unfinished (for example, native status is active rather than complete), and that the dialog identifies this same Goal as paused. The dialog is evidence of the thread's pause state; it does not replace checking the native Goal object.
- Use native Goal-resume only when the unfinished Goal is positively identity-matched to the selected root and its paused/incomplete status is verified. For `restore_only`, leave the Goal paused and composer empty. For `restore_and_continue`, use the verified native Goal-resume mechanism as the one bounded authorized continuation; do not send a separate user prompt or type into the composer.
- If the Goal is complete, absent, mismatched, or its status/identity is unclear, do not resume it; classify the action as restore-only/unresolved and report the evidence gap.

## Report

Report each candidate’s exact session ID/path, child grouping, session/runtime state, latest turn/outcome, recovery action, source-correlated evidence, exact cwd, launch command/window, reset timing, and monitoring result. Distinguish restore-only from restore-and-continue and observed advancement from presumed success; report skipped/unresolved candidates and why.
