---
name: new-omx-lane
description: Start an OMX task in a dedicated tmux window; use the interactive Codex TUI by default, or pass --exec for a non-interactive batch run.
---

# New OMX lane

Run the user's task in a dedicated tmux window. Default to the interactive Codex TUI. Use batch mode only when the request includes `--exec`, for example `$new-omx-lane --exec <task>`. The flag selects the mode; the remaining text is the task. Do not silently switch modes.

This remains the TUI-first skill; `--exec` is its explicit batch mode. The `codex-session-scout launch-lane --input-json ... --json` API uses the exact caller-provided slug and fails on collisions without trying a suffix. This manual workflow may select a numeric suffix after checking every collision.

## One-call `launch-lane` interface

Use the structured command when the caller provides a repository or directory,
an exact slug, and a requested mode. Feed JSON through stdin with a quoted
heredoc (or save it to a UTF-8 file and pass that path); JSON task text is data
and is never shell source:

```sh
codex-session-scout launch-lane --input-json - --json <<'JSON'
{
  "repository": "/absolute/path/to/repository",
  "task": "Implement this task exactly, including $() and backticks as literal text.",
  "slug": "scout-task-43",
  "mode": "exec",
  "beads": {"title": "Implement Scout task 43", "type": "feature", "priority": "P2"}
}
JSON
```

Input requires exactly one nonempty `repository` or `directory`, a nonempty
`task`, a lowercase kebab-case `slug` of 8–18 characters, and an explicit
`mode` of `tui` or `exec`. Optional `beads` accepts exactly one of `id` or
`title`, plus optional `type`, `priority` and `description`; configured Beads
must be resolved in the selected repository. `--json` is required. Stdout is
one JSON result object with `ok`, `stage`, `completed_stages`, canonical repo
and worktree paths, branch, issue/session IDs, tmux target, mode, accepted and
started flags, and a structured failure object. Stable failure stages are
`input`, `repository`, `beads`, `preflight`, `worktree`, `tmux`, `launch`,
`tui_acceptance`, `session_correlation`, and `marker`; success uses
`stage: "complete"`.

For `mode: "exec"`, Scout runs `OMX_AUTO_UPDATE=0 omx exec --json -` in the
verified shell-only tmux window and verifies its start, result, root-session
identity, and marker before reporting success. For `mode: "tui"`, Scout
currently fails closed at `tui_acceptance`: this CLI has no supported pane
observation interface to verify hook review, exact submitted content, a cleared
composer, and assistant activity. It reports that limitation without claiming
task acceptance or start. Use the existing manual flow below for interactive
TUI submission and its visible acceptance checks.

## Resolve the bundled Scout tool

The Scout executable is a sibling skill resource. Resolve the directory of this
loaded `SKILL.md`, then join the relative path
`../codex-session-scout/scripts/codex-session-scout`. Claude Code plugin skills
expand `${CLAUDE_SKILL_DIR}` in skill markdown. Codex does not document a
skill-directory environment variable; use the actual source path of this loaded
skill shown in the active skill entry/context and set `SKILL_DIR` to its
containing directory. Do not use Claude substitutions as Codex variables or
guess a home/cache/version path.

```sh
SKILL_DIR="${CLAUDE_SKILL_DIR:-}"
# On Codex, set SKILL_DIR from the exact active skill source path in context.
SCOUT_SCRIPT="$SKILL_DIR/../codex-session-scout/scripts/codex-session-scout"
if [ -z "$SKILL_DIR" ] || [ ! -x "$SCOUT_SCRIPT" ]; then
  printf 'Cannot find the bundled Scout script relative to the loaded skill; resolve this installed skill root and check the plugin installation.\n' >&2
  exit 2
fi
```

The command example below is a fragment. Prepend this resolver block in the
same shell invocation; shell variables do not carry between separate tool
calls. Do not run the fragment by itself.
See the [Claude Code skill directory variables](https://code.claude.com/docs/en/skills#available-string-substitutions)
and [Codex plugin path rules](https://developers.openai.com/plugins/build/plugins#path-rules).

## Prepare the task

1. Inspect immediate children of `~/tools`; identify the relevant Git repository from its root and remote. Do not use Codex Session Scout to locate repositories. If the task names a directory inside the repository, use it as `DIR`; otherwise use the repository root. Confirm and report `DIR`.
2. Check repository status and run `git -C "$REPO_DIR" pull`. Preserve local edits. Stop if the pull cannot complete safely.
3. If Beads is configured, search for a matching issue and verify/reuse it. Create one only if none matches. Send `ISSUE_ID: title`, a blank line, then the user's unchanged task. Without a tracker, send only the unchanged task. Stop if registration is blocked.
4. Choose a unique short lowercase kebab-case window slug (8–18 characters), and use the exact same `SLUG` as the worktree name by default. Check existing tmux window names, local branches, and `git -C "$REPO_DIR" worktree list --porcelain` before creating the window. Also check the expected path `"${REPO_DIR}.omx-worktrees/launch-${SLUG}"` for an existing file, directory, or symlink. On any collision, choose the next numeric suffix (`-2`, `-3`) and repeat all checks. Never replace, reuse, remove, or interrupt an existing window, worktree, branch, or process. If a collision appears after selection or OMX reports an existing worktree, stop and choose a fresh slug before launching again; leave the existing worktree untouched.

## Create the tmux window

Create a shell-only window in `DIR`, last in the selected session, and capture its exact window ID. Use the same `WINDOW_TARGET` for all later operations. If `TMUX_PANE` is set, derive the session from it. If `TMUX` is set but `TMUX_PANE` is missing, stop as ambiguous. If both are unset, select the first session from `tmux list-sessions`; if none exists, create a uniquely named session. For an existing session, use `:$` with `new-window -a`. Verify the captured ID is `@` followed by digits and that it is the last window. On a new-session path, attach to that explicitly named session after validation. Do not start OMX as the tmux creation command.

```sh
if [ -n "${TMUX_PANE:-}" ]; then
  SESSION_NAME=$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}') || exit 1
  [ -n "$SESSION_NAME" ] || exit 1
elif [ -n "${TMUX:-}" ]; then
  echo 'TMUX is set but TMUX_PANE is missing; refusing ambiguous session reuse.' >&2
  exit 1
else
  SESSION_NAME=$(tmux list-sessions -F '#{session_name}' 2>/dev/null | head -n 1)
fi
if [ -n "${TMUX_PANE:-}" ] || { [ -z "${TMUX:-}" ] && [ -n "$SESSION_NAME" ]; }; then
  WINDOW_TARGET=$(tmux new-window -a -t "$SESSION_NAME:\$" -n "$SLUG" -c "$DIR" -P -F '#{window_id}' /bin/sh) || exit 1
else
  SESSION_NAME="omx-${SLUG}-$$"
  WINDOW_TARGET=$(tmux new-session -d -s "$SESSION_NAME" -n "$SLUG" -c "$DIR" -P -F '#{window_id}' /bin/sh) || exit 1
fi
case "$WINDOW_TARGET" in @*) WINDOW_NUMBER=${WINDOW_TARGET#@} ;; *) exit 1 ;; esac
case "$WINDOW_NUMBER" in ''|*[!0-9]*) exit 1 ;; esac
LAST_WINDOW_TARGET=$(tmux display-message -p -t "$SESSION_NAME:\$" '#{window_id}') || exit 1
[ "$LAST_WINDOW_TARGET" = "$WINDOW_TARGET" ] || exit 1
```

Verify the pane is a shell in `DIR`. Before starting OMX, record the launch time and Scout session IDs for the expected worktree `cwd` (`"${REPO_DIR}.omx-worktrees/launch-${SLUG}"` for the TUI). Scout is for matching sessions to windows, not repository discovery.

## Run the selected mode

Immediately before submitting the launch, recheck the selected slug for window, branch, and worktree collisions, excluding the newly created `WINDOW_TARGET` from the window check. If any exist, stop and select a fresh slug. OMX can reuse an existing worktree, so never launch against one. Set `SLUG` to the selected window slug in the new pane shell using the verified launch buffer, since shell variables are not inherited from the controller. Always scope the documented update-check suppression to the command with `OMX_AUTO_UPDATE=0`. Do not use `--direct`, `OMX_LAUNCH_POLICY=direct`, or shell `exec`; keep the shell as the pane's parent. Load commands into a fresh named tmux buffer, verify the buffer before pasting, clear the target line, bracketed-paste, and submit. Treat prompt text as data, not shell source. For long prompts, use a restrictive-permission temporary file. Do not paste or submit if buffer verification fails.

### Default: interactive TUI

Load `SLUG=<selected-slug>; OMX_AUTO_UPDATE=0 omx --worktree="$SLUG"` into the launch buffer, substituting the validated lowercase kebab-case slug for `<selected-slug>`. Verify the buffer before submitting it. If an update question appears, relay its exact text and wait; do not answer it. Do not submit the task until the update question is resolved.

#### Review Codex hooks before submitting

If Codex asks to review new or changed hooks, open `/hooks` (or choose Review hooks at startup). Inspect each pending hook's source and command. Trust only hooks from the installed, expected oh-my-codex plugin after checking the plugin identity, resolved plugin root, hook definition, and referenced script. A display name or a path containing `omx` alone is insufficient. Leave user, project, Orca, and other plugin hooks untrusted unless the user separately authorizes them.

Use the per-hook review controls to trust the verified OMX hooks. Use `t` / Trust all only when every pending hook has been verified as OMX or the user explicitly authorizes all pending hooks for this launch. Do not edit Codex trust hashes or use `--dangerously-bypass-hook-trust`. If a hook's origin or script cannot be verified, leave it untrusted and report the blocker if it is required. Reopen `/hooks` to confirm the intended hooks are active before submitting. If tool calls still report `plugin contents changed; hook approval required`, review the current definitions again before continuing.

For Codex composer input, send the text and submit key separately. Allow 250 ms as a conservative settling interval after typing or bracketed paste, then send `C-m` in a separate tmux call. Capture the pane and verify that the command or prompt was submitted. If the exact text remains in the composer, recheck readiness and send one more isolated `C-m` after a short delay. Do not repeat Enter blindly when a menu, dialog, queued input, or assistant activity is visible. Apply this to `/hooks` as well as the task prompt. The delay is not a guarantee of submission.

If a verified hook is shown as trusted but tool calls still report changed plugin contents, the running Codex process may hold an older snapshot. Before submitting the task, exit the idle TUI and resume the exact confirmed session in the same worktree and shell environment. Review hooks again at startup and verify a harmless tool call. Never interrupt active work or guess the session ID; report the blocker if safe recovery cannot be established.

Build the prompt payload exactly, including its final newline. Encode it as Base64, decode with Python `base64.b64decode(..., validate=True)`, and verify byte-for-byte equality and matching re-encoding. Load it into a fresh named tmux buffer, verify using `show-buffer`, save it and compare with `cmp -s`. Only then clear the composer, paste and submit the task.

Capture full pane scrollback. Confirm the exact task is visible as a submitted message (not only in the composer) and the composer is clear or assistant activity is visible. If evidence is ambiguous, do not claim acceptance. Confirm the TUI is working.

### `--exec`: batch run

Before starting the batch, confirm the required OMX hooks are trusted for their current definitions. If review is needed, use the Codex hook review UI first. If that cannot be done safely, stop and report the blocker; do not bypass hook trust.

Use `omx exec` with the same named worktree, send the prompt through stdin, and include `--json`. OMX runs in the worktree root. If `DIR` names a subdirectory, use the corresponding path in the new worktree with `--cd`. With `SLUG` set in the pane shell as described above:

```sh
OMX_AUTO_UPDATE=0 omx exec --worktree="$SLUG" --json - < "$PROMPT_FILE"
status=$?
printf '\n[omx-exit-status=%s]\n' "$status"
```

Load and verify this exact command in a fresh tmux buffer before pasting/submitting. Capture the `thread.started` event and exact `thread_id`, final message, and exit status. If the JSON event is absent, use pre/post Scout comparison. Verify the ID with Scout by exact worktree `cwd` and launch time. If the run needs a human-only decision, stop and report the blocker; do not invent an answer or claim completion.

## Verify and report session identity

After successful launch evidence, list recent sessions:

```sh
uv run "$SCOUT_SCRIPT" list \
  --view ops --active-within 10m --format json
```

Compare full IDs, the exact worktree `cwd`, and start time to the pre-launch snapshot. Require exactly one new matching root. If zero or multiple candidates match, report them and leave the ID unresolved. Only with a confirmed ID, set and verify the marker on the exact captured window:

```sh
tmux set-option -w -t "$WINDOW_TARGET" @codex_session_id "$SESSION_ID"
tmux show-options -w -t "$WINDOW_TARGET" @codex_session_id
```

Never recompute or replace `WINDOW_TARGET`. If session lookup, creation, or capture failed, do not set the marker.

Report the tmux session/window, `DIR`, launch command, task acceptance or batch final result and exit status, full session ID, and `omx resume $SESSION_ID`. Include any blocker or validation gap. The pane remains available after the TUI or batch command exits.
