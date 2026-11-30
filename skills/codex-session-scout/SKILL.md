---
name: codex-session-scout
description: Inspect local Codex session logs, review user requests with recorded final replies, find active threads, filter by title, session id, cwd, or repo path, and diagnose hook failures. Use when you need session history, activity, or local evidence about a reported failure.
---

# Codex Session Scout

Use this skill when the task is about local Codex session history, live thread activity, or diagnosing a reported hook/command failure.

Typical uses:

- find the sessions that are active right now
- locate a session by partial title, session id, cwd, or repo context
- inspect the derived `running`, `completed`, or `stale` status, with default `agent_type` visibility
- show the initial request/task, completed final answer, and status for a session with its subagent tree
- fetch a session and inspect the latest messages or raw events
- review user requests and recorded final replies in chronological order, preserving all extracted text without display truncation
- investigate generic `Hook failed` messages using local session, OMX, Codex app-log, and optional tmux evidence

## Commands

Run the bundled tool directly:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --view ops --active-within 24h
```

The pinned operational table is `Live, Age, Status, Agent, Session, CWD, Title`; `Age` is time since the session was created and `Live` is time since the last log activity. Always keep `Session` as the full UUID because it is copied into `codex resume <session-id>`; do not abbreviate it in summaries.

For a session-file record, `Status` is inferred from effective activity time and the last nonempty line: a timestamp within the running window with no readable `task_complete` event is `running`; a last nonempty line that parses as `task_complete` is `completed`; and activity outside the window without that event is `stale`. Effective activity time is file modification time, except zero-byte session files use `session_index.jsonl`'s `updated_at` when available. A recent zero-byte or unreadable file can therefore be labeled `running`. Every index-fallback record is labeled `stale`, even if the underlying session file exists but its record was filtered out. These labels do not directly inspect process state; `stale` does not prove a thread was stopped or cancelled.

Known filter limitation: filters run before session IDs are marked as seen. `--status stale` can therefore show a file-backed session whose actual session-file record was `running` or `completed`, while `--status running` may omit such records. `--active-within` prefilters by file modification time before applying the zero-byte index timestamp fallback, so a zero-byte session with recent index activity may reappear as `stale`. For a status check, start with an unfiltered list and inspect the session with `fetch` if the result matters.

Filter by a title fragment or id:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --query build --view ops
```

Use regex matching:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --regex 'review|worker' --view ops
```

Use path-aware filtering:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --view paths --cwd /home/strato-space/copilot
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --columns live,age,status,agent_type,id,cwd,repo,title --repo strato-space/copilot
```

Use full-text matching across raw session JSONL:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --source all --fulltext 'codex-plugin-session-repair-2026-03-21.md' --columns id,title
```

Use regex matching across raw session JSONL:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout list --source all --fulltext-regex 'Update File: .*codex-plugin-session-repair' --columns id,title
```

Fetch one session:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout fetch <session-id>
```

Follow one session in streaming mode (tail -f style):

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout follow <session-id>
```

Diagnose a visible hook failure such as `Hook failed / hook exited with code 1`:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout diagnose SESSION_ID --tmux-pane '%0' --since 30m
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout diagnose SESSION_ID --since 30m --format json
```

`diagnose` correlates the exact session with recent OMX native-hook records in
`<session-cwd>/.omx/logs/native-hook-*.jsonl`, warnings/errors from
`$CODEX_HOME/logs_2.sqlite` (default: `~/.codex/logs_2.sqlite`), and OMX
plugin-cache live-pin lock metadata. Use `--codex-log-db` or `--omx-log-dir`
when those logs live elsewhere. The time window is relative to now; narrow it
with `--since` when several sessions are active.

Use `--tmux-pane` only when the user asks to inspect a pane or provides its id.
It runs `tmux capture-pane` read-only and never sends keys or changes pane state.
The pane tail can contain private prompt text. A stranded mutation lock can be
identified when its owner exited, its expected `.stage-*` hard link is absent,
and a same-inode `.reclaim-*` link remains. This can block required live-pin
registration before native-hook dispatch. The diagnostic never removes locks
or pin files. If no matching logs or pin-lock evidence exists, preserve that
uncertainty instead of guessing a failing event or command.

## Workflow

1. Start with `list --view ops --active-within 24h` when the user wants a live operational view.
2. Add `--query` or `--regex` for title/id lookups, and `--cwd` / `--cwd-regex` / `--repo` for workdir-aware filtering when the list is noisy.
3. Add `--fulltext` or `--fulltext-regex` when you need to search session content, not just title/id metadata.
4. Use `transcript <session-id> --format compact` to review the user's requests and the final replies recorded for them. Use `fetch <session-id>` to inspect raw events and tool results when the user asks what actions the session attempted or performed.
5. Use `overview <session-id>` for the initial request/task, completed final answer, and descendant subagent statuses in one report.
6. Use `diagnose <session-id>` for hook failures; capture a tmux pane only with an explicit pane id.
7. For a status question, summarize relevant recent events. When the user asks to review requests and replies, return the compact transcript with its complete extracted text; do not shorten or truncate it to save space. A recorded final reply alone does not prove that the request was fulfilled or an action executed.

## Notes

- The public CLI uses dash-case command names and explicit subcommands.
- The default `ops` view shows `Agent` / `agent_type` (`user` or a subagent role such as `architect` / `code-reviewer`) when session metadata provides it.
- The tool reads renamed thread names from `session_index.jsonl` when available.
- `path` remains the session log file path; `cwd` and `repo` are first-class metadata surfaces when they exist in session logs.
- The default data sources resolve from `CODEX_HOME` or `~/.codex`; app logs use `logs_2.sqlite` under the same root.

## Inspect user requests and recorded final replies

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout transcript SESSION_ID
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout transcript SESSION_ID --message MESSAGE_ID --format json
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout transcript SESSION_ID --format compact
```

Use `overview` when the user wants the first/final pair for a main session and
its direct or nested subagents in one result:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout overview SESSION_ID
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout overview SESSION_ID --format json
```

Use `conversation` when the user wants the recorded, attributed exchange across
the main session and its discoverable subagent tree:

```bash
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout conversation SESSION_ID
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout conversation SESSION_ID --source live --max-chars 500
uv run ~/.agents/skills/codex-session-scout/scripts/codex-session-scout conversation SESSION_ID --format json
```

Compact output defaults to 1200 Unicode code points per message. `--max-chars
N` sets a different limit; `0` means unlimited. Truncation is an exact prefix
with original length and source reference. JSON always preserves full extracted
text and rejects an explicit `--max-chars`. This is deterministic extraction,
not an LLM summary. The view selects explicitly authored USER messages,
user-visible root-agent commentary/finals, addressed agent messages when at
least one participant matches the discovered tree, and child final results
only when ownership and completion are evidenced. An unmapped peer is retained
with unknown attribution; messages with neither participant matched are
omitted with a warning. It keeps speaker, recording session, event type,
ownership, completion, delivery, and ordering separate. For V1 sessions, a
`child_assignment` is included only when the parent's `spawn_agent` record has
an exact `receiver_thread_ids` link to that child. It is a persisted assignment
preview, not a user task or proof of peer delivery (`delivery=unknown`). V1
child-local readable `UserMessage`, `AgentMessage`, and assistant commentary
are available without V2 participant paths/ordinals. A V1 child result comes
from its own `task_complete`; absent final text stays explicitly unavailable.
Tool traces pair `function_call`, `function_call_output`, and
`CommandExecution` by stable call ID only; absent evidence stays unpaired, and
same text never establishes identity. Assistant reasoning is excluded.

V1 child messages and tool traces are extracted when `conversation` runs on the
main/root session whose tree contains the parent's `receiver_thread_ids`
assignment. Running `conversation` with a child ID does not include its parent
or siblings; use the main/root ID for the V1 subtree.

Selected stored text, including tool arguments/results and credential-like
values, is returned as-is: there is no implicit redaction or runtime warning.
Treat output as sensitive. Scout does not upload logs or decrypt encrypted
payloads. Use `fetch` as the raw-log escape hatch when the projection lacks
needed details. Encrypted and non-text content is marked unavailable. Local
logs can be incomplete; read coverage warnings and do not present the output as
an exhaustive server transcript.

For V2 child sessions, a verified `child_result` requires a valid paginated
child `session_meta` boundary: matching child/parent IDs,
`history_mode=paginated`, and a
non-negative integer `subagent_history_start_ordinal`. Child-local events
must have valid, strictly increasing file-global ordinals at or after the
boundary; earlier inherited
history is not evidence. Without this session-bound marker, partial logs cannot
prove which session owns a copied assignment, so Scout omits the result and
warns rather than relying on a dual-log text match. Some real child finals may
therefore be absent from verified results even when related addressed messages
are shown. Recorded child `final_answer` events remain distinct message
observations; a verified result is supported only by its own `task_complete`
event, never by text-only linkage to a final.

For the main session, `overview` selects the first explicitly user-authored
request. For a subagent, it selects the first recorded `NEW_TASK` assignment,
not an inherited parent request. If the child log has no readable assignment,
it matches the child thread id to the parent's completed
`CollabAgentToolCall.prompt` record. This is a persisted input preview, exact
for text-only tasks; non-text input may appear as markers. JSON output marks
this source as `parent_collab_agent_tool_call` and the kind as
`spawn_prompt_preview`. Subagent membership is reconstructed from local
`thread_spawn.parent_thread_id` metadata and includes discoverable descendants.

It shows a final answer only when the session has a recorded terminal
`task_complete`; otherwise it reports derived status without treating an
earlier or intermediate assistant message as the final.

Native Codex `EncryptedContent` blocks are opaque encrypted payloads, not
assumed-to-be-plain-Base64 text. If no linked parent spawn preview exists,
preserve any readable message header and show an unavailable marker for the
payload; do not attempt to decrypt or print the ciphertext. The status labels
are inferred from local log time and terminal events, not a direct
process-liveness check.

The first command lists chronological user-authored messages without tool output;
select one or more exact IDs (repeat `--message`) to include available final
answer text. IDs are session-scoped; `line:N` falls back to an append-only file line.
`ambiguous_shared_turn` marks finals shared by multiple user messages (or
multiple finals), not a proven one-to-one response. `interrupted`, `no_final`,
and `unknown_turn` mean completion or linkage is unproven. A recorded final is
evidence that text was logged, not that the request was fulfilled or an action
ran. Use `fetch` to inspect event and tool-result evidence when execution matters;
that evidence may still need interpretation. Missing text may represent an
attachment, which the transcript reader does not extract. Malformed event counts
go to stderr.

Use `--format compact` when reviewing requests and replies across a session. It
prints `---USER` / `---AGENT` blocks, skips tool output, and labels ambiguous,
interrupted, missing, or unlinked answers instead of asserting a false match.
It preserves all extracted text for each surfaced user message and available
final reply as stored, without display truncation; images and other non-text
content are not extracted. Existing JSON and JSONL output is unchanged.
