# Repository workflow

## Git data safety

Do not run `git reset` to resolve sync conflicts, update a checkout, or remove local changes unless the user explicitly approves that specific reset. Never use it to discard or overwrite uncommitted local work.

## Launch Autopilot in the existing tmux session

When starting an Autopilot run from the existing `omx-review` tmux session, open a dedicated window rather than reusing another pane. Use a unique issue-specific worktree name; do not pass a generic name such as `feat` alone. Keep the Autopilot invocation single-quoted inside the shell command so `$oh-my-codex` reaches Codex literally instead of being expanded by the shell.

Example for `scout-13`:

```sh
tmux new-window -t omx-review -n autopilot-scout-13 \
  -c "$HOME/tools/codex-session-scout" /bin/sh

tmux set-buffer -b autopilot-scout-13 -- 'omx --xhigh --madmax --worktree=feat/scout-13 "\$oh-my-codex:autopilot scout-13. After the full chain completes, commit and push the feature branch, create a PR targeting main, merge it only after required checks and reviews pass, and verify the merge. Never bypass branch protection; if a required human approval blocks merging, report the blocker instead of claiming completion."'
tmux show-buffer -b autopilot-scout-13
tmux send-keys -t omx-review:autopilot-scout-13 C-u
tmux paste-buffer -t omx-review:autopilot-scout-13 -b autopilot-scout-13 -p -d
tmux send-keys -t omx-review:autopilot-scout-13 Enter
tmux capture-pane -p -S - -t omx-review:autopilot-scout-13
```

Keep the shell as the pane's parent and start OMX from that shell rather than as the tmux pane command. This leaves the tmux window available after OMX exits. After `Enter`, inspect the captured pane and confirm the exact task is in the submitted conversation outside the composer and that the composer is clear or assistant activity is visible. If only draft text remains, an update question appears, or the evidence is ambiguous, do not claim acceptance or proceed to the session-ID marker; relay any update question verbatim and wait. Only after acceptance is proven, capture the exact session ID from Codex Session Scout, match it to the launch time and `cwd`, and set the window's `@codex_session_id` option. Use a short lowercase kebab-case window slug; resolve collisions with a small numeric suffix instead of a hash.

For another issue, consistently replace the window suffix, `feat/<issue-id>` worktree, and Autopilot issue ID. The `--madmax` flag bypasses Codex approvals and sandbox; use it only when that elevated execution mode is explicitly intended. It does not authorize bypassing repository branch protections or required human reviews.

Autopilot completion includes its full `deep-interview -> ralplan -> ultragoal` chain, implementation, verification, and required review/QA. Only after those stages succeed should the agent commit and push, open a PR against `main`, merge it when required checks and reviews pass, and verify the merged state. If a human-only approval or other required gate blocks the merge, report the exact blocker and do not claim completion.
