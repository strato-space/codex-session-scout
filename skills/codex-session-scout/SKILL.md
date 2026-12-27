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
- find recorded command events across recent sessions without broad transcript searches

## Choose the evidence source

Use Scout when the question is about what local Codex session logs recorded:
requests, replies, child assignments/results, tool events, activity metadata,
or a logged hook failure. Local logs can be incomplete; a recorded reply or
tool event is evidence of what was logged, not proof that a request was
fulfilled, a command succeeded in the external world, or every server-side
message was captured.

Use repository inspection for questions about current source code, tests,
configuration, or symbol relationships. When native Codex role routing is
available, prefer the lightweight `explore` role for file/symbol/pattern
mapping. Use the configured `explore` role defaults; low-to-medium effort is
generally sufficient for straightforward lookup. Use a portable read-only
subagent when that role is unavailable. If subagents are unavailable or the
lookup is simple, inspect the repository directly with search and file-reading
tools. These are alternatives, not prerequisites: Scout and this skill do not
require OMX.

## Commands

### Resolve bundled tools

The Scout executable lives in this skill's bundled `scripts/` directory. Resolve
the directory of the currently loaded `SKILL.md`, then build the executable path
relative to it. Quote the variable so plugin installs with spaces work.

- Claude Code plugin skills expand `${CLAUDE_SKILL_DIR}` inside skill markdown;
  use it as `SKILL_DIR`.
- Codex does not document a skill-directory environment variable. Use the actual
  source path of this loaded skill shown in the active skill entry/context and
  set `SKILL_DIR` to its containing directory. Do not treat Claude substitutions
  as Codex variables, and do not infer a path from a home directory, cache, or
  cache version. Codex's `PLUGIN_ROOT` is documented for plugin hook commands,
  not as a skill-call variable.

Resolve and validate the path once for each shell invocation:

```bash
SKILL_DIR="${CLAUDE_SKILL_DIR:-}"
# On Codex, set SKILL_DIR from the exact active skill source path in context.
SCOUT_SCRIPT="$SKILL_DIR/scripts/codex-session-scout"
if [ -z "$SKILL_DIR" ] || [ ! -x "$SCOUT_SCRIPT" ]; then
  printf 'Cannot find the bundled Scout script beside the loaded skill; resolve this installed skill root and check the plugin installation.\n' >&2
  exit 2
fi
```

The code blocks below are command fragments. Before running each fragment,
prepend this resolver block in the same shell invocation; shell variables do not
carry between separate tool calls. Do not run a fragment by itself. The file
reference `scripts/codex-session-scout` is relative to this skill root.
This follows the [Agent Skills file-reference rules](https://agentskills.io/specification#file-references)
and the [Codex plugin skills layout](https://developers.openai.com/plugins/build/skills).
Codex documents plugin-root variables for hook commands, while this guidance
uses the source path shown for the loaded skill itself.

Run the bundled tool directly:

```bash
uv run "$SCOUT_SCRIPT" list --view ops --active-within 24h
```

### Resolve the current session

`current-session` reads exact `CODEX_SESSION_ID` (root) and
`CODEX_THREAD_ID` (active thread) values first. If either is missing, it also
selects the newest locally recorded `agent_type=user` session whose recorded
cwd matches the command cwd. Output keeps exact IDs and the cwd-selected Leader
candidate separately labeled; a subagent is never used as the Leader fallback.
Only the Leader is a restore target. Results come from local records and do not
prove process liveness.

These are command fragments; prepend the resolver block in the same shell
invocation as described above:

```bash
uv run "$SCOUT_SCRIPT" current-session
uv run "$SCOUT_SCRIPT" current-session --format json
uv run "$SCOUT_SCRIPT" current-session --source live --running-window 24h
```

If the cwd fallback exceeds its time budget, JSON reports
`lookup.fallback_status=incomplete_timeout` and says no absence is inferred.
Treat that as unknown/incomplete coverage, not as “no Leader session found.”
Any exact ID records and their provenance remain available in the result.

### Find recorded commands across sessions

Use the separate `commands` path for command-event discovery. It defaults to a
21-day lookback and the active `CODEX_HOME` (or `~/.codex`); other profiles are
opt-in and repeatable. Widen time with `--lookback 60d`, or explicitly request
all history with `--all-history`:

```bash
uv run "$SCOUT_SCRIPT" commands
uv run "$SCOUT_SCRIPT" commands --contains 'nvm install 24.22.1'
uv run "$SCOUT_SCRIPT" commands --install-only --limit 1
uv run "$SCOUT_SCRIPT" commands --lookback 60d --codex-home ~/.codex --codex-home ~/.codex2 --format json
uv run "$SCOUT_SCRIPT" commands --all-history --limit 50
```

This reports exact recorded tool inputs and any paired results with profile,
session, event timestamp, session cwd, tool, source file/line/call ID. Credential-
like values are redacted. Install labels are command-pattern heuristics only:
they do not imply successful installation. Results are `success`, `failure`,
or `unknown` based on recorded result evidence. The command is local/read-only
and never runs logged commands. Child/subagent sessions are conservatively
omitted unless a validated ownership projection is integrated; each omitted
child candidate creates an explicit warning. Partial, malformed, or unreadable
session/index data also produces warnings and a nonzero partial-result exit
signal. Profile indexes are isolated by selected CODEX_HOME, including
zero-byte timestamp fallback. No text, time, or proximity inference is used.
Use `commands` rather than changing the full-text behavior of `list`.
Use `--contains TEXT` for a literal command query or `--install-only` for
heuristic package-install candidates; `--limit 1` stops after the first
matching event in deterministic newest-first candidate order. Literal
prefiltering uses bounded newest-first batches after the recent-activity gate;
later batches are not scanned after the event limit is reached.

The pinned operational table is `Live, Age, Status, Agent, Session, CWD, Title`; `Age` is time since the session was created and `Live` is time since the last log activity. Always keep `Session` as the full UUID because it is copied into `codex resume <session-id>`; do not abbreviate it in summaries.

For a session-file record, `Status` is inferred from effective activity time and the last nonempty line: a timestamp within the running window with no readable `task_complete` event is `running`; a last nonempty line that parses as `task_complete` is `completed`; and activity outside the window without that event is `stale`. Effective activity time is file modification time, except zero-byte session files use `session_index.jsonl`'s `updated_at` when available. A recent zero-byte or unreadable file can therefore be labeled `running`. Every index-fallback record is labeled `stale`, even if the underlying session file exists but its record was filtered out. These labels do not directly inspect process state; `stale` does not prove a thread was stopped or cancelled.

Known filter limitation: filters run before session IDs are marked as seen. `--status stale` can therefore show a file-backed session whose actual session-file record was `running` or `completed`, while `--status running` may omit such records. Activity-age and running-window filters use effective activity time after session metadata lookup; for a zero-byte session, this uses `session_index.jsonl`'s `updated_at` when available. Index-fallback records remain labeled `stale`, so an entry can still appear as stale when status filtering excludes its file-backed record. For a status check, start with the default 24-hour list and inspect the session with `fetch` if the result matters; use `--all-history` only when older sessions are explicitly relevant.

Filter by a title fragment or id:

```bash
uv run "$SCOUT_SCRIPT" list --query build --view ops
```

Use regex matching:

```bash
uv run "$SCOUT_SCRIPT" list --regex 'review|worker' --view ops
```

Use path-aware filtering:

```bash
uv run "$SCOUT_SCRIPT" list --view paths --cwd /home/strato-space/copilot
uv run "$SCOUT_SCRIPT" list --columns live,age,status,agent_type,id,cwd,repo,title --repo strato-space/copilot
```

For session discovery, recovery, and active-session checks, start with the
relevant exact session IDs or cwd and the last 24 hours. Never run an unbounded
full-file search without a time or directory constraint. Prefer metadata
filters before full-text reads. Expand the time window or directory scope only
when no relevant results are found, retaining a time or directory bound.
Use full-file search only when explicitly requested and appropriate; keep it
scoped even then.

Use full-text matching across raw session JSONL within that scope:

```bash
uv run "$SCOUT_SCRIPT" list --source all --active-within 24h --cwd /path/to/project --fulltext 'codex-plugin-session-repair-2026-03-21.md' --columns id,title
```

Use a distinctive URL, identifier, or phrase to locate candidate sessions,
then inspect a match with `transcript`, `conversation`, or `fetch` depending on
whether you need the authored exchange, child-tree evidence, or raw events:

```bash
uv run "$SCOUT_SCRIPT" list --source all --active-within 24h --cwd /path/to/project --fulltext 'https://github.com/openai/codex/issues/28058' --columns id,title
uv run "$SCOUT_SCRIPT" list --source live --active-within 24h --cwd /path/to/project --fulltext 'scout-9' --status completed --columns id,title
```

`--fulltext` is a case-insensitive literal substring; `--fulltext-regex` is
grep-style regex. `--source live` excludes archives and `--source all` includes
them. Full-text and supplied metadata/status filters intersect; repeated
values in a repeatable filter dimension are ORed. Scoped searches apply
activity and metadata filters before reading full session content. The Python
matcher handles plain, gzip, and zstd session files. There is no
persistent search index/cache; additions, edits, and deletions are visible on
the next invocation. Historical synthetic benchmark runs against the pinned
previous implementation measured 9.48×–13.52× and 3.96×–5.23×. The latest
stable-metadata rerun measured 2.50×–2.87× repeated-median per-query speedups
(2.641× overall median) with exact stable result/metadata equality, including
`agent_nickname`; only time-derived `age`/`live_age` are excluded.
Fresh-process timings are not cold-storage measurements. See
[`benchmarks/scout-9-benchmark-2026-11-30.md`](../../benchmarks/scout-9-benchmark-2026-11-30.md)
for method and limits.

Optional repeated-search index (explicit commands only; search never creates it):

```bash
codex-session-scout index update --source all --sessions all --repo ~/src/project
codex-session-scout index metadata-update --sessions all
codex-session-scout search 'connection refused' --mode keywords --source all --repo project
codex-session-scout index rebuild --profile work --source sessions --sessions live
codex-session-scout index clear
codex-session-scout search 'connection refused' --raw --source sessions --sessions all
```

`index update` / `index rebuild` write the local SQLite FTS5 content index;
session content is read to index full-text search. `index metadata-update`
refreshes only session header and filesystem metadata for filtered list queries;
it never calls the content indexer or writes FTS docs. Existing `list --fulltext`
and `--fulltext-regex` remain index-free. `search --raw` reads
the selected source files directly and bypasses every index. Session raw search
accepts `--sessions live|all`; raw code search requires an explicit `--repo`
path. Raw search reports partial coverage when source enumeration or reads fail.
Raw and indexed session searches include supported file symlinks to `.jsonl`,
`.jsonl.gz`, and `.jsonl.zst` logs; symlinked directories are not traversed.
Code sources for index update/rebuild must also be explicitly selected with
`--repo`. Session/repository sources remain read-only, the index stays local,
and `index clear` removes its database, coverage manifest, and SQLite sidecars.
Use `--profile` and `--index-file` to isolate or relocate local storage.

`index update` incrementally refreshes changed/new sources and removes deleted
or moved entries inside the selected scope. `index rebuild` invalidates that
profile/source scope and rebuilds it; a failed rebuild rolls back to the prior
index. `--sessions live` rebuilds only live session entries and preserves
archived entries; `--sessions all` rebuilds both. Update, rebuild, and clear
serialize on a per-index sidecar lock. `index clear` removes the whole selected
database while retaining its small lock file for cross-process coordination.
Indexed search reports
the last refresh time, per-scope file counts, and any partial/degraded coverage.
Because indexed search does not rescan source directories, source freshness is
always reported as unverified since the last explicit refresh. Run `index
update` to refresh it or `search --raw` to get source-derived results. Missing
or corrupt indexes fail visibly with those recovery options. Indexed queries
are limited to 2,000 characters; longer queries return an explicit error.
For a local comparison, refresh once with `index update`, then time the same
query with `search --raw` and indexed `search`, keeping `--source`, `--sessions`,
`--repo`, `--mode`, and `--limit` identical. Record selected source-file and
indexed-scope counts alongside elapsed time; raw scans and indexed snapshots
have different freshness guarantees.

`list --cwd` and `list --repo` use the metadata snapshot created by an explicit
`index metadata-update --sessions live|all`.
The snapshot stores session header metadata and file/directory fingerprints,
not transcript bodies. Before filtering, Scout validates every selected file
and traversed directory fingerprint, including nonmatching sessions; changed,
missing, incomplete, or unavailable metadata triggers the normal raw list scan
and prints `raw metadata scan used`. Stable snapshots print `metadata index
used` and the number of freshness stat checks. The filesystem stat pass still
scales with the selected snapshot, while avoiding transcript header reads for
nonmatching candidates. Added, deleted, moved, or edited sessions therefore
fall back to raw data until the next metadata update. Metadata refresh is
independent of full-text `index update` and `index rebuild`; those commands do
not create or refresh the list metadata snapshot. `list` accepts
`--index-file` and `--profile` to select this local snapshot. Exact session-ID
fetches use finite direct path probes, then fingerprint-verified metadata-index
paths for nonstandard filenames, before using the compatibility scan. Metadata
reads use one SQLite read snapshot so concurrent index updates cannot mix
coverage and candidate rows.

Reproduce the metadata-list comparison with `python3
benchmarks/bench_metadata_list.py` (defaults: 2,000 generated sessions, 10
matches, five timed queries per mode). It measures `--cwd` and `--repo` through
the `collect_sessions` implementation used by the CLI and checks exact result-ID
parity. The recorded command, counts, timings, platform, and fixture limits are
in [`benchmarks/scout-24-metadata-list-2026-12-27.md`](../../benchmarks/scout-24-metadata-list-2026-12-27.md).

For `--source all`, matches stream newest-first by session-file modification
time (path breaks ties), with a 180-second default timeout. Override it with
`--fulltext-timeout SECONDS`. On timeout, emitted JSON results remain available;
narrow the search with `--cwd`, `--active-within`, `--source live`, or a more
distinctive phrase. Before the first result, Scout enumerates candidate paths
and modification times to establish order; this deadline-bounded setup counts
against the timeout, then exact matching and output stream sequentially.

Use regex matching across raw session JSONL:

```bash
uv run "$SCOUT_SCRIPT" list --source all --fulltext-regex 'Update File: .*codex-plugin-session-repair' --columns id,title
```

Fetch one session:

```bash
uv run "$SCOUT_SCRIPT" fetch <session-id>
```

Inspect structured terminal/failure evidence for one exact session:

```bash
uv run "$SCOUT_SCRIPT" recovery-evidence FULL_SESSION_ID --format json
```

`recovery-evidence` is a read-only local-log projection. It returns the exact
`session_id`/`session_path`, `coverage`, newest recognized `latest_turn_id`,
that turn's `latest_terminal`, `latest_failure` only when that terminal is
`task_failed`, `turn_aborted`, or `task_aborted`, and recognized terminal
`history`. Observations retain `source=session_log`, original line, timestamp,
turn relation (`current`, `historical`, or `unassigned`), unknown cause by
default, and the untouched raw event. `coverage.status` is `complete`,
`partial`, or `unavailable`; complete means only that the readable local file
was scanned. It does not establish process liveness, task fulfillment, or
server-side completion, and empty matches do not prove that no event occurred
outside the readable log. Unknown event types and malformed-line warnings are
reported, not interpreted.

For quota, 403, or failure detail missing from the focused projection—or when
coverage is partial/unavailable—inspect `fetch FULL_SESSION_ID --format json`
before falling back to tmux pane/scrollback. Keep full session and turn IDs,
raw event/excerpt, timestamp, and exact file/line or record reference. The
command does not infer a provider error schema or classify a cause from a
status code; recovery skills own the conservative action gate. A quota reset
notice and HTTP 403 HTML response are distinct observations, and unknown cause
stays unknown. Recovery evidence reads at most a 4 MiB window from plain logs. Large compressed logs use a bounded prefix and cannot establish the latest turn. Partial coverage is reported explicitly; tail line numbers are relative to the window. The public `recovery-evidence` CLI reports local evidence only;
it does not run the action gate or retry-history check, and no public
action-gate command is provided. Operators manually apply the recovery policy
to explicitly enumerated, demonstrably readable/searched histories. Any
no-match claim only concerns those histories: report “no matching receipt
found in searched histories”; that is not proof the allowance is globally
unused and does not provide host, exactly-once, or concurrent-operator
enforcement.

Follow one session in streaming mode (tail -f style):

```bash
uv run "$SCOUT_SCRIPT" follow <session-id>
```

Diagnose a visible hook failure such as `Hook failed / hook exited with code 1`:

```bash
uv run "$SCOUT_SCRIPT" diagnose SESSION_ID --tmux-pane '%0' --since 30m
uv run "$SCOUT_SCRIPT" diagnose SESSION_ID --since 30m --format json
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

1. Start with `list --view ops`, which defaults to the last 24 hours; use `--active-within DURATION` for a narrower or broader explicit window and `--all-history` only when older sessions are needed.
2. Add `--query` or `--regex` for title/id lookups, and `--cwd` / `--cwd-regex` / `--repo` for workdir-aware filtering when the list is noisy.
3. Use `--fulltext` or `--fulltext-regex` only for an explicitly requested content search, with a time or directory bound.
4. Use `transcript <session-id> --format compact` to review the user's requests and the final replies recorded for them. Use `fetch <session-id>` to inspect raw events and tool results when the user asks what actions the session attempted or performed. On a long thread `fetch` can dump the entire JSONL — hundreds of thousands of characters, including system/developer scaffolding — and lose the useful part in truncation; prefer `transcript --format compact` for the authored exchange, and read the tail of the session JSONL (its path is in the thread metadata) for the last events or failure.
5. Use `overview <session-id>` for the initial request/task, completed final answer, and descendant subagent statuses in one report.
6. Use `diagnose <session-id>` for hook failures; capture a tmux pane only with an explicit pane id.
7. For a status question, summarize relevant recent events. When the user asks to review requests and replies, return the compact transcript with its complete extracted text; do not shorten or truncate it to save space. A recorded final reply alone does not prove that the request was fulfilled or an action executed.

## Resuming an interrupted thread

When the user asks to continue a thread, determine completion and attribution
separately. `transcript <id> --format compact` may report `no_final`,
`interrupted`, or a missing final as evidence that completion is unfinished or
unproven; `ambiguous_shared_turn` describes attribution and can accompany a
renderable candidate final, so ambiguity alone does not mean the last turn
failed or justify rerunning it. Inspect the raw log's last terminal event for a
structured failure, including nested `payload.error` on `task_complete` when
present; compact transcript output may not show it. This can distinguish a
completed answer from an interrupted run caused by a network, usage, or limit
error. If the last turn has no final answer, treat the thread as unfinished and
resume from the last durable state (files, commits, running processes,
checkpoints) instead of assuming the previous reply was the answer. Do not redo
completed work: re-read the last user request and the recorded actions, then
continue.

## Notes

- The public CLI uses dash-case command names and explicit subcommands.
- The default `ops` view shows `Agent` / `agent_type` (`user` or a subagent role such as `architect` / `code-reviewer`) when session metadata provides it.
- The tool reads renamed thread names from `session_index.jsonl` when available.
- `path` remains the session log file path; `cwd` and `repo` are first-class metadata surfaces when they exist in session logs.
- The default data sources resolve from `CODEX_HOME` or `~/.codex`; app logs use `logs_2.sqlite` under the same root.

## Provenance and version check

An installed skill is only as current as the copy or symlink Hermes points at, and a plain copy never receives the upstream repo's commits.

- Resolve the path before trusting it: `ls -ld "<skill-dir>"` shows whether the entry is a symlink (leading `l` in the mode column), and `python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "<skill-dir>"` prints the real target on macOS and Linux.
- When it is a symlink into a git clone, inspect local edits with `git -C "<repo>" status --short -- "<skill-dir-relative-to-repo>"`. If project/network policy permits, fetch and compare commits with the configured upstream, for example `git -C "<repo>" fetch` followed by `git -C "<repo>" rev-list --left-right --count origin/<branch>...HEAD`. `fetch` uses the network and writes fetched objects and remote-tracking ref updates into the local clone; do not run it where those effects are disallowed. `0 0` means the commits match; the left number is commits origin has that the clone lacks. `rev-list` does not report uncommitted edits.
- When it is a plain copy, diff it against the source: `diff -rq "<copy>" "<source-dir>"`. Differences inside generated caches (`__pycache__`) are noise; anything else means the copy is stale or locally patched.
- Resolve every path quoted by docs or examples with `python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "<path>"` before running it: a documented path can point at a static snapshot that never updates while the live skill elsewhere stays current.

## Inspect user requests and recorded final replies

```bash
uv run "$SCOUT_SCRIPT" transcript SESSION_ID
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --message MESSAGE_ID --format json
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --format compact
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --git-commands all --repository-activity none
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --beads-commands all
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --session-header none
uv run "$SCOUT_SCRIPT" transcript SESSION_ID --comment-text none
uv run "$SCOUT_SCRIPT" transcript SESSION_ID OTHER_SESSION_ID
```

## Link sessions to local commits

Use the read-only `changes` view for exact session/commit evidence:

```bash
uv run "$SCOUT_SCRIPT" changes SESSION_ID
uv run "$SCOUT_SCRIPT" changes SESSION_ID OTHER_SESSION_ID --format json
uv run "$SCOUT_SCRIPT" changes SESSION_ID --commit FULL_OR_ABBREVIATED_SHA --repo /path/to/repo
uv run "$SCOUT_SCRIPT" changes SESSION_ID --repo /path/to/repo --entire
```

`direct` links require a recognized exact session trailer in local commit history
or an exact commit ID in a successful recorded Git operation and local history;
this means explicit reference, not authorship or causation. `candidate` labels an
exact observed ID whose outcome failed, conflicted, is unknown, or whose
repository/history evidence is incomplete. `--commit` creates a `user-selected`
link; when recorded repository
evidence is ambiguous, pass `--repo`. The view reports repo root, commit SHA and
subject, local ref decorations, changed files, diff-stat, and source event/trailer
evidence. Repository lookup is per command invocation, including recorded Git
`-C`, `--git-dir`, and `--work-tree`; session cwd is informational only and never
a fallback. Trailer scanning is limited to 5,000 local commits per identified
repository. No time, prose, subject, or current-repository inference is used; no
logged command runs, repo mutates, or data uploads. The view gives diff-stat, not
a full patch. Git inspections disable lazy promisor fetches and all Git
transports; missing objects remain unknown with an incomplete-coverage gap.
Missing or ambiguous evidence remains unknown with a gap.
Optional `--entire` requires explicit `--repo`. It reads filtered Entire
checkpoint inventory and uses `entire import codex --dry-run --session ID` only
when installed help confirms non-writing behavior. Entire's Codex import is
experimental and may change; unsupported/absent CLI, errors, and no-match
results remain unknown, including because dry-run has a limited session age
window. Scout never invokes import without `--dry-run`, attach, resume, push,
checkout, or switch operations.

Use `overview` when the user wants the first/final pair for a main session and
its direct or nested subagents in one result:

```bash
uv run "$SCOUT_SCRIPT" overview SESSION_ID
uv run "$SCOUT_SCRIPT" overview SESSION_ID --format json
```

Use `conversation` when the user wants the recorded, attributed exchange across
the main session and its discoverable subagent tree:

```bash
uv run "$SCOUT_SCRIPT" conversation SESSION_ID
uv run "$SCOUT_SCRIPT" conversation SESSION_ID --source live --max-chars 500
uv run "$SCOUT_SCRIPT" conversation SESSION_ID --format json
```

For a focused search of exact child assignment/result text, add filters:

```bash
uv run "$SCOUT_SCRIPT" conversation ROOT_SESSION_ID \
  --keyword 'auth timeout' --keyword 'retry' --role executor \
  --session-id CHILD_SESSION_ID --status completed
```

`--keyword` is a literal, case-insensitive substring over `child_assignment`
and `child_result` text, not regex or semantic search. Role is a
case-insensitive exact match; child session ID is exact; status is derived from
local log/index evidence (`completed`, `running`, `stale`, or `unknown` when
evidence is unavailable). Repeated values in one dimension are ORed, while
different dimensions are ANDed. Filtered compact output shows only matching
children/records, an explicit no-match message, and discovered-tree coverage
counts for excluded children, missing finals, child/parent partial logs, and
attribution-gap warning entries. The denominator is the metadata-discovered
session tree, not exhaustive server-side history. Filtered JSON retains full
matching text and source provenance. These options
do not change the default conversation output when omitted; status does not
depend on a readable final.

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

The observed V1 assignment is a `spawn_agent` call whose `receiver_thread_ids`
selects its target child; the associated stored prompt is only an assignment
preview. Child-local `UserMessage`, `AgentMessage`, and assistant commentary
are separate records, while a result is supported only by that child's
`task_complete`. Tool traces retain recorded `function_call` name/arguments
and its `function_call_output`, paired by stable `call_id`; a matching
`CommandExecution` may add status, exit code, duration, and output. Missing or
conflicting links remain unpaired/unknown. Use `fetch` when the projection
omits raw event fields; raw presence still does not prove delivery or external
execution.

V2 child tool traces require both a validated paginated child-history boundary
and a proven owned turn; child-local `function_call`, `function_call_output`,
and `CommandExecution` observations retain source references and ordering.
An exact, unique stable `call_id` may pair a pre-boundary inherited parent call
with one child-local output; the call carries structured
`origin=parent_pre_boundary` provenance and is labeled `parent/pre-boundary`,
never child-local. Unmatched inherited calls are omitted. Missing/invalid
boundaries omit event payloads with an unavailable warning; missing,
whitespace-padded, duplicate, or conflicting IDs remain unpaired. Malformed/partial logs are explicit
coverage limitations. This is projection of local records only: Scout does
not decrypt payloads, infer ownership by text/proximity, or claim completeness.

For V2, distinguish discovering a child/session from recovering its local
message text. Scout may extract ordinary locally readable `AgentMessage`
content; it attributes participants only where explicit author/recipient
paths support the mapping, while missing or mismatched links remain unknown. Some recognized
collaboration calls also record an optional readable `task_message` audit
copy; Scout exposes only that recorded copy and its source reference. It is
not decrypted payload, cryptographic verification, proof of delivery, or an
exhaustive conversation. The ordinary V2 `message` argument may be opaque; no
decryption or inference is attempted in conversation/overview projections,
opaque payloads remain unavailable there, and lifecycle records are not
conversation text or child results. Use `fetch` to inspect the raw event shape,
not to recover opaque plaintext; raw output may print logged ciphertext or
opaque values as-is, so treat it as sensitive.

Conversation/overview projection text, including tool arguments/results and
credential-like values, is returned as-is: there is no implicit redaction or
runtime warning. Treat output as sensitive. The projections do not upload logs
or decrypt encrypted payloads; encrypted and non-text content is marked
unavailable there. Use `fetch` as the raw-log escape hatch when a projection
lacks needed details. Raw `fetch` output may contain and print logged
ciphertext or opaque values as-is; it cannot recover plaintext. Local logs can
be incomplete; read coverage warnings and do not present the output as an
exhaustive server transcript.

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
assumed-to-be-plain-Base64 text. In the overview projection, if no linked
parent spawn preview exists, preserve any readable message header and show an
unavailable marker for the payload; do not attempt to decrypt or render the
ciphertext as plaintext. The status labels are inferred from local log time
and terminal events, not a direct process-liveness check. Raw `fetch` output
may still print ciphertext as logged.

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

Omitted `--format` defaults to compact; `--compact` is an explicit alias. Use
`--format json` or `--format jsonl` to preserve dialogue-record objects and the
outer list/line-stream form while appending typed `record_kind=activity_event`
rows for Git, hosted repository, and Beads activity, plus typed
`record_kind=coverage_warning` rows for incomplete/opaque coverage with a family
label when known. Activity rows preserve full
session/invocation/effective cwd, target identity, source refs, actor, and result
fields independent of compact cwd suppression. An empty-dialogue session gets a
`record_kind=session_context` row for session cwd/source provenance. Family
`none` settings suppress those activity rows. Compact prints `---USER` / `---AGENT`, followed by
separate `---GIT-COMMANDS` and `---REPOSITORY-ACTIVITY` blocks when evidence is
recorded. Use `--git-commands {none,summary,all}` (default `summary`) for no
Git activity, known state-changing Git invocations, or all recognized Git
invocations. Use `--repository-activity {none,summary,all}` (default `summary`)
for hosted issue, pull-request, and comment events from recorded GitHub
connector calls or supported `gh` CLI commands; `all` also includes recognized
reads. `--comment-text {none,summary,full}` hides, previews, or explicitly shows
comment text; credential-like values remain redacted in every mode.
`--beads-commands {none,summary,all}` (default `summary`) emits recorded Beads
task commands separately in `---BEADS-COMMANDS`; `all` additionally includes
recognized read-only commands. Store/project identity is resolved only from an
explicit `bd --db` or the recorded invocation/command cwd under `.beads`, not
from session cwd alone. Requesting speaker, executing tool, and recorded Beads
actor remain distinct. “None observed” is not proof of “not used”; incomplete
or opaque logs report usage unknown with a coverage warning.
Compact transcript output begins with `---SESSION`;
`--session-header {none,summary}` (default `summary`) hides or includes this compact-only metadata.
It uses explicit session ID, transcript path, session cwd, start time/basis,
recorded title/repository/agent type, and live/archive origin fields. Recorded
session metadata timestamps are timezone-qualified; when unavailable, a labeled
file-mtime fallback or `unknown` is shown. The process cwd is never substituted
for missing session cwd, and recorded `file://` paths are normalized locally.
For Git and Beads event rows, normalized `invocation-cwd` is omitted when it
matches the header's `session-cwd`; different or unknown invocation cwd is shown,
and `--session-header none` makes every event show invocation cwd. Missing cwd
is `unknown` with a coverage warning, not copied from the session. A simple,
unambiguous shell `cd`/`pushd` is separately labeled `effective-cwd`; explicit
Git/Beads target overrides remain visible independently of this suppression.
Git actors are distinct: `requested-by` is the recorded requesting speaker,
`executor` is the recorded tool, and `recorded-git-author` appears only when
author metadata is present in recorded output; missing actors display `unknown`.

Each Git event separates session cwd, exact tool invocation cwd, command-level
cwd when directly evidenced, Git `-C` / `--git-dir` / `--work-tree` overrides,
and a resolved local repository root when available. Invocation cwd is never
substituted from session cwd. A simple initial `cd DIR && git ...` or
`pushd DIR && git ...` may be identified; complex shell expressions remain
unknown. Hosted target owner/repository/object identity is shown only when the
recorded command or connector arguments/results contain it; Scout does not infer
the target from the current repository, prose, or time proximity. A recorded call
is an attempt, not proof of a remote effect. Output includes source line/event/
call/turn references, result status or unknown, and coverage warnings for missing
local Git targets. Reused call IDs across turns are not paired and keep their
result/confirmation unknown or conflicted. No logged command is executed and no
data is uploaded.

Compact preserves all extracted dialogue text without display truncation and
labels ambiguous, interrupted, missing, or unlinked answers instead of
asserting a false match; images and other non-text content are not extracted.
Successful `Success` / `completed` statuses and `exit_code=0` are omitted.
Nonzero exit codes and recorded non-success statuses are preserved separately;
when those values conflict, both are retained (including a conflicting zero
code) and the mismatch is marked rather than normalized. Explicit JSON and JSONL
output is unchanged.

For multiple explicitly supplied IDs, omitted `--format` defaults to compact
sections in input order (including duplicate occurrences). Each section shows
its title when available, full copyable ID, `codex://threads/<session-id>`
Desktop link, and a per-session result. Missing, unreadable, or message-missing
sections do not prevent later output, but any failure returns a nonzero exit
status. Repeated `--message` IDs are checked independently for each session;
any missing selection suppresses that session's entire body. Multi-ID calls
reject explicit JSON/JSONL formats. Scout processes only supplied IDs; local
paths may be scanned to resolve them. Rootness and independence are caller
preconditions. Scout does not automatically enumerate IDs or traverse/merge a
session tree.
Batch IDs containing non-printable characters are rejected with a generic
usage error (exit status 2) before any batch sections are printed; single-ID
behavior is unchanged.
