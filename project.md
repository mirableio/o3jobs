# o3jobs

## Why

I want to leave a job running, switch to another project, and come back later knowing what still needs attention. Today that can mean finding the right Claude or Codex chat and asking “is it still running?” Sometimes two background processes turn out to be one job. Sometimes a progress log goes quiet while the work carries on.

I want one row that says **Example client / Catalog · Refresh item descriptions · 400 of 1,000 · around 15:00**. For a deployment, **Example client / Platform · Set up staging · Step 2 of 4, waiting for the environment** is just as useful. If the agent loses track of a job, I want to see when it last checked and which session to go back to.

## What an agent reports

A job is one outcome someone cares about. A worker and the loop watching it share one entry. A delegated review gets its own entry when its result is worth following independently.

Give agents a small CLI with three reporting commands. A short title can serve as the explanation. Add a goal when the title alone leaves the purpose unclear. Give a rough ETA at launch whenever a guess is useful. Revise it as the work progresses.

```sh
o3jobs start "Refresh item descriptions" --total 1000 --unit items --eta 2h
# Example ID printed by start: j-84bc
o3jobs update j-84bc --count 400 --note "First batch saved" --eta 70m
o3jobs finish j-84bc --result "All 1,000 descriptions updated and checked"
```

For work with stages, the agent can name the checkpoints up front. Each update identifies the current stage.

```sh
job=$(o3jobs start "Set up staging" --steps "Submit,Allocate,Build,Verify" --eta 50m)
o3jobs update "$job" --step Allocate --state waiting --note "Provider accepted the request"
o3jobs update "$job" --step Build --state running --note "Environment ready"
o3jobs finish "$job" --outcome failed --result "Image build failed before deployment"
```

- **Start** prints just the new job ID to stdout so a script can capture it. Use the printed ID in later shell calls. The `job=$(...)` form above is handy inside a single shell script. Accept short, unique ID prefixes and reject ambiguous ones before making a change. Use `o3jobs list` to recover outstanding jobs in the current project across sessions. Apply the same client and project resolution used at launch. Show the resolved scope in text mode, including when the list is empty. Use `--all` to search all clients and projects.
- **Update** changes only the fields supplied. Counts are absolute, so reporting the same count twice keeps the total correct. A plain checkpoint note works even when the agent cannot predict the number of steps. A duration such as `--eta 70m` means 70 minutes from this report. Store the resulting finish time and keep earlier estimates in the history.
- **Finish** records the outcome, time, and a short result. Outcomes are completed (default), failed, or cancelled. Any local session can close a job by ID, including with `o3jobs finish ID --outcome cancelled --result "Run abandoned"`. Keep its originating session and record who closed it when known. Report completion when the promised result is ready. If that includes auditing the workbook, the final worker exiting is a checkpoint.

## Learning the CLI and reading status

`o3jobs --help` should fit on one screen. Lead with two examples: wrap a local command with `run`, or report an existing job with `start`, `update`, and `finish`. Show how to look up a job immediately after those examples. Keep optional metadata and advanced flags in each command's own help. For manual reporting, only the title is required at launch. A checkpoint can be as short as `o3jobs update ID --note "Audit started"`.

Each command's help lists required arguments first, then defaults, accepted values and examples. For example, `update --help` explains that a count is absolute, an ETA is relative to this update, and a step must match a name supplied at launch. Invalid input should identify the offending value and show the allowed choices. An ambiguous job ID must leave the database untouched.

Use the same status queries in a terminal or a script:

```sh
o3jobs list --json                          # Outstanding jobs in the current project
o3jobs list --all --json                    # Outstanding jobs across all projects
o3jobs list --project Catalog --json        # Outstanding across sessions for one project
o3jobs show j-84bc --json                   # One job, including a closed job
```

For v1, `list --json` returns one JSON array, including `[]` for no matches. `show --json` returns one object with the same summary fields plus its event history. Include `id`, `status` (running, waiting, unverified, completed, failed or cancelled), `status_reason`, `progress`, `eta_at`, `last_reported_at` and `last_checked_at`. Use UTC timestamps and JSON null for unknown values. Progress includes the latest note and the count, total and unit or the current named step and stage list when supplied. Apply the same freshness rule as the dashboard. Only an actual process check advances its check timestamp.

### What the CLI says back

After a write, confirm what was saved. In text mode, keep the bare ID on stdout for `start`. For `update` and `finish`, print the job ID, resulting state, and the change the caller asked for. For example, `j-84bc · running · 400/1,000 items · ETA 15:10`. An identical repeat of a finish succeeds with “already completed” and the recorded result. A conflicting finish reports the existing outcome and rejects the change.

When a command succeeds with a limitation, say what worked and what the limitation affects. For example, if a job starts without session context, return its ID and send this warning to stderr: “Saved j-84bc under Catalog. Session unknown. Find it with o3jobs show j-84bc.” A status query for an unverified job should explain the evidence, for example “Last reported running 42m ago. ETA passed 12m ago. No later check recorded.” Include that reason in the JSON job record as `status_reason`.

For a rejected request, tell the agent which job or field was involved, why the command failed, whether the write happened, and the smallest useful next step. Examples:

| Situation | Example response |
| --- | --- |
| Unknown checkpoint | “j-17ad was not updated. Step ‘Allocate VM’ is unknown. Current step is Submit. Available steps are Submit, Allocate, Build, Verify.” |
| Ambiguous prefix | “Two jobs match j-84. No job updated. j-84bc is Catalog refresh, j-84ef is Catalog audit. Repeat with the intended ID.” |
| Database busy | “Could not save the update to j-84bc. The database is busy. Retry this update.” Give this advice only after confirming the transaction rolled back. If a write's outcome is uncertain, direct the agent to inspect the record before retrying. |

For reporting and query commands, exit zero on success, including an empty search or a successful lookup of a failed job. On rejection, exit nonzero and write a concise diagnostic to stderr. For v1, support `--json` on `list` and `show`. Keep stdout empty on query errors so callers can rely on the exit status and parse stdout only on success.

Test the reply as well as the database state. Cover a successful update, a saved job with a warning, an ambiguous ID, missing session context, an invalid step, a repeated finish, and a storage error. Assert exit status, stdout, stderr, and whether a write occurred.

Test discoverability before adoption. Give a fresh agent only `o3jobs --help` and an isolated database. Have it register a job, update its ETA, find it from a new shell, read its status as JSON, and close it. Run the help examples against that database in tests so they stay in sync with the parser.

## Where a job belongs

Pass job context once, on `start`. Later updates use the job ID, even when a different session reports the result.

| Start option | Meaning | Environment default |
| --- | --- | --- |
| `--client` | Client name, shared across its projects. Optional for personal work. | `O3JOBS_CLIENT` |
| `--project` | Project name used in the dashboard and filters. | `O3JOBS_PROJECT` |
| `--agent` | Tool that started the job, such as `claude` or `codex`. | `O3JOBS_AGENT` |
| `--session-id` | Stable ID of the originating conversation, scoped to the agent. | `O3JOBS_SESSION_ID` |
| `--session-name` | Human-readable chat title for display and search. Titles may repeat. | `O3JOBS_SESSION_NAME` |

For ordinary use, configure client and project directory roots once. Agents can then omit all five flags. Resolve each field separately. An explicit flag wins, followed by its environment default. For missing client or project values, use the longest matching directory root in the user's config. Within a configured workspace, infer client and project from its first two subdirectories. A client folder supplies enough context to register a job with a blank project. At the workspace root, supply either client or project to register work. Listing widens to the known scope. Outside that workspace, fall back to the enclosing repository or directory name. Leave an unknown client blank.

For automatic attribution, the tested Claude shell supplied `CLAUDE_CODE_SESSION_ID`. In the tested Codex shell, `CODEX_THREAD_ID` and `CODEX_SESSION_ID` both matched the current chat. Use matching launcher context when available. Leave unresolved or conflicting identities unknown. Two chats can share a directory.

Agents can omit the chat title. When a local session listing is available, resolve its current title by agent and exact ID for display. Use the supplied session name as a fallback, then the short session ID. Reporting must also work without a session listing.

A fork or a new worktree can use the job ID directly or find it with `list --project Catalog` or `list --all`. Subsequent reports preserve the originating session.

## What “still running” means

Keep the last **reported state**, **progress update**, and **liveness check** with their own timestamps. Checking a PID can establish that a worker is alive. Advancing from 16 to 17 completed cases establishes progress. Keep the last confirmed count or stage visible even if contact is lost.

An agent can attach a local process reference or a provider job ID at launch. Keep those details in the CLI. For local checks, verify process identity as well as PID to account for PID reuse. A missing worker, unreachable provider, or check that cannot establish identity leaves the outcome **unverified**. An ETA passing means the estimate is overdue. Only an explicit result or a source that knows the job's final outcome can close the entry.

In v1, compute freshness from timestamps whenever the CLI or dashboard displays a job. As an initial default, show **Unverified** after 30 minutes without a report or a successful check if the ETA has passed. For a manual job with no ETA, show the age of the last report. A quiet checkpoint interval alone gives little evidence of a problem. While a future ETA is pending, show the age of the last report. A reported loss of contact marks the row unverified immediately. Keep the previous state and checkpoint available. A fresh report can clear the warning. Silence alone never closes a job.

Include `o3jobs run "Run catalog audit" --eta 10m -- COMMAND` in v1 for local commands whose exit settles the outcome. It registers the job and prints its ID to stderr at launch so an agent can report progress while the command runs. Forward the child's output streams and exit status and record its outcome. Store the wrapper PID and OS process start time. For an outstanding wrapped job, `list`, `show` and the dashboard check that identity when reading status. If the wrapper disappeared or its PID was reused before a final report, show unverified immediately, even with hours left on the ETA. Explain that the child outcome is unknown. A live wrapper confirms presence only. Keep the last progress timestamp separate. Recheck the stored job state before publishing a probe result so a concurrent finish takes precedence. Use manual reporting for a command that submits a remote job. Another agent can use `o3jobs show ID` to inspect its saved reference and report what it finds.

## Dashboard

Show client and project together when both are known. Allow filtering by either. Keep one-click filters, search, and expandable rows for purpose, session, and checkpoint history.

- **Outstanding** includes running, waiting, and unverified jobs of any age. Each row shows counts or the current named step, elapsed time since launch, the estimated finish, and how recently the job was checked or reported. Label launch guesses, revisions, and overdue estimates.
- **History** includes completed, failed, and cancelled jobs, with the outcome visible. Use the finish date in local time. Default to the last seven calendar days including today, with one-click Today and 30 days options. This is a display window. Older jobs remain available by ID.

## How to build it

1. **Build the reporting CLI.** Use the same Python package layout as `ml3session`, with `pyproject.toml`, `src/o3jobs/`, an `argparse` entry point, `uv_build`, and a lockfile. Develop with `uv run o3jobs` and install locally with `uv tool install .`. Start with Python's standard library. Give each command useful `--help` and include the JSON query examples.
2. **Store reports locally.** Use SQLite at `~/.local/share/o3jobs/jobs.sqlite3`, overridable with `O3JOBS_DB`. Give each job a stable ID. Store its latest fields and a dated event history. Write both in one transaction so two agents can report at once without dropping updates. Reject updates to a closed job and make a repeated identical finish harmless. Store timestamps in UTC and display them in local time.
3. **Read the same data in the terminal and browser.** Implement `list`, `show`, and the local `run` wrapper, then `o3jobs serve` on localhost. The dashboard opens on all projects and refreshes while open using the same status calculation as the CLI. Reporting works with the browser closed.
4. **Try it on real work.** Start with one counted batch, one staged remote job, and two simultaneous sessions in the same project. Check that another session can find the right job, revise an ETA, follow a failed or interrupted run, and distinguish a finished worker from a finished deliverable. Then add the short reporting instruction to the relevant agent guides.

Suggested instruction for agents

> Register work you expect to take roughly two minutes or more, or anything you hand off in the background that needs follow-up. Use `o3jobs --help` for examples. Report one job per outcome. Aim for a 3–7 word outcome title and 1–3 words per step. Give a rough finish time if useful. A step change is enough unless a short note explains progress or a blocker. Keep technical evidence in the session. Close the job with the result.
