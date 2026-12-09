# o3jobs

See which background jobs are outstanding across projects and agent chats. Agents report counts, named steps, or a short note. The CLI and local dashboard read the same SQLite records.

## Start using it

From this directory, run `uv tool install --editable .` to put `o3jobs` on your path. For development, use `uv run o3jobs --help`. Requires Python 3.11 or newer. The only runtime dependency is psutil, used to verify a local process by PID and start time.

```sh
o3jobs serve
```

Open the localhost URL it prints. The dashboard refreshes every five seconds, starts on all projects, and shows seven days of history by default. Reporting works with the dashboard closed. [Project brief](project.md)

## Report work

For a local command whose exit finishes the job, use the wrapper. It prints the job ID on stderr and preserves the child output and exit code.

```sh
o3jobs run "Check the catalog" --eta 10m -- python audit.py
```

For a remote job or a multi-stage task, report important changes. In a single shell script:

```sh
job=$(o3jobs start "Refresh catalog" --total 1000 --unit items --eta 2h)
o3jobs update "$job" --count 400 --note "First batch saved" --eta 70m
o3jobs finish "$job" --result "All items checked"
```

In separate tool calls, reuse the printed ID or find it with `o3jobs list`. ETA accepts durations such as `90m` or `1h30m`. To track checkpoints, use `--steps "Submit,Allocate,Build,Verify"` at start and `--step Allocate --state waiting` on update. You can combine `--steps` with `--total` and report counts and steps independently. To add or revise checkpoints later, pass the full list to `update --steps`. The current step carries over if present. Use `--step` to select a replacement. The dashboard shows the next checkpoint in the row and the whole plan when expanded. For failed work use `finish ID --outcome failed --result "Reason"`. Use `--help` on any command for its options.

```sh
o3jobs list                     # Outstanding jobs for the current project
o3jobs list --all --json        # All outstanding jobs, across projects
o3jobs show ID --json           # Status, timestamps, progress, and history
```

An unverified row keeps the last known progress. A missing local wrapper leaves the child outcome unknown. For remote jobs, the agent supplies the evidence. An optional `--ref` stores a provider ID for later investigation. Reading a remote job only reads its reports.

## Identify clients, projects, and sessions

Configure a client/project workspace in `~/.config/o3jobs/config.toml`. Under the workspace root, the first directory names the client and the second names the project, including when the shell runs in a deeper subfolder. At the client level, start or run records the client and leaves the project blank. List shows all outstanding jobs for that client. At the workspace root, list shows all outstanding jobs and start or run needs either --client or --project. Outside the workspace, the enclosing repository or directory supplies the project. Optional `[[roots]]` entries override the layout; the longest matching entry wins.

```toml
workspace_root = "~/Work"

[[roots]]
path = "~/work/example-client"
client = "Example client"
project = "Catalog"
```

Override with `--client`, `--project`, `--agent`, `--session-id`, or `--session-name` on start or run. Each flag also accepts an environment default, for example `O3JOBS_PROJECT` or `O3JOBS_SESSION_ID`. Claude and Codex chats are detected when the shell provides an identifiable session. If installed, ml3session supplies current chat titles. Jobs remain accessible by ID from a fork or a different project.

Default database: `~/.local/share/o3jobs/jobs.sqlite3`. Use `O3JOBS_DB` for an isolated database and `O3JOBS_CONFIG` for another mapping file.

## Verify locally

```sh
uv sync --locked
uv run python -m unittest discover -s tests -v
uv build
```
