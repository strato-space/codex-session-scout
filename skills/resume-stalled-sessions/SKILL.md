---
name: resume-stalled-sessions
description: Recover a stalled Codex or OMX turn when its exact session and failure evidence can be verified; use for an interrupted live session, not post-restart session discovery.
---

# Resume stalled sessions

Use the repository's [Codex Session Scout](../codex-session-scout/SKILL.md) commands and evidence rules. Identify the exact target session before acting; Scout-derived status is not proof of process liveness or task completion.

Inspect structured evidence first. Run `codex-session-scout recovery-evidence FULL_SESSION_ID --format json`; when coverage is partial/unavailable or quota, 403, or failure detail is missing, inspect `codex-session-scout fetch FULL_SESSION_ID --format json` and preserve the original event, exact file/line or record reference, timestamp, and full session/turn IDs. Only then use tmux pane/scrollback as a fallback, recording the exact tmux session/window/pane and capture time. Do not infer cause from status labels, missing records, an absent final, or an HTML body alone. Local `complete` coverage means only that the readable file was scanned.

When using tmux as fallback, inspect every relevant session/window/pane and scrollback, including OMX Leader panes whose composers are unfocused; do not rely only on the visible pane.

Choose the recovery action conservatively:

- Use `/goal resume` only when a saved goal is positively verified as valid, incomplete, and identity-matched to the target session.
- Use `continue` only when exact evidence establishes an interrupted non-goal turn. A missing, complete, mismatched, or unverifiable goal does not establish a non-goal.
- Otherwise stop and report; do not guess, kill processes, or delete state.

Treat a positive, non-quoted `usage limit`/`quota limit` finding as quota evidence even when its reset cannot be parsed. Emit/preserve it as `quota_unresolved` with reset unknown when reset text is missing, relative, malformed, contradictory, multiple, quoted, or negated; it blocks every retry before considering communication/transient or eligible-403 signals. A quoted or negated quota phrase itself is not a positive quota observation, but preserve it as unknown evidence. A valid quota notice with explicit reset is a service-declared quota state, not a 403. Do not retry before that reset. At/after reset, a quota-only retry recommendation requires sufficient evidence coverage and no other unresolved/unknown/unrecognized/contradictory relevant observation.

Treat an HTTP 403 HTML response as a distinct stop/failure observation with cause `unknown` unless stronger exact evidence establishes otherwise. A quota reset does not clear a separate 403. Never retry an uncertain or auth-related 403. This stalled-session policy is superseded for post-restart recovery by `recover-sessions-after-restart`: that workflow permits one bounded automatic continuation for latest-turn HTTP 403/limit evidence, while this skill remains advisory and does not itself launch or retry. Do not apply this older advisory-only restriction to post-restart recovery. Supported transient phrases are `communication interrupted`, `connection reset`, `connection timed out`, `network connection lost`, `temporary server error`, and `transient server error`. Preserve unknown cause as unknown.

There is no public action-gate or retry-history-check command: the `recovery-evidence` CLI reports local evidence only. Manually apply this advisory retry-history policy to the exact full target session plus recognized turn, using only explicitly enumerated histories demonstrated readable and searched. It may recommend at most one retry across quota/transient causes within those searched histories; it does not enforce a global budget, serialize concurrent operators, or provide host/exactly-once authority. Before recommending retry, report the exact current and relevant prior operator-session IDs, Scout source/reference, coverage, and any matched receipt evidence. Missing/incomplete relevant coverage or incomplete receipt linkage blocks. If no match appears, state exactly “no matching receipt found in searched histories”; that claim only concerns the searched histories and is not proof the allowance is globally unused.

Before an operator-performed retry, record a `recovery_attempt_receipt` in the Scout-readable current operator-session log and confirm it is visible via `fetch`. A receipt is local audit evidence, not authorization or concurrency control.

The operator receipt must include the complete current operator-session and target-session IDs, exact target turn, derived recovery episode ID if used, action, timezone-qualified `recorded_at`, exact source references for authorization evidence, and `retry_budget_consumed: true`, for example:

```json
{"type":"recovery_attempt_receipt","operator_session_id":"FULL_OPERATOR_SESSION_ID","target_session_id":"FULL_TARGET_SESSION_ID","turn_id":"TARGET_TURN_ID","recovery_episode_id":"FULL_TARGET_SESSION_ID:TARGET_TURN_ID","action":"quota_retry","recorded_at":"2026-12-13T02:00:00Z","authorization_evidence_refs":[{"source_kind":"session_log","source_ref":"/exact/path.jsonl:42","timestamp":"2026-12-13T01:59:00Z"}],"retry_budget_consumed":true}
```

The Scout helper never writes receipts or resumes sessions. If the receipt cannot be confirmed in `fetch FULL_OPERATOR_SESSION_ID --format json`, stop.

Do not resume duplicates or child sessions independently. A caller-generated episode ID cannot hide a prior receipt for the same exact target+turn; a distinct advisory episode requires positive structured evidence of a later target turn boundary.

After a recovery action, monitor stage/evidence advancement at most three checks across five minutes. At the first check showing no advancement, stop and report immediately; do not wait for the remaining checks. Three checks/five minutes is only a hard ceiling when no earlier stop condition occurs.

Report the exact session and turn, task, stage, action, result, raw supporting evidence and provenance (including quota/403 distinction when relevant), searched-history advisory evidence, and actual monitoring check count/time limit. State coverage limits and unknown causes; distinguish observed progress from an inferred outcome.
