---
name: close-session
description: >-
  Close the current session with a durable handoff in a ticket system, STATUS.md, repository, or local file; preserve open work and decisions, commit this session's changes when safe, and recommend archiving. Use when the user says "close-session", "close the session", "wrap up", "cerrá la sesión", "cerramos" or similar. Lighter than a release checklist: no release brief, no push to production.
---

# close-session

Goal: preserve the session's relevant outcomes and open work so the user can resume without rereading the conversation.
Report any gaps in the evidence or handoff. Describe outcomes; if
the harness has a better native way to do a step (its own close-out box, task list, archive action), use it.

**User overrides win.** If the user's instructions (CLAUDE.md, AGENTS.md or similar) define STATUS.md section names, a
priority marker, a language, a git policy or a status page, use theirs. Defaults below apply only where they say
nothing.

## Project instructions and Landing the Plane

Before choosing a handoff destination, find and read the applicable project `AGENTS.md` (including parent
directories and relevant nested instructions). If it contains a `Landing the Plane` / `Session Completion`
section, treat that section as part of this skill's required close-out workflow and follow its applicable steps;
do not silently skip it because this skill has a separate close-out sequence. Reconcile overlaps by following the
project instructions and the user's Git policy, while retaining this skill's privacy, ownership, and safe-write
constraints. Report any requirement that cannot be completed and why.

When Beads is configured for the project, include its applicable `Landing the Plane` steps in the close-out:
record actionable remaining work, update issue states, and verify the handoff in the correct Beads context. A `bd`
executable by itself does not prove that Beads belongs to the project; verify `.beads/` or another explicit project
configuration before writing.

For a Beads-backed project with no Git repository, adapt Git-specific Landing the Plane steps to the available
tracker: record pending work and the handoff in Beads, update and verify issue states, and report the Beads issue
identifiers. Do not run `git pull`, `git push`, `bd sync`, Git commit, branch cleanup, or other repository-only
steps when there is no Git repository. Do not treat the missing Git repository as a reason to skip the remaining
applicable Beads close-out steps or to claim a push occurred.

## Operating distinctions

- A **session observation** is evidence from this conversation or its Codex session record. A cross-session
  **pattern** is a recurrence of comparable observations across distinct sessions; one occurrence is not enough.
- A **handoff item** is unfinished, actionable work. An **issue tracker** is the project's configured system for
  recording and managing work, such as Beads, GitHub Issues, GitLab Issues, Jira, or Linear. A **bead** is an issue
  in Beads; other trackers use their own issue types and workflows.
- A **canonical skill copy** is the full, editable source in the user's repository. The installed copy under
  `~/.codex/skills/` is a runtime installation, not automatically a Git repository.
- The practical goal is continuity: preserve evidence-backed work and decisions so the next session can resume
  without reconstructing this conversation.

## Phase 1. Pre-introspection session-change commit

Before any session introspection, handoff, task-store/status/backlog update, archive recommendation, or status-page
refresh, decide whether this session has safely attributable changes to preserve. Use only context already available
at close-out entry and current repository/index state; do not use Scout fetches, transcripts, retrospective review,
or other introspection to establish ownership.

1. Enumerate the complete set of affected repositories already known at entry and preflight every one before creating
   any Phase 1 commit. Identify commits already made in this session and unpushed commits attributable from known
   context; preserve their IDs and never amend or rebase them. Do not infer ownership or complete scope from
   `git status` or a diff alone. An empty observed diff or incomplete context does not establish a no-op; scope must
   be known, and each change/commit included must already be unambiguously attributable to this session.
2. If context/scope or ownership of an unpushed commit is uncertain, a no-op cannot be established, or any applicable changes cannot safely be isolated
   into a session-only commit while preserving staged/index state and unrelated work, STOP before Phase 2 and report
   the uncertainty/path for the user's decision. Do not use introspection to resolve attribution. No applicable
   session work or no Git repository is a no-op only when scope is known; do not fabricate a commit.
3. Only after all repositories pass preflight, process each Git repository independently. Inspect staged/unstaged changes;
   stage only remaining session-owned content and inspect the staged diff. Isolate only session-owned hunks in shared
   files when safe; otherwise leave mixed/unowned changes uncommitted and stop before Phase 2, reporting path/reason.
   Preserve pre-existing staged changes and other work. Use an isolated temporary index for unrelated staged changes
   only when safe, then verify the normal staged changes remain intact after commit, accounting for HEAD movement.
   Never overwrite or reset another person's index/work. Create at most one new Phase 1 commit per repo, or record a
   known-scope no-op only if there are no applicable uncommitted changes and no attributable unpushed session commits.
   Record each repo path and all existing/new commit IDs. After the commit/no-op decision, explicitly attempt a
   policy-permitted push of all attributable Phase 1 commits, existing and newly created, without rewriting; this
   also applies when only an existing unpushed commit is present. A known no-work/no-Git no-op makes no fake commit.
   Check applicable CI/results after push. Push only under configured policy and timing/workflow gates; never push
   production or bypass required checks, branch protection, reviews, or human approval. Record actual push and CI
   results. A blocked/deferred/unauthorized push or CI gate after a safe commit is non-blocking: record the exact
   commit ID and reason, and do not claim delivery. Put recoverable failures or scriptable retries in Pending/Next
   session; use `Unblock` only when progress genuinely requires user-only input or action (such as credentials,
   external approval, or a decision only the user can make). Continue across known repos when safe.
4. If any required Phase 1 commit cannot be created—including a `git commit` operation failure before any new
   Phase 1 commit exists—stop before Phase 2, report every known repository's exact outcome, and do not roll back
   safe commits already created. This does not apply to a known-scope no-op (no applicable work or no Git), which
   may proceed to Phase 2. A blocked push after a safely-created Phase 1 commit is also non-blocking as stated above.

## Phase 2. Inspect, hand off, and close out

Phase 2 begins only after the Phase 1 decision is complete. It owns the entire existing Inspect-through-Refresh
workflow below: all Scout/session/transcript-derived material, handoff and task-store writes, status/backlog changes,
loose-thread decisions, archive recommendations, and refresh outputs are Phase 2 work and must never enter the
Phase 1 commit.

## 1. Inspect this session and find what is still open

Use the `codex-session-scout` skill to inspect the current session before writing the handoff:

1. Identify the exact current session. Prefer its full session ID; otherwise match the active Scout entry against
   the current working directory and conversation title. If more than one entry remains plausible, do not choose
   by recency alone. Use `fetch` for the selected session's events and `transcript --format compact` to review user
   requests and agent replies. If the session cannot be identified or read, state that limitation and do not claim
   introspection was completed.
2. Read for explicit user feedback, corrections, unresolved requests, and recurring interaction patterns. A
   recurrence claim requires evidence from at least two distinct sessions; repeated messages in one session count
   as one occurrence. The observations must concern the same behavior in comparable circumstances; two sessions
   are a minimum, not proof of a stable general tendency. Label uncertain comparisons as hypotheses. Record dates
   and enough source references to verify the comparison. Distinguish direct user feedback from agent inference.
3. Before writing transcript-derived material to Beads or any other issue tracker, check whether the remote or
   issue store is public/shared and whether the content includes sensitive details. Store only the minimum useful
   summary; omit transcript excerpts and full session IDs from public issues unless they are necessary and safe.
   Keep private evidence in the session record and reference it in a privacy-preserving way.
4. Turn an observation into a work item only when it identifies a concrete, useful change. Separate confirmed
   user feedback from an agent hypothesis; label the latter as tentative and omit it if it cannot be tested.
   Do not create generic “improve the assistant” items or duplicate an existing issue.

Then inspect the current repository (if one exists) and its existing status/backlog before collecting open items:


From this conversation and every repo or folder it touched, not only the working directory (for each Git repo,
`git status --short`, commits made in this session, and unpushed commits; without Git, inspect the configured
tracker and relevant files):
- **Test**: things built here that a human must try. Concrete steps: command, URL or flow, expected result.
- **Unblock**: decisions or actions only the user can take (product choices, approvals, credentials, pushing to a
  production repo, external accounts). Each with options and your recommendation.
- **Pending**: work discussed or started but not done, that was not resolved later in the conversation.
- **Decisions**: decisions taken here that a future agent must not reopen.

Anything you asked the user to do (run a script or command, apply a migration,
change a setting, load a credential, answer a question) that the conversation
does not show as done goes under Unblock only when it genuinely requires the
user: credentials, external approvals, account actions, a product decision only
the user can make, or a security gate the agent cannot pass. A scriptable step
the next session can run is not an Unblock item — put the exact command in Next
session and leave it to the next agent. Do not hand routine work back as steps
the user must perform; ask only for what the next agent cannot pass. If an
item's effect is cheap to check (the migration exists, the variable is set by
name, the file changed), check it and drop it if done; never read secret values
to check.

Anything waiting on a third party (a reply, an approval, a support ticket) goes to the chosen task store with who, what was
asked, when, and what to do once it arrives. A deadline that requires a user-only action or decision also goes under
Unblock; a deadline that only requires the next agent to follow up stays in the task store and Pending/Next session.

Files this session produced outside any repo that the user needs (scratchpad, `/tmp`, downloads, generated reports)
disappear or get lost: move them into the repo, or name their full path in the close-out.

Drop anything resolved later in the same conversation. Do not invent items to fill a section.

**Loose threads: ask, in as few rounds as fit.** After reading the available `STATUS.md` and task store, go through the conversation
again for threads that fit none of the lists above and are not already recorded: an analysis or proposal you made that
the user never answered, an idea the user floated and nobody followed up, a question left hanging, a topic dropped
when the conversation moved on. You cannot tell on your own whether the user still wants these, so do not drop them
silently and do not file them as actionable work by default. Before asking, persist the known handoff using section 2;
record each unresolved thread there as awaiting the user's decision, without creating a task for it. Then ask one
question per thread (the harness's question UI when available),
with your recommendation first among backlog, Unblock and drop, and put as many questions in each round as the UI allows. If
there are more threads than fit, ask another round. If an answer opens a doubt (the user wants it but it is unclear
what exactly), ask a follow-up before filing it: a vague backlog item is as useless as a lost one. File what the user
keeps, drop the rest, and update the handoff after the user answers. If the harness has no question UI, ask the same
concise question in chat. While awaiting an answer, retain the saved handoff and recommend keeping the session. If
there are no loose threads, do not ask.

**If the conversation was compacted, or the context is above roughly 80% full** (the close-out itself could trigger a
compaction, and early turns are easy to miss in a very long context), read the full transcript before
listing anything: requests, decisions and pending work from the early part are exactly what a summary loses. Use the
harness's own way to read or search the session's transcript; in Claude Code CLI it is the session's `.jsonl` under
`~/.claude/projects/<project>/`, in Codex the rollout under `~/.codex/sessions/`. Do not load it into your own context,
which is already full: if the harness has subagents, hand the transcript to one on a cheaper model and ask it for the
list only (requests to the user, pending work, unblock items, decisions, each with where it appears), reading in
chunks. Without subagents, read it in chunks yourself and keep only the items, not the text. If it cannot be read, say
so in the close-out and recommend keeping the session instead of archiving.

## 2. Persist a handoff in every case

Always create or update a durable handoff, even if nothing the session touched
lives in a repo. A handoff is not a substitute for Phase 1: if this session has
attributable uncommitted or unpushed changes, commit and push them first (or
report the exact reason they were left); a ticket comment does not preserve the
work. Resolve symlinks before deciding: a file under a
config folder (`~/.claude/scripts`, `~/.codex`) may link into a repo. Resolve it and find the owning Git root before
choosing where project work belongs. If the installed skill is a standalone file outside Git, do not treat the
skill installation directory as the project repo or write project handoff data there.

### 2a. Choose the handoff destination

Identify the relevant project and its existing task store, including a configured ticket system outside Git. Apply
user instructions and access permissions. Check for duplicate issues before creating or updating any. Preserve the
outcome, current state, actionable pending work, decisions, tests, blockers, relevant paths and a next-session prompt;
mark unknowns and do not invent work. Apply the privacy check in section 1 to all destinations.

The cases below can overlap. Choose in this order: explicit user or project instructions; an accessible configured
project tracker; an existing project `STATUS.md`; a new `STATUS.md` in the affected repo; otherwise a local handoff
file. If the selected configured destination is unavailable, use the fallback described below and report the gap.

- **Beads or another issue tracker configured for the project:** use that tracker's established workflow for both
  handoff and actionable follow-up, including improvements supported by session introspection. Verify that the
  tracker belongs to this project and is accessible. For Beads, verify its project context (for example `.beads/`
  and a working `bd` context); the executable alone is insufficient. For another tracker, use its configured
  project, issue types, permissions, and available integration or CLI; do not use Beads-specific commands or assume
  that `.beads/` is required. Create or update a handoff issue with the
  context needed to resume, and link or create separate actionable follow-up issues where useful. If `STATUS.md`
  is also maintained, update its concise status and link the issues.
- **Only a project `STATUS.md` is used:** update that file with the full handoff, including pending work and a
  next-session prompt. Do not require a separate backlog merely to hold that work.
- **Repo without a configured ticket system or existing status:** create `STATUS.md` at the repo root with the full
  handoff. Use an established backlog as well if the repo already has one; do not initialize Beads automatically.
- **No repo:** use an existing project `STATUS.md` or configured ticket system if available. If Beads is explicitly
  configured and accessible for this no-repo context, store the handoff and actionable follow-up there; apply the
  no-Git adaptation in Project instructions and Landing the Plane. Otherwise create a uniquely named Markdown
  handoff under `~/.codex/handoffs/` with the date and session ID when known, without overwriting another handoff.
  Include its absolute path or ticket identifier in the close-out.

If a configured store is unavailable or its configuration is uncertain, preserve the handoff in an existing local
`STATUS.md`, or in a uniquely named file under `~/.codex/handoffs/` if none exists. Report the failed destination
and fallback path; do not claim the ticket was created. Never initialize a tracker to resolve uncertainty.

### 2b. Handoff content

- When the user says they will start a new session, include the exact resume
  command or first action, whether the tree is clean or which paths are
  uncommitted, and the current blocker or next step. Without this the next
  session has to reconstruct state from scratch.
- Durable decisions go where the repo keeps them (`AGENTS.md`, decision log, backlog notes). Ask only if it would change repo rules.
- When using `STATUS.md`, update it while preserving still-valid information from earlier sessions and removing
  items verified done. In a status-only project, add a Pending section with actionable items. Default layout:

```markdown
# Status

_Updated YYYY-MM-DD · <agent>_

## Test
- [ ] <flow>: <what changed>. How: <steps>. _(«conversation title» · tool · dd/mm)_

## Unblock
- <decision>. **Recommend:** <x>. (options: a / b / c) _(«conversation title» · tool · dd/mm)_

## Last change
<one line>

## Next session
<a ready-to-paste prompt for the next agent: objective, where to start, what not to reopen. Two to four lines.>
```

Empty sections say `Nothing.` Make it as long as needed, with urgent items first. Where a ticket system or backlog holds pending work, link it; where `STATUS.md` is the only store, keep the pending details there.

Prefix with `[PRIORITY]` the items that should not wait past this week (money at risk, a deadline, something blocking
other work), at most 3 per repo, and remove the mark once it no longer applies. A status page can surface them first.

Keep each item in that shape (what it is, the recommendation, the options or the how, the source conversation): the
status page splits items on those markers.


## 3. Close-out

The summary is 3 to 5 lines by default: what was done (one line), what to test, what to unblock, and anything to
review. Use the user's language, no headers. Exceed that line budget only when needed to report every affected
repository's Phase 1 and Phase 2 commit ID and actual push result or exact blocker; never omit a repository outcome
to fit the limit. Steps 4 and 5 add at most one line each (the archive recommendation, the page refresh).

Do not print the final summary until Phase 2 repository commit/push/CI outcomes and the final current-session Archive/Keep
recommendation are known. Before the final Phase 2 commit, ensure all then-known test and Unblock items—including
Phase 1 push blockers—are represented in the chosen durable handoff. If missing, add them before committing Phase 2;
never drop them from the summary to make them match. Phase 2 commit/push outcomes learned only after that final
Phase 2 commit/push may be reported accurately in the final summary without another handoff commit. Do not amend
that commit or create a third commit solely to record those later outcomes. Include the handoff path or ticket
identifier. If persistence fails, report the gap and recommend keeping the session.

## 4. Archive recommendation

First check what this session left running, by looking, not from memory: background shells and dev servers it
started (and the ports it used), scheduled wakeups, loops or cron jobs it created, subagents or side sessions still
working, worktrees with work not merged anywhere. Stop what is this session's own and no longer needed; anything that
must stay (a scheduled job, a side session) goes in the close-out. Never stop something another session started:
mention it in one line.

Also inspect Codex chats in the current project whose last activity is more than seven days old. Use the last
activity/update time, not the chat's creation date. Review the available summary and status, and inspect the handoff
only as needed to determine whether the work is complete. Archive an eligible chat without asking again when its work
is complete or its remaining work is durably handed off, and nothing belonging to it is running or uncommitted. Keep
and report chats that are active, unfinished without a handoff, uncommitted, or unclear. Do not apply this cleanup to
unrelated projects or ChatGPT conversations. This standing age-based rule does not replace the confirmation below
for archiving the current session.

The current-session decision below is provisional until Phase 2 Git completion. Do not ask for or execute the
current-session archive action here; defer final Archive/Keep evaluation and question until after all Phase 2
repository commit/push attempts. Continue to inspect/stop owned processes and review/archive
eligible old chats as specified above.

Recommend archiving or keeping the session, in one line with the reason:
- **Archive** when all open work is durably recorded in an appropriate accessible place, the necessary context can
  be recovered, nothing belonging to this session is running or uncommitted, and no session commits remain unpushed
  outside a production repo. Identify the handoff location in the close-out. If no durable handoff exists, recommend
  keeping the session.
- **Keep** when this session’s work is still running, uncommitted or unpushed outside a production repo, or its next
  step depends on context not captured in the handoff (say what). Mention other sessions’ work without stopping it.

After Phase 2 Git completion, first recompute this current-session recommendation using actual per-repository
commit and push state, resolving any stale `Unblock` if a later push delivered an earlier commit. Then compose and
print the final summary including that recommendation, and only afterward ask once, with the final recommendation as
the default answer (use the harness's question or button UI when it has one). Archive the current session only after
the user says yes; never archive before Phase 2 repository operations and the final summary are complete. On yes, archive through the harness if it can; otherwise say it is safe to archive by hand.

## 5. Refresh the status page

Only if `STATUS.md` changed and the user's instructions name a status page and how to refresh it. Run exactly the
steps they give and nothing else. When they say the page reads from a database and a script prints the write to
apply, apply that output as printed: do not read the page, do not regenerate or republish it, do not open the
written file. If a step fails, skip the refresh and say so in one line; the page's own schedule will pick it up.
If this session changed the page's own code (its shell or template, not the data it shows), the data write alone
will not show it: republish the page once, the way the user's instructions say, and say so in the close-out.
Without such instructions, skip this step.

## Phase 2 Git completion

After all Phase 2 outputs, including Refresh, process each affected Git repository independently. Where Phase 2
outputs exist, create at most one distinct commit per repo containing only that repo's Phase 2 outputs. Apply Phase 1
staging, shared-file isolation, index-preservation, and temporary-index safeguards. If isolation fails, leave that
repo's changes uncommitted and report path/reason; do not mix them into another repo's commit. A repo with no Phase 2
outputs or no Git repository is a no-op; do not fabricate a commit. Track each repo path and commit ID. After creating
each Phase 2 commit, explicitly attempt its policy-permitted push, then check applicable CI/results. Record actual
push/CI outcomes for the final summary. Record failed Phase 2 pushes or CI checks accurately: put recoverable failures
or scriptable retries in Pending/Next session, and use `Unblock` only when a user-only action or approval is required.
If learned only after the final Phase 2 commit, report them accurately in the final summary, not by amending or
creating a third commit. Push only under configured policy and timing/workflow gates; never push production or bypass required checks,
branch protection, reviews, or human approval. Report the final summary only after both phases' commit/push/CI
outcomes are known, with each commit ID and actual result or exact blocker. If a Phase 2 push also delivers the Phase 1
commit, report that eventual remote state and resolve the stale Phase 1 `Unblock` in the final summary; that handoff
entry is historical as of capture time and must not be amended or updated via a third commit.
