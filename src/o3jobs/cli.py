"""Terminal interface for o3jobs."""

import argparse
import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
from datetime import datetime

from . import context, store


def text(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("expected nonempty text")
    return value


def parser():
    p = argparse.ArgumentParser(
        prog="o3jobs",
        description="Track background jobs across agent sessions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Local command: o3jobs run "Unit tests" --eta 5m -- python -m unittest
Manual reports:
  o3jobs start "Audit catalog" --eta 1h       # prints a job ID
  o3jobs update ID --note "Checking results"
  o3jobs finish ID --result "Audit passed"
Find jobs: o3jobs list   |   o3jobs list --all --json   |   o3jobs show ID
Dashboard: o3jobs serve
Use o3jobs COMMAND --help for options.""",
    )
    commands = p.add_subparsers(dest="cmd", required=True)
    for name, desc in [
        ("start", "Register work; print its ID."),
        ("run", "Track a local command through exit."),
    ]:
        sub = commands.add_parser(
            name,
            help=desc,
            description=desc,
            epilog=(
                'Example: o3jobs run "Audit" --eta 5m -- python audit.py'
                if name == "run"
                else 'Example: o3jobs start "Site review" --steps "Collect,Review,Publish" --eta 1h'
            ),
        )
        sub.add_argument(
            "title",
            type=text,
            help="Outcome in about 3–7 words, e.g. Verify the import on alpha",
        )
        for field, note in {
            "client": "Client label",
            "project": "Project label",
            "agent": "Agent tool",
            "session_id": "Originating chat ID",
            "session_name": "Chat title fallback",
            "goal": "What the job will deliver",
            "ref": "Remote job ID or reference",
        }.items():
            sub.add_argument("--" + field.replace("_", "-"), type=text, help=note)
        sub.add_argument("--eta", help="Estimated time from now, e.g. 90m or 2h")
        sub.add_argument("--total", type=int, help="Number of items to process")
        sub.add_argument(
            "--steps",
            help="Comma-separated phases, about 1–3 words each, e.g. Test,Migrate,Deploy,Verify import. Can accompany --total.",
        )
        sub.add_argument("--unit", type=text, help="Unit of --total, e.g. files")
        if name == "start":
            sub.add_argument("--pid", type=int, help="Local process to check on reads")
    sub = commands.add_parser(
        "update",
        help="Record a change or checkpoint.",
        epilog='Example: o3jobs update ID --count 400 --note "First batch saved" --eta 70m',
    )
    sub.add_argument("id")
    sub.add_argument(
        "--note",
        type=text,
        help="One short update on progress or a blocker. Use --step alone when sufficient; keep detailed evidence in the session.",
    )
    sub.add_argument(
        "--count", type=int, help="Absolute number completed, between zero and total"
    )
    sub.add_argument(
        "--steps",
        help="Set or replace the full comma-separated plan. If removing the current step, also give --step.",
    )
    sub.add_argument("--step", type=text, help="Current step in the job’s plan")
    sub.add_argument("--eta", help="New time remaining from this report, e.g. 20m")
    sub.add_argument("--state", choices=["running", "waiting", "unverified"])
    sub = commands.add_parser(
        "finish",
        help="Record the final outcome.",
        epilog='Example: o3jobs finish ID --result "Workbook audited"',
    )
    sub.add_argument("id")
    sub.add_argument(
        "--result",
        required=True,
        type=text,
        help="What was delivered or why work ended",
    )
    sub.add_argument("--outcome", choices=store.CLOSED, default="completed")
    sub = commands.add_parser(
        "list",
        help="Show outstanding jobs in the current project.",
        epilog="Example: o3jobs list --all --json",
    )
    grp = sub.add_mutually_exclusive_group()
    grp.add_argument("--all", action="store_true", help="All projects and clients")
    grp.add_argument(
        "--project",
        type=text,
        help="Named project across clients unless --client is supplied",
    )
    sub.add_argument(
        "--client",
        type=text,
        help="Named client, across projects unless --project is supplied",
    )
    sub.add_argument(
        "--json",
        action="store_true",
        help="Return a JSON array, including [] for no matches",
    )
    sub = commands.add_parser(
        "show",
        help="Show a job and its event history.",
        epilog="Example: o3jobs show ID --json",
    )
    sub.add_argument("id")
    sub.add_argument("--json", action="store_true")
    sub = commands.add_parser("serve", help="Open a read-only dashboard on localhost.")
    sub.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port (default 8765; use 0 for any free port)",
    )
    return p


def local(timestamp):
    return datetime.fromisoformat(timestamp).astimezone().strftime("%b %d %H:%M")


def summary(job):
    state = job.get("status") or job["state"]
    owner = " / ".join(value for value in (job["client"], job["project"]) if value)
    fields = [job["id"], owner, job["title"], state]
    progress = job["progress"]
    if progress["total"]:
        fields.append(
            f"{progress['count']}/{progress['total']} {progress['unit'] or 'items'}"
        )
    if progress["step"]:
        fields.append(progress["step"])
    if progress["note"]:
        fields.append(progress["note"])
    if job["eta_at"] and not job["finished_at"]:
        fields.append("ETA " + local(job["eta_at"]))
    if job.get("status_reason"):
        fields.append(job["status_reason"])
    if job["result"]:
        fields.append(job["result"])
    return " · ".join(fields)


def wrap(command, job, actor):
    process = None
    terminated = False
    own_group = os.name == "posix" and not sys.stdin.isatty()

    def forward_term(signum, frame):
        nonlocal terminated
        terminated = True
        if process is not None and process.returncode is None:
            try:
                if own_group:
                    os.killpg(process.pid, signum)
                else:
                    os.kill(process.pid, signum)
            except ProcessLookupError:
                pass

    previous = signal.signal(signal.SIGTERM, forward_term)
    print(f"o3jobs: {job['id']}", file=sys.stderr, flush=True)
    try:
        process = subprocess.Popen(command, start_new_session=own_group)
        if terminated:
            forward_term(signal.SIGTERM, None)
        try:
            code = process.wait()
        except KeyboardInterrupt:
            if own_group:
                forward_term(signal.SIGINT, None)
            try:
                code = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                forward_term(signal.SIGTERM, None)
                code = process.wait()
    except OSError as exc:
        code = 127 if isinstance(exc, FileNotFoundError) else 126
        message = f"Could not launch {command[0]}: {exc}"
        print(message, file=sys.stderr)
    else:
        message = f"Command exited with status {code}."
    if terminated or code in (-signal.SIGINT, -signal.SIGTERM, 130):
        outcome = "cancelled"
        if terminated:
            message = f"Termination requested. Child exited with status {code}."
    else:
        outcome = "completed" if code == 0 else "failed"
    try:
        store.report(
            job["id"],
            {
                "outcome": outcome,
                "result": message,
                "exit_code": code if code >= 0 else 128 - code,
            },
            actor,
            finish=True,
        )
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(
            f"o3jobs: could not record exit. {exc} Inspect o3jobs show {job['id']}.",
            file=sys.stderr,
        )
    finally:
        signal.signal(signal.SIGTERM, previous)
    return code if code >= 0 else 128 - code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if argv[:1] == ["run"] and "--" in argv:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1 :]
    cli = parser()
    if (
        argv[:1] == ["run"]
        and not command
        and not any(flag in argv for flag in ("-h", "--help"))
    ):
        cli.error(
            'run needs a command after --. Example: o3jobs run "Tests" -- python -m unittest'
        )
    args = cli.parse_args(argv)
    try:
        if args.cmd == "serve":
            from .dashboard import serve

            serve(args.port)
        elif args.cmd in ("start", "run"):
            if args.cmd == "run":
                args.pid = os.getpid()
            job = store.start(args, context.attribution(args))
            if not job["session_id"]:
                print(
                    f"Saved {job['id']} under {job['project'] or job['client']}. Session unknown. Find it with o3jobs show {job['id']}.",
                    file=sys.stderr,
                )
            if args.cmd == "run":
                return wrap(command, job, context.identity(args))
            print(job["id"])
        elif args.cmd in ("finish", "update"):
            changes = {
                k: v
                for k, v in vars(args).items()
                if k not in ("cmd", "id") and v is not None
            }
            job, repeated = store.report(
                args.id, changes, context.identity(args), finish=args.cmd == "finish"
            )
            print(("Already closed · " if repeated else "") + summary(job))
        else:
            if args.cmd == "show":
                jobs = store.read(args.id)
            else:
                if args.all and args.client:
                    cli.error("choose --all or --client")
                client, project = args.client, args.project
                if not (args.all or client or project):
                    root_client, root_project = context.location()
                    client = os.getenv("O3JOBS_CLIENT") or root_client
                    project = os.getenv("O3JOBS_PROJECT") or root_project
                jobs = store.read(client=client, project=project)
                if not args.json:
                    scope = (
                        " / ".join(part for part in (client, project) if part)
                        or "All projects"
                    )
                    print(f"{scope} · {len(jobs)} outstanding")
                    if not jobs and client and project:
                        print(
                            f"For client-wide work, use o3jobs list --client {shlex.quote(client)}."
                        )
            context.display_titles(jobs)
            if args.json:
                print(
                    json.dumps(
                        jobs[0] if args.cmd == "show" else jobs, ensure_ascii=False
                    )
                )
            else:
                for job in jobs:
                    print(summary(job))
                if args.cmd == "show":
                    job = jobs[0]
                    for field in (
                        "goal",
                        "client",
                        "agent",
                        "session_id",
                        "session_name",
                        "reference",
                        "started_at",
                        "last_checked_at",
                    ):
                        if job[field]:
                            print(f"{field}: {job[field]}")
                    for event in job["events"]:
                        parts = [
                            f"{k}={v}"
                            for k, v in event.items()
                            if k not in ("at", "kind", "actor", "progress")
                        ]
                        print(local(event["at"]), event["kind"], *parts)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"o3jobs: {exc}", file=sys.stderr)
        if isinstance(exc, sqlite3.OperationalError):
            print(
                "Check O3JOBS_DB and database access. If busy, retry after the other writer finishes.",
                file=sys.stderr,
            )
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
