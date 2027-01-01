# Codex Session Scout

Codex Session Scout is a compact inspection tool for local Codex session logs.

It is built for the moments when the normal picker is too slow or too visual: finding the sessions that are active right now, sorting by fresh live activity, locating a thread by partial title or session id, and tailing the raw event stream when you need to understand what a session is actually doing.

## What It Does

- Shows compact operational views with `live age`, `age`, derived `status`, `agent_type`, and session `cwd` / repo context
- Filters by substring or grep-style regex against thread name, preview, or session id, with dedicated cwd/repo filters for workdir-aware lookup
- Supports full-text and regex search inside the full JSONL session stream
- Fetches the full JSONL or JSON payload for any session id
- Correlates hook failures with optional read-only tmux capture, OMX native-hook logs, Codex app-server warnings/errors, and stranded OMX plugin-cache live-pin locks
- Recovers degraded sessions from `session_index.jsonl` when the backing `.jsonl` is zero-byte or metadata-empty
- Lists local Codex sessions from `~/.codex/sessions`
- Optionally includes archived sessions from `~/.codex/archived_sessions`
- Reads renamed thread names from `session_index.jsonl`
- Sorts active sessions to the top using recent file activity

## CLI Design

The command-line interface was redesigned as an explicit subcommand CLI.

- No implicit default command
- No positional grep shortcuts
- No alias flags for the same concept
- One filtering model for text, regex, status, and live-activity windows
- One output model based on `--view` presets or explicit `--columns`

The public executable uses `dash-case`: `codex-session-scout`.

That choice is deliberate. This project exposes a shell command, not a Python import API, and dash-case is easier to scan in shell history, docs, and pasted commands. Underscores remain fine for internal Python modules, but not as the primary CLI surface.

## Quick Start

```bash
uv run ./codex-session-scout list --view ops
```

`list` defaults to sessions with activity in the last 24 hours. Use
`--active-within DURATION` to choose another window, or `--all-history` to
disable the age filter for the selected source. Use `--source all` separately
when archived sessions should be included.

Example output:

```text
Live  Age  Status     Agent          Session                               CWD                              Title
  0s  12m  running    user           019d1234-aaaa-bbbb-cccc-1234567890ab  /home/tools/app                  Release lane follow-up
  3m  28m  completed  code-reviewer  019d1234-aaaa-bbbb-cccc-1234567890ac  /home/tools/app                  Docs polish
 14m   2h  stale      architect      019d1234-aaaa-bbbb-cccc-1234567890ad  /home/tools/app.omx-worktrees/a  Regression sweep
```

## Useful Commands

Show the operational view for sessions active in the default 24-hour window:

```bash
uv run ./codex-session-scout list --view ops
```

Choose a shorter window or explicitly inspect all ages from the selected source:

```bash
uv run ./codex-session-scout list --view ops --active-within 24h
uv run ./codex-session-scout list --view ops --all-history
```

Filter by partial thread name or id:

```bash
uv run ./codex-session-scout list --query worker --view ops
uv run ./codex-session-scout list --query 019d1234 --columns id,title
```

Filter by workdir/repo context:

```bash
uv run ./codex-session-scout list --view paths --cwd /home/strato-space/copilot
uv run ./codex-session-scout list --columns live,age,status,agent_type,id,cwd,repo,title --repo strato-space/copilot
```

Use regex matching like `grep`:

```bash
uv run ./codex-session-scout list --regex 'review|postreview' --view ops
```

Inspect the raw event stream for one session:

```bash
uv run ./codex-session-scout fetch 019d1234-aaaa-bbbb-cccc-1234567890ab
```

Fetch as pretty JSON:

```bash
uv run ./codex-session-scout fetch --format json 019d1234-aaaa-bbbb-cccc-1234567890ab
```

Inspect structured failure evidence for an exact local session:

```bash
uv run ./codex-session-scout recovery-evidence FULL_SESSION_ID --format json
```

This read-only projection reports the exact session/path, local scan coverage,
newest recognized turn and terminal, final structured failure events, prior
terminal history, raw events, source lines, timestamps, and unknown causes.
`complete` means only that the readable local file was scanned; it does not
prove process liveness, task fulfillment, or absence of events outside that
file. If quota/403/failure detail is missing or coverage is partial/unavailable,
inspect `fetch FULL_SESSION_ID --format json` before using tmux as a fallback.
The command does not infer a provider error schema or retry policy.
The public `recovery-evidence` CLI reports local evidence only: it does not run
the action gate or retry-history check, and no public action-gate command is
provided. Operators manually apply the recovery policy to explicitly
enumerated, demonstrably readable and searched histories. Any no-match claim
only concerns those histories: “no matching receipt found in searched
histories” is not proof the allowance is globally unused. This advisory does
not provide host, exactly-once, or concurrent-operator enforcement.

Build a custom table shape:

```bash
uv run ./codex-session-scout list --columns live,age,status,agent_type,id,title --format table
```

Emit structured JSON for automation:

```bash
uv run ./codex-session-scout list --source all --status running --format json
```

Full-text search inside session content:

```bash
uv run ./codex-session-scout list --source all --active-within 24h --cwd /path/to/project --fulltext 'codex-plugin-session-repair-2026-03-21.md' --columns live,age,status,agent_type,id,title
```

`--fulltext` is a case-insensitive literal substring search; `--fulltext-regex`
accepts grep-style regular expressions. `--source live` searches current
sessions and `--source all` also searches archived sessions. Text, status, cwd,
repo, and other supplied filters intersect; repeatable regex/status values keep
their documented OR behavior. Ordinary `list` defaults to sessions active
within 7 days, while full-text list searches are unbounded unless
`--active-within` is explicitly supplied. Full-text search is local and
cacheless: when `rg` is usable, literal queries narrow candidate files;
regex-only searches use Python's exact regex semantics over session paths. If
`rg` is missing or fails,
Scout scans literal queries with its Python matcher, which also handles zstd
files. No persistent search index/cache is maintained, so each invocation sees
added, changed, and deleted files. Historical synthetic benchmark runs against
the pinned prior implementation measured 9.48×–13.52× and 3.96×–5.23×. The latest
stable-metadata rerun measured 2.50×–2.87× per-query repeated-median speedups
(2.641× overall median) with exact stable result/metadata equality, including
`agent_nickname`; only time-derived `age` and `live_age` are excluded.
Fresh-process timings do not claim cold physical-storage reads. See
[`benchmarks/scout-9-benchmark-2026-11-30.md`](benchmarks/scout-9-benchmark-2026-11-30.md)
for corpus, repetitions, dispersion, and limitations.

### Optional local indexed search

The explicit index commands build an optional private SQLite FTS5 index. Existing
`list --fulltext` and `--fulltext-regex` remain index-free and see current source
files on every run. Only `index update` / `index rebuild` write the index; `search`
is read-only and never creates it. Code indexing is limited to tracked files in
repositories explicitly supplied with `--repo`. Session files and repository
files are read-only; no transcript data is uploaded. The database is stored under
`CODEX_HOME/scout-search.sqlite3` (override with `--index-file`), with restrictive
directory/file permissions, and `index clear` removes it and SQLite sidecars.

```bash
codex-session-scout index update --source all --sessions all --repo ~/src/project
codex-session-scout search 'connection refused' --mode keywords --source all --repo project
codex-session-scout index rebuild --profile work --source sessions --sessions live
codex-session-scout index clear
```

Use `--profile NAME` on update/rebuild/search to isolate indexes. Search results
include source path and line plus session ID/repository root when available.
Indexed queries are limited to 2,000 characters; longer queries return a clear
error rather than silently missing matches across chunk boundaries.
Updates hash selected files to detect same-size/same-mtime edits and prune missing
or no-longer-tracked files in the selected scope. If SQLite lacks FTS5, indexed
commands fail clearly and scan-based search remains available. See
[`benchmarks/scout-22-index-2026-12-09.md`](benchmarks/scout-22-index-2026-12-09.md)
for the sanitized benchmark and limitations.

For `--source all`, full-text candidates are checked newest-first by session
file modification time, with ascending path as a deterministic tie-breaker;
matches are emitted as they are found. Full-text results are unbounded by
default; specify `--active-within DURATION` to limit them by effective activity
time. Source selection is independent: `--source all` includes archived
sessions. These searches time out after 180 seconds by default; use
`--fulltext-timeout SECONDS` to override. If a broad search times out, narrow it
with `--cwd`, `--active-within`, `--source live`, or a more distinctive phrase.
Use JSON format when consuming a partial result stream.
Before the first match, Scout enumerates candidate paths and modification times
to establish this order; that deadline-bounded setup phase counts against the
timeout, after which matching and output proceed sequentially.

Regex search inside session content:

```bash
uv run ./codex-session-scout list --source all --active-within 24h --cwd /path/to/project --fulltext-regex 'Add File: .*codex-plugin-session-repair' --columns id,title
```

Investigate a generic Codex hook failure for a known session. The pane capture is
opt-in and read-only; no keys are sent to tmux:

```bash
uv run ./codex-session-scout diagnose SESSION_ID --tmux-pane '%0' --since 30m
uv run ./codex-session-scout diagnose SESSION_ID --since 30m --format json
```

`diagnose` reads the session metadata, the project's `.omx/logs/native-hook-*.jsonl`,
`CODEX_HOME/logs_2.sqlite`, and OMX plugin-cache live-pin lock metadata in
read-only mode. It flags a stale lock whose expected stage link is missing but a
same-inode `.reclaim` link remains—a state that can prevent required pin
registration and make a hook exit before native-hook error logging. The command
never removes locks or pin files. A generic TUI message still does not identify
the failing event by itself; the output distinguishes direct evidence from a
likely pin-registration cause. It also reports recorded rollout tool inputs/results
alongside hook advisories: only a unique explicit shared tool-call id is a direct
link. Same-turn, preceding-time matches are shown separately as unverified
candidates with an evidence gap; proximity is not proof of causation. This
correlation reads local records only and does not execute recorded commands.

## Agent Type

The default table is pinned to the operational shape `Live, Age, Status, Agent, Session, CWD, Title`. `Session` is always the full session UUID so it can be copied directly into `codex resume <session-id>`; only `Title` is affected by `--max-title`. `Agent` is backed by `agent_type`, so user-driven sessions can be separated from Codex subagents at a glance. User threads render as `user`; subagent threads render their `agent_role` when available, for example `architect`, `code-reviewer`, or `scholastic`. Structured JSON output also includes `agent_type` and `agent_nickname`.

Full-text searches also default to 24 hours. Use a cwd or repo filter with
`--all-history` to search older content. Start with the relevant cwd or session
ID and widen only when no relevant results are found. Keep a time or directory
bound on every full-file search.

## Status Model

- `running`: for a session-file record, effective activity time is within the running window and the last nonempty line does not parse as a `task_complete` event
- `completed`: for a session-file record, the last nonempty line parses as a `task_complete` event
- `stale`: a session-file record has no recent activity and no latest `task_complete` event; every record emitted by the index fallback is also marked `stale`

Use `--running-window 5m` to control when a session is considered live. The
`list` command defaults to a 24-hour activity window. Specify
`--active-within DURATION` to override that window, or `--all-history` to disable
the activity-age filter for the selected source. These options filter age, not
status.

The effective activity time is the file's modification time, except that a zero-byte session file uses `session_index.jsonl`'s `updated_at` when available. These are operational labels inferred from local records, not a direct check of whether a Codex process or thread is alive. A recent zero-byte or unreadable session file can be labeled `running` because no `task_complete` event can be read. `stale` does not prove that a thread was stopped, cancelled, or abandoned.

Known filter limitation: filtering happens before session IDs are marked as seen. If a file-backed record is filtered out, the index fallback can emit the same ID as `stale` even though its session file exists. As a result, `--status stale` may show sessions whose file record was `running` or `completed`; `--status running` may omit those records. Activity-age and running-window filters use effective activity time after session metadata lookup; for a zero-byte session, this uses `session_index.jsonl`'s `updated_at` when available. Index-fallback records remain labeled `stale`, so an entry can still appear as stale when status filtering excludes its file-backed record. For a status check, start with an unfiltered list and inspect the session with `fetch` if the result matters.

## User-message transcript

Use `transcript` to inspect user-authored messages and separately recorded local
Git / hosted repository activity:

```bash
./codex-session-scout transcript SESSION_ID
./codex-session-scout transcript SESSION_ID --message MESSAGE_ID --message OTHER_ID --format json
./codex-session-scout transcript SESSION_ID --format compact
./codex-session-scout transcript SESSION_ID --git-commands all --repository-activity none
./codex-session-scout transcript SESSION_ID --beads-commands all
./codex-session-scout transcript SESSION_ID --session-header none
./codex-session-scout transcript SESSION_ID --comment-text full
./codex-session-scout transcript SESSION_ID OTHER_SESSION_ID
```

The command reconstructs user messages from the local session log and associates
available final-answer text with them using recorded turn information. The
association describes the log structure; it does not establish that the answer
fulfilled the request or that a reported action ran. Use `fetch` to inspect
recorded events and tool results when execution matters, and interpret that
evidence separately.

Compact is the default output for one or more session IDs; `--compact` is an
equivalent shortcut. Explicit `--format json` and `--format jsonl` preserve the
existing dialogue-record objects and outer list/line-stream forms, then append
typed `record_kind=activity_event` rows for recorded Git, hosted repository, and
Beads activity, plus `record_kind=coverage_warning` rows when event coverage is
incomplete or opaque. Each warning identifies an activity family when known.
Activity rows retain full structured session/invocation/effective
cwd, target identity, source references, actor, and result fields even when
compact cwd suppression or `--session-header none` is active. When there are no
dialogue records, a `record_kind=session_context` row preserves session cwd and
source provenance. The formats include the message ID, source line, timestamp,
turn ID, text, and association status; `--message`
selects exact IDs and includes the available final answer text. IDs use the
original user item ID when available; `line:N` is a stable append-only fallback.
IDs are scoped to the session. A message with attachments may have empty text:
images and other non-text content are not extracted.

`matched` means exactly one user message and one final in a recorded turn, not
proof that the answer fulfilled the request. `ambiguous_shared_turn` means
multiple user messages or finals share a turn; the shared finals are shown as
candidates without claiming which message they answer. `interrupted`, `no_final`,
and `unknown_turn` preserve uncertainty. When explicit final events are absent,
a completed turn's `last_agent_message` is used if present. System and ambient
user-role messages are excluded when they lack user provenance. Malformed lines
are counted on stderr. No data is sent over the network. The reader supports
JSONL, gzip, and zstd using the same local sources as `fetch`.

Compact renders chronological `---USER` / `---AGENT` blocks, then optional
`---GIT-COMMANDS` and `---REPOSITORY-ACTIVITY` blocks. The event families stay
separate from dialogue and from each other; read-only Scout does not mutate a
repository or send data over the network. GitHub activity comes only from
recorded GitHub connector calls or explicit supported `gh issue` / `gh pr` /
`gh api` commands in the selected session. Tool-call text alone is an attempt,
not confirmation that a remote object changed. Actor fields distinguish the
explicitly recorded requesting speaker, executing tool, and recorded Git/commit
author; each remains unknown unless the log supplies it. Reused call IDs spanning
turns are not paired and produce unknown/conflict result evidence with a warning.

`--git-commands {none,summary,all}` defaults to `summary`, which shows known
state-changing Git verbs; `all` also shows recognized read-only Git commands.
Each event retains the session cwd, exact invocation cwd, command-level cwd when
unambiguously evidenced, Git `-C` / `--git-dir` / `--work-tree` overrides, and a
locally resolved repository root when available. Invocation cwd is never filled
from session cwd. A simple leading `cd DIR && git ...` or `pushd DIR && git ...`
is shown as command cwd; complex shell expressions remain unparsed. Unresolvable
paths remain `unknown` with a coverage warning.

`--repository-activity {none,summary,all}` also defaults to `summary` and shows
recorded state-changing issue / pull-request lifecycle and comment calls. `all`
adds recognized reads. Each record keeps its source line/event/call/turn, remote
owner/repository/object identity, operation, URL, recorded author when available,
attempt, and result/confirmation evidence. Commit metadata is not rendered as a
hosted comment. Partial or absent evidence remains unknown; identity is never
filled from prose, time proximity, the current repository, or an unverified
command. Unsupported shell syntax and GitHub API calls are left unclassified.

`--beads-commands {none,summary,all}` defaults to `summary` and emits a separate
`---BEADS-COMMANDS` block for recognized recorded `bd` state-changing commands;
`all` also includes recognized reads. Store identity uses recorded `bd --db` or
an invocation/command cwd under a `.beads` directory, never the session cwd by
itself. Events preserve requester, executing tool, and recorded Beads actor as
separate fields and do not claim a mutation succeeded from command text alone.
If no commands are observed, output says “none observed” rather than “not used”;
malformed or unreadable evidence marks usage unknown. Beads comment text shares
the hosted `--comment-text` redaction and preview controls.

Compact transcripts start with `---SESSION`, showing explicit `session-id`,
`transcript-path`, `session-cwd`, timezone-qualified `session-started-at`, and
recorded title/repository/agent/source-origin metadata.
`--session-header {none,summary}` defaults to `summary` and affects compact output only. Start
times come from `session_meta` when recorded; otherwise the header labels a
file-mtime fallback (or `unknown`). A file mtime is not presented as the true
session start, and the process cwd is never used to fill missing session cwd.
Recorded `file://` cwd values are normalized to local paths.

For Git and Beads event rows, `invocation-cwd` is omitted when its normalized
absolute path equals the header's `session-cwd`; it is printed when different,
unknown, or when `--session-header none` is selected. Missing invocation cwd is
shown as `unknown` with a coverage warning, never copied from session cwd.
Unambiguous shell `cd`/`pushd` changes are separate `effective-cwd` values;
Git target overrides and resolved repo/store identity remain independently
visible even when invocation cwd is omitted. Complex shell expressions are not
used to infer a cwd.

`--comment-text {none,summary,full}` defaults to `summary`: comment bodies are
shown as bounded previews, hidden, or shown in full only when requested. All
modes redact credential-like values, including explicit `full`. Issue/PR title
and body fields are shown only when present in recorded call arguments/results;
bodies are bounded and redacted. In compact output, successful `exit_code=0`
and `Success` / `completed` statuses are omitted. Nonzero codes and recorded
non-success statuses are preserved separately. If a recorded status conflicts
with an exit code, both values (including a conflicting zero code) are retained
with `result_conflict=true`; evidence is never normalized.

Compact dialogue retains complete extracted text without display truncation and
labels ambiguous answers as candidates; missing/interrupted status stays in the
agent marker. JSON and JSONL use typed activity rows rather than compact activity
blocks; family `none` options suppress their structured rows too.

## Link sessions to local commits

Use `changes` to inspect only explicitly selected session IDs and their exact
local commit evidence:

```bash
./codex-session-scout changes SESSION_ID
./codex-session-scout changes SESSION_ID OTHER_SESSION_ID --format json
./codex-session-scout changes SESSION_ID --commit FULL_OR_ABBREVIATED_SHA --repo /path/to/repo
./codex-session-scout changes SESSION_ID --repo /path/to/repo --entire
```

Each linked commit reports its resolved repository root, exact SHA, subject,
local branch/ref decorations when available, changed files, diff-stat, and the
session event/trailer evidence. `direct` means an exact recognized session
trailer or a verified exact commit ID in a successful recorded Git operation;
it records a reference, not authorship or causation. `candidate` is an exact ID
observed in an attempted operation whose outcome failed, conflicted, is unknown,
or whose repository/local history is incomplete. Candidates are not confirmed
links. `--commit` explicitly selects a user association and is labeled
`user-selected`; if more than one recorded repository could contain it, pass
`--repo` to disambiguate. No candidate is generated from time, subject, prose,
or the current repository.

Repository resolution uses each Git command's invocation cwd and recorded
`-C`, `--git-dir`, and `--work-tree` overrides. Session cwd is shown only as
context and never used as a repository fallback. Trailer scans run only in
repositories identified by recorded Git invocations or explicitly selected
with `--repo`; they inspect at most the newest 5,000 local commits. Missing
cwd/repository/history/linkage remains unknown with a coverage gap. This command
reads only local session files and Git history, does not execute logged commands,
mutate repositories, or upload data. It reports diff-stat, not a full patch.
Git inspection subprocesses disable optional locks and lazy promisor fetches,
and disallow all transports; missing promisor objects therefore remain unknown
with an incomplete-coverage warning instead of causing a remote fetch.

Optional `--entire` requires an explicit `--repo`. It reads only the selected
repository's filtered Entire checkpoint inventory and invokes
`entire import codex --dry-run --session ID` only after installed CLI help
confirms that dry-run reports without writing. Entire's Codex import is
experimental and may change; unsupported/missing CLI, inventory errors, and
no-match results are reported as unknown rather than exhaustive missing or
unlinked claims. The dry-run currently has a limited session age window. Scout
never runs the actual import, attach, resume, push, checkout, or switch commands.

With multiple explicitly supplied session IDs, the default is compact titled
sections in argument order; duplicate IDs are retained. Each section includes
the full copyable session ID, a `codex://threads/<session-id>` Desktop link, and
`Result: ok`, `missing`, `unreadable`, or `message-not-found`. Failed sections
do not hide later results, but any failure makes the command exit nonzero.
Repeated `--message` selections are checked independently in each session; a
session missing any requested message has no partial body. Multiple IDs require
compact output, so explicit `--format json` and `--format jsonl` are rejected.
Only supplied IDs are processed; local paths may be scanned to resolve them.
Rootness and independence are caller preconditions. Scout does not automatically
enumerate IDs or traverse/merge a session tree.
Batch IDs containing non-printable characters are rejected with a usage error
(exit status 2) before any batch sections are printed; single-ID behavior is
unchanged.

## Conversation across a session tree

Use `conversation` for a compact, provenance-labeled view of recorded user,
main-agent, and subagent messages across the discoverable session tree:

```bash
./codex-session-scout conversation SESSION_ID
./codex-session-scout conversation SESSION_ID --source live --max-chars 500
./codex-session-scout conversation SESSION_ID --max-chars 0
./codex-session-scout conversation SESSION_ID --format json
```

Compact output limits each message to 1200 Unicode code points by default;
`--max-chars N` changes that limit and `0` disables truncation. Truncated text
is an exact prefix with its original length and source reference. JSON always
returns the full extracted text; `--max-chars` is only valid with compact
format. This is deterministic extraction, not an LLM-generated summary.

The view includes explicitly authored USER messages, user-visible root
MAIN-AGENT `commentary` and `final_answer`, explicitly addressed agent messages
whose participants match the discovered tree, and separately typed child final
results only when ownership and completion are supported by the logs. For an
addressed agent message, one participant matched to the discovered tree is
enough to retain it; an unmapped peer remains visible with unknown attribution.
Messages with neither participant matched are omitted with a warning. A
recording session is not automatically the author; completion does not prove a
result was delivered to its parent. JSON keeps `record_kind`, `speaker_kind`,
event `source_kind`, recording-session provenance, ownership, completion,
delivery, timestamps, and ordering basis separate.

For V2 child sessions, a `child_result` is stricter than an addressed message.
Verified V2 child results require a valid paginated child `session_meta`
boundary: matching child/parent IDs, `history_mode=paginated`, and a non-negative integer
`subagent_history_start_ordinal`. Child-local events must have valid,
strictly increasing file-global ordinals at or after that boundary; earlier
inherited history is not evidence. Recorded child `final_answer` events remain
distinct message observations; a verified result is supported only by its own
`task_complete` event, never by text-only linkage to a final.
Without this session-bound marker, partial parent/child logs cannot prove which
session owns a copied assignment, so Scout omits the child result and warns
instead of relying on a dual-log text match. Some real child finals may
therefore be absent from verified results even when their addressed messages
are visible.

For V1 child sessions, Scout uses only exact `receiver_thread_ids` links from
the parent's `spawn_agent` record to select assignment previews. The preview is
reported separately as `child_assignment`, not as a user task or delivered
peer message (`delivery=unknown`). Child-local readable `UserMessage`,
`AgentMessage`, and assistant commentary records can be shown without V2
participant paths or ordinals. V1 child results come only from that child's
`task_complete`; a missing final is explicitly marked unavailable. Tool traces
pair the recorded `function_call` input and `function_call_output` by stable
`call_id`, then associate a `CommandExecution` only when its stable call ID
matches. The trace preserves the recorded tool name/arguments and, when
present, execution status, exit code, duration, and output; missing execution
evidence remains unpaired. No text-only pairing/deduplication is used.
Assistant reasoning is excluded.

MultiAgentV2 session discovery identifies locally recorded child membership,
not delivery or recoverability of every message. Scout may expose ordinary
locally readable `AgentMessage` text; it attributes participants only where
explicit recorded paths support the mapping, while missing or conflicting
participants remain unknown. A recognized V2
collaboration call may include an optional readable `task_message` audit copy;
Scout returns only that explicitly stored copy with its source reference. It is
not decryption, proof that the encrypted/delivered payload was identical, or
proof of peer receipt. The ordinary `message` payload may remain opaque;
conversation and overview projections do not decrypt, infer, or render
ciphertext as plaintext. Lifecycle events are not conversation text or child
results, and local logs may be incomplete. `fetch` prints raw logged records,
which may include ciphertext or opaque values as-is; inspecting them does not
recover plaintext.

To search exact child assignments and recorded results within a session tree:

```bash
./codex-session-scout conversation ROOT_SESSION_ID \
  --keyword 'auth timeout' --keyword 'retry' \
  --role executor --status completed --format json
```

`--keyword` is a case-insensitive literal substring over recorded
`child_assignment` and `child_result` text (not regex or semantic search).
`--role` is a case-insensitive exact recorded role; `--session-id` is an exact
child session ID; `--status` is locally derived (`completed`, `running`,
`stale`, or `unknown` when status evidence is unavailable). Repeated values in
one dimension are ORed; different dimensions are ANDed. With filters, compact
output contains only matching children/records and explicitly says when there
are no matches; its coverage footer reports discovered-tree missing-final,
child and parent/root partial-log, attribution-gap-warning-entry, and
excluded-child counts. The denominator is the metadata-discovered session
tree, not exhaustive server-side history. JSON keeps the full
matching text, child status, filter values, and provenance/source references.
Without these options, the existing conversation output is unchanged. Status
is not inferred from whether a readable final exists.

V1 child messages and tool traces are extracted when `conversation` is invoked
on the main/root session whose tree contains the parent's
`receiver_thread_ids` assignment. Invoking `conversation` with a child ID does
not include its parent or siblings; use the main/root ID for the V1 subtree.

V2 child tool traces are emitted only for events in a validated paginated
child-local history segment and a proven owned turn. Earlier inherited history
is not treated as child work; an exact unique `call_id` may connect one
pre-boundary parent call to its matching child output, and that source is
explicitly labeled `parent/pre-boundary` in provenance and text output.
Unmatched inherited calls are omitted. Missing/invalid boundaries suppress
tool-event payloads; missing, whitespace-padded, or duplicate IDs remain unpaired, and malformed
or partial logs are reported as coverage gaps. These observations describe
locally persisted events only; Scout does not decrypt, infer missing events, or
claim complete tool history.

Conversation/overview projection text and tool arguments/results are returned
exactly as logged, including credential-like values; there is no implicit
redaction or runtime warning. Treat output as sensitive. The projections do
not upload logs or decrypt encrypted payloads; opaque encrypted payloads and
non-text blocks are marked unavailable/omitted. Use `fetch` as the raw-log
escape hatch when a projection does not expose needed event details: raw
records may contain ciphertext or opaque values and are printed as logged,
without decryption or plaintext recovery.
Timestamps are ordering hints: the deterministic merge preserves source-line
order within each file and reports missing/regressing timestamps. Local logs
may be incomplete; coverage warnings are part of the result, which is not
claimed to be a complete server-side transcript.

## Session and subagent overview

## Search recorded commands

`commands` searches exact recorded tool-command events, not arbitrary transcript
text. It defaults to the last 21 days in the current `CODEX_HOME` (or
`~/.codex`); select additional profiles explicitly with repeatable
`--codex-home`. Use `--lookback 60d` to widen the range or `--all-history` for
an intentional broad scan:

```bash
codex-session-scout commands --format json
codex-session-scout commands --contains 'nvm install 24.22.1' --format json
codex-session-scout commands --install-only --limit 1
codex-session-scout commands --lookback 60d --codex-home ~/.codex --codex-home ~/.codex2
codex-session-scout commands --all-history --limit 50 --format json
```

Results preserve session/profile, timestamp, cwd, tool, command, status/result,
and source file/line/call ID. Package-install classification is heuristic only;
a command attempt is not evidence that installation succeeded. Missing or
ambiguous results are `unknown`. Credential-like values are redacted. This is
local/read-only and never executes recorded commands. Child/subagent sessions
are conservatively omitted unless validated ownership projection is
available; partial/unreadable logs produce explicit warnings and a partial
exit signal instead of looking like zero matches. Profile indexes are isolated
by selected CODEX_HOME. Recent candidates are filtered using file activity and
profile-local zero-byte session index timestamps before event scanning.
Use `--contains TEXT` for a literal command filter, or `--install-only` to
limit output to heuristic install candidates; `--limit 1` stops after the first
newest-first match. Literal prefiltering is applied to bounded newest-first
batches only after the recent-activity cutoff; later batches are not read after
the event limit is reached.

Use `overview` to show the initial request/task, the final answer when the
session is recorded as completed, and the derived status for a session plus all
discoverable direct and nested subagents:

```bash
./codex-session-scout overview SESSION_ID
./codex-session-scout overview SESSION_ID --format json
```

For a main session, the first message is the first explicitly user-authored
request. For a subagent, it is the first recorded `NEW_TASK` assignment, not an
inherited request from the parent transcript. If the child log has no readable
assignment (as with V1 `spawn_agent`), Scout matches the child's id to the
parent's completed `CollabAgentToolCall.prompt` record. That field is a persisted
input preview: for text-only tasks it contains the readable task text; images,
audio, and other non-text input may be represented by markers. JSON output
identifies this fallback as `spawn_prompt_preview` from
`parent_collab_agent_tool_call`.

A completed session shows its recorded terminal answer. An incomplete (`running`
or `stale`) session shows its status but no final answer; the command does not
substitute an earlier answer or an intermediate assistant message.

Codex inter-agent logs can store the assignment as an `EncryptedContent` block.
If no linked parent spawn preview is available, the overview preserves the
readable header (such as message type and task path) and displays an explicit
encrypted-payload-unavailable marker instead of printing ciphertext. This is
not assumed to be plain Base64, and the command does not attempt decryption.
The local Codex protocol treats this as a distinct encrypted-content variant;
a decryption key/API is not available to Session Scout.

`running`, `completed`, and `stale` are derived from local log activity and a
terminal `task_complete` event. They are not a direct check of process liveness.
JSON output includes `status_basis` for every session to retain that distinction.

## Skills

This repository includes six installable Codex skills:

- `skills/codex-session-scout` — inspect local Codex sessions and transcripts.
- `skills/close-session` — produce a durable session handoff and close-out.
- `skills/resume-stalled-sessions` — inspect evidence and safely recover a stalled turn.
- `skills/recover-sessions-after-restart` — find and safely relaunch eligible sessions after restart.
- `skills/new-omx-lane` — start an interactive OMX task in a dedicated tmux window.
- `skills/codex-omx-update` — update the Codex OMX plugin through the supported host workflow.

The `new-omx-lane` skill is TUI-first and supports explicit `--exec` for a non-interactive batch run.

For the structured one-call interface, pass a UTF-8 JSON file (or `-` to read
stdin) and require JSON output:

```sh
codex-session-scout launch-lane --input-json lane.json --json
```

The input selects exactly one of `repository` or `directory`, and includes a
nonempty `task`, exact 8–18 character lowercase kebab-case `slug`, and explicit
`mode` (`tui` or `exec`). The caller's slug is never changed automatically.

Codex and dcodex both include `~/.agents/skills` as a shared skill root. Link the skills there once; per-`CODEX_HOME` copies are unnecessary.

```sh
skills_dir="$HOME/.agents/skills"
mkdir -p "$skills_dir"
ln -sfn "$PWD/skills/codex-session-scout" "$skills_dir/codex-session-scout"
ln -sfn "$PWD/skills/close-session" "$skills_dir/close-session"
ln -sfn "$PWD/skills/resume-stalled-sessions" "$skills_dir/resume-stalled-sessions"
ln -sfn "$PWD/skills/recover-sessions-after-restart" "$skills_dir/recover-sessions-after-restart"
ln -sfn "$PWD/skills/new-omx-lane" "$skills_dir/new-omx-lane"
```

Hermes does not read `~/.agents/skills`, so link the skills into its own tree when using them there:

```sh
hermes_dir="$HOME/.hermes/skills/codex-imports"
mkdir -p "$hermes_dir"
ln -sfn "$PWD/skills/codex-session-scout" "$hermes_dir/codex-session-scout"
ln -sfn "$PWD/skills/close-session" "$hermes_dir/close-session"
ln -sfn "$PWD/skills/resume-stalled-sessions" "$hermes_dir/resume-stalled-sessions"
ln -sfn "$PWD/skills/recover-sessions-after-restart" "$hermes_dir/recover-sessions-after-restart"
ln -sfn "$PWD/skills/new-omx-lane" "$hermes_dir/new-omx-lane"
```

After installing `codex-session-scout`, Codex can use the tool to:

- find active sessions
- locate a session by title fragment, id, cwd, or repo
- inspect recent activity
- fetch a session and summarize the latest messages
- inspect user requests and their recorded final replies without truncating extracted text
- correlate a hook failure with a supplied tmux pane and local hook/app logs

After installing `close-session`, Codex can use it to:

- inspect the current session with `codex-session-scout` before writing the handoff
- preserve open work, decisions, tests, and unblock items in a durable location
- commit session-owned changes when safe

After installing `resume-stalled-sessions`, Codex can inspect pane/scrollback and Scout evidence before choosing a bounded stalled-turn recovery action.

After installing `recover-sessions-after-restart`, Codex can identify eligible session roots and relaunch them after documented pane/process liveness checks; helper locking coordinates cooperating helper calls but does not guarantee global duplicate prevention against independent launchers.

## Files

- [`codex-session-scout`](./codex-session-scout): root launcher
- [`skills/codex-session-scout/scripts/codex-session-scout`](./skills/codex-session-scout/scripts/codex-session-scout): core implementation
- [`skills/codex-session-scout/SKILL.md`](./skills/codex-session-scout/SKILL.md): reusable skill definition
- [`skills/close-session/SKILL.md`](./skills/close-session/SKILL.md): durable session close-out workflow
- [`skills/close-session/REVIEW.md`](./skills/close-session/REVIEW.md): audit and repair rationale for the skill
- [`skills/resume-stalled-sessions/SKILL.md`](./skills/resume-stalled-sessions/SKILL.md): inspect evidence and safely recover a stalled turn
- [`skills/recover-sessions-after-restart/SKILL.md`](./skills/recover-sessions-after-restart/SKILL.md): find and safely relaunch eligible sessions after restart
- [`skills/new-omx-lane/SKILL.md`](./skills/new-omx-lane/SKILL.md): start an interactive OMX task in a dedicated tmux window
- [`skills/codex-omx-update/SKILL.md`](./skills/codex-omx-update/SKILL.md): update the Codex OMX plugin through the supported host workflow
- `new-omx-lane` is TUI-first; pass `--exec` explicitly for batch mode.
- `launch-lane` requires the exact caller slug and fails on collisions without suffix retry. The manual skill flow may choose a numeric suffix after checking collisions.

## Development

Run tests with `python3 -m unittest discover -s tests -v`.

## License

MIT
