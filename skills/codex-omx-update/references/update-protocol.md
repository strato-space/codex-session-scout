# Update protocol

## 1. Inventory and prove targets

Use the bundled `codex-session-scout` command to inspect recent local sessions and their exact root/child identities. Reconcile duplicate root and child records before acting. For each candidate, record:

- tmux session, window index/name, and exact pane locator;
- full session UUID, runtime kind (`codex` or positively identified `omx`), and original session-start cwd;
- Scout state and source/timestamp, plus fresh pane/process evidence and timestamp;
- state, planned action, stop cause/evidence, and any uncertainty.

Scout logs are evidence of recorded events only. `running`, `stale`, and `completed` are not live-process proofs. A tmux window name, pane ID, or PID is a container locator, not a session identity. A current root needs matching full UUID and cwd plus direct pane binding evidence before a key is sent. Keep root/Leader as the only resume target; do not independently stop or resume its children. Treat unrecognized, duplicate, stale, or contradictory records as unknown and skip them.

Persist a new private manifest at `$CODEX_HOME/omx-update/<unique-name>.json` (or `~/.codex/omx-update/<unique-name>.json` when `CODEX_HOME` is unset), outside the active repository. The helper rejects a manifest anywhere else. Resolve `scripts/update_manifest.py` from this skill's installed bundle using the host's supported skill-resource mechanism; do not hardcode a cache version or copy the helper elsewhere. The helper creates `omx-update` as an owner-only directory and refuses an existing directory with broader permissions; it creates each manifest exclusively with owner-only permissions and never overwrites a prior file. Record evidence references rather than transcripts. The helper serializes each manifest mutation with an OS lock, then validates and atomically saves the state transition. The helper enforces the recorded state machine but does not inspect or prove the external evidence; a manifest is a crash-recovery record, not proof that a process stopped or an update succeeded.

Use this helper sequence, substituting the unique absolute manifest path and the observed evidence/version values:

```sh
python3 <skill-root>/scripts/update_manifest.py create <manifest.json> --mode stable [--force]
python3 <skill-root>/scripts/update_manifest.py installation <manifest.json> --tool codex|omx --method <detected-install-method> --scope <detected-install-scope> --version <observed-version> --evidence <source-ref>
python3 <skill-root>/scripts/update_manifest.py target <manifest.json> --session-id <full-uuid> --runtime codex|omx --cwd <original-absolute-cwd> --tmux-session <exact-session> --window-index <index> --window-name <name> --pane <exact-pane> --disposition stop-pending|stopped|completed|closed|blocked --evidence <source-ref> --observed-at <ISO-timestamp> [--stop-method graceful-exit|already-stopped|force:<observed-method>]
python3 <skill-root>/scripts/update_manifest.py finish-stop <manifest.json> --session-id <full-uuid> --disposition stopped|stop-blocked --evidence <post-action-source-ref> --observed-at <ISO-timestamp>
python3 <skill-root>/scripts/update_manifest.py seal-inventory <manifest.json> --evidence <inventory-coverage-ref>
```

Record one target for each relevant root, including completed/closed roots and any blocked/unknown root. Before sending a graceful exit or force interrupt, persist that exact target as `stop-pending` with its action method. Afterward, use `finish-stop` with fresh exact-target evidence to record `stopped` or `stop-blocked`. A crash leaves the durable intent pending; inspect fresh state and resolve it with `finish-stop`, without automatically repeating the action. The helper refuses to seal an inventory containing a blocked, pending, or stop-blocked root and refuses update steps before a sealed inventory. Do not mark an ambiguous candidate completed/closed to get past the barrier.

The helper also requires install method, scope, and pre-update version evidence for both Codex and OMX before it will seal the inventory. This pins the update sequence to the already-installed scope.

## 2. Establish the all-target stop barrier

Do not invoke either updater until every intended eligible root is verified stopped.

### Graceful default

For a positively identified running turn, poll exact Scout and pane evidence at bounded intervals (at most three checks over five minutes; stop earlier on ambiguity or an explicit failure). Record the observed terminal cause. This includes normal completion, quota/usage-limit notice, HTTP 403, communication/network/server error, and other termination; do not collapse those causes together. A quota notice and a separate 403 remain distinct. Do not infer completion from elapsed time or silence.

When the exact Codex TUI is visibly at an input-ready composer, send `/exit` once to that exact pane and verify that the same target exited. A stopped process needs no keystroke. A non-Codex runtime may be closed only through its positively identified, documented graceful path. If the TUI is waiting for input but composer focus/readiness is not visible, if a permission/question dialog is open, or if identity is uncertain, do not send keys.

If any intended target cannot be proven stopped within the bound, stop before upgrades. Report which roots were stopped, which remain active/unknown, their exact evidence and limit, and that no updater was started. Do not silently drop a candidate to pass the barrier.

### Explicit `--force`

Force applies only to positively identified exact roots that remain active. First inspect the running TUI's current interrupt hint or its effective keymap; do not assume a key binding when the user has remapped it. Send one supported interrupt action to the exact pane and verify that the same full session/turn stopped. Do not send Esc twice, send a follow-up `/exit`, kill a PID by name, or kill a whole tmux session. If one interrupt leaves the TUI alive or its result is uncertain, finish the recorded action as `stop-blocked` and block upgrades; do not issue another disruptive command under that intent.

Before acting, persist the exact root ID, pane, cwd, evidence references, selected interrupt action, and timestamp as a `stop-pending` action intent in the durable manifest. After the interrupt, verify the target again and persist the outcome with `finish-stop`; if the action result is uncertain, use `stop-blocked`. A forced interrupt does not authorize skipping the stop barrier.

## 3. Record install provenance and update

Before updates, record `codex --version` and `omx --version`, plus the install method/scope for both tools. Inspect the active mode rather than assuming a global npm install. Preserve plugin versus user/legacy mode and its scope. Do not edit user-authored `AGENTS.md`, Codex config, OMX config, or dirty worktrees. Record exact commands, exit codes, and the same version commands after updating; never bake a version number into the skill.

### Stable/default

After the full stop barrier, run and verify in order:

```sh
codex update
codex doctor
omx update --stable
omx doctor
```

For each step, first run `update_manifest.py start-update --pre-version <observed-version>`, then run exactly the command it reports. Record the observed exit code and post-command version with `finish-update`. The helper rejects out-of-order steps, retrying an unresolved start, and starting the sequence without the complete inventory/install record. If the machine or helper stops during a command, inspect the tool/version state and output before recording its result; never rerun an uncertain command automatically. Each step must exit successfully before the next step. If any step fails, stop the sequence, preserve the manifest, report which runtime/setup assets changed, and do not auto-resume sessions. Use supported setup/doctor paths only where needed to refresh generated setup assets. Do not overwrite user-authored files or silently change install scope.

### Preview (`--dev`)

`omx update --dev` is the supported OMX preview update path; follow it with `omx doctor`. Codex has no portable `codex update --dev` command. For an npm-managed Codex install only, the alpha dist-tag selects the live preview version. Record the Codex scope as `global` or `prefix:<absolute-prefix-path>`; `start-update` accepts `npm install -g @openai/codex@alpha` for `global`, or requires the exact recorded prefix in an `npm install -g --prefix <path> @openai/codex@alpha` command. It rejects commands that change the recorded method or scope. For another install method, use only a supported method that updates the existing install in place. If safe channel switching is not supported for that method, fail with an actionable explanation; never create a second Codex installation or change installation mode to reach preview. When recording the preview update with `start-update`, pass its exact argv using `--command-json` so the manifest records the command actually used.

When both `--dev` and `--force` are requested, finish and verify the same force-stop barrier first, then run the preview sequence. `--force` never bypasses install-method, identity, version, or doctor checks.

Search for an equivalent upstream Codex request only if read-only lookup is available and necessary. If none exists, report the proposed issue text and link/recorded search evidence as a recommendation. Creating an upstream issue is a separate external write and requires explicit user authorization. Leave scout-29's upstream-issue acceptance unmet without that authorization.

## 4. Resume once, by exact identity

Resume only after all requested Codex and OMX update and doctor steps succeeded. Reconcile the manifest before resuming so retries do not duplicate completed actions.

- Resume each exact root stopped by this run, including forced/interrupted roots and pre-existing stalled/wait-user roots that were included in the stop set.
- Skip roots positively shown completed, closed, or already live; report each skip and its evidence.
- Use `omx resume FULL_SESSION_UUID` only for a positively identified OMX root. Use `codex resume FULL_SESSION_UUID` only for a positively pure Codex root.
- Use each root's original cwd and full UUID. Do not use `-w`, a partial ID, or the child ID.
- Persist a resume-intent record before invoking the resume command, then record its exact exit code and verify that the resumed process matches the same root UUID/cwd. A previously recorded successful resume must not run again.

Use `start-resume --session-id <full-uuid>` to append the intent and retrieve the exact `argv` and original cwd. After invoking that command, call `finish-resume` with its exit code and the observed full UUID/cwd. The helper marks a mismatched or uncertain start `unknown` and refuses a second resume attempt for that target.

If resume fails, or identity cannot be verified, keep that manifest entry pending/unknown and report the exact recovery command/evidence needed. Do not retry an uncertain start. Preserve all prior transition records.

## 5. Final report

Report target inventory/coverage, stopped and skipped roots, causes, exact update commands and exit codes, pre/post versions, install provenance/mode/scope, generated setup/plugin-cache changes if known, and resume results. Distinguish observed state from inference and unknown coverage. State whether the full stop barrier passed and whether either updater ran. Preserve the manifest path for partial failure. Do not claim scout-29 complete while its external issue criterion remains unmet.

Tests for this skill must use fake Codex/OMX/tmux/Scout data only. They must not call update endpoints, access real session panes, touch global installs, or rewrite user data.
