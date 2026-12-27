---
name: codex-omx-update
description: >-
  Safely coordinate Codex and oh-my-codex updates while preserving exact local
  sessions and their work. Use for explicit requests to update Codex/OMX,
  including stable or preview updates and an explicitly requested force stop.
---

# Codex and OMX update

Run the coordinated update only when the user explicitly asks to update one or both tools. Read [the update protocol](references/update-protocol.md) before acting. The protocol is the source of truth for target identity, stop barriers, `--force`, update order, crash recovery, and resume.

Treat the Codex session UUID, OMX runtime, tmux pane, and process as separate identities. A Scout `running`, `stale`, or `completed` label is log-derived and does not prove process liveness or composer readiness. Inspect local Scout evidence first; use exact tmux pane/process evidence only to establish current runtime state. Never act on a title, window name, pane number, PID, or approximate session match alone.

Default to graceful shutdown. Before any stop action, persist an exact `stop-pending` intent in the private manifest; record its observed result with `finish-stop`. A crash leaves that intent unresolved and blocks inventory sealing until fresh evidence resolves it. Do not start either updater until every eligible root is positively identified and stopped. An ambiguous target, unavailable evidence, or target that remains active after the bounded wait blocks the update barrier. `--force` permits a verified, exact-target interruption and does not permit broad process or tmux-session termination.

Use the bundled `scripts/update_manifest.py` to persist a private, durable interruption/resume manifest in `$CODEX_HOME/omx-update/` (or `~/.codex/omx-update/` when `CODEX_HOME` is unset) before the first stop action. The helper rejects paths inside the active repository, requires an owner-only manifest directory/file, and locks each read/modify/write operation so concurrent callers cannot claim the same update or resume. It validates the stop barrier, supported update sequence, and once-only resume intent, then atomically records each step. It does not inspect Scout, tmux, processes, or install methods and does not send keys or execute updates; those facts/actions still require direct evidence and operator execution. Keep only the full session ID, runtime kind, original cwd, exact pane locator, evidence references, state transitions, commands/exit codes, versions, and resume results. Do not copy prompts, transcripts, credentials, or environment contents into it. Resume only after both requested update paths and doctor checks succeed; preserve and report the manifest after any failure so a later run can continue without repeating completed actions.

The upstream Codex feature request criterion in scout-29 remains unmet unless an authorized user explicitly approves creating an issue. Do not create it as part of this skill's normal update flow.
