"""Atomic job reports and a dated event log in one local SQLite database."""

import json
import os
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psutil

CLOSED = ("completed", "failed", "cancelled")


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def deadline(duration, timestamp):
    match = re.fullmatch(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", duration)
    seconds = (
        sum(
            int(n or 0) * factor
            for n, factor in zip(match.groups(), (86400, 3600, 60, 1))
        )
        if match
        else 0
    )
    if not seconds:
        raise ValueError(
            f"Invalid ETA {duration!r}. Use a positive duration such as 45m or 1h30m."
        )
    try:
        return (
            datetime.fromisoformat(timestamp) + timedelta(seconds=seconds)
        ).isoformat()
    except OverflowError:
        raise ValueError("ETA exceeds the supported date range.") from None


@contextmanager
def database():
    path = Path(
        os.getenv("O3JOBS_DB", "~/.local/share/o3jobs/jobs.sqlite3")
    ).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, job TEXT, data TEXT NOT NULL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS events_job ON events(job,seq)")
        yield db


def find(db, key):
    row = db.execute("SELECT data FROM jobs WHERE id=?", (key,)).fetchone()
    if row:
        return json.loads(row[0])
    if not key.strip():
        raise ValueError("Empty job ID. Use o3jobs list --all to find a job.")
    matches = [
        json.loads(row[0])
        for row in db.execute(
            "SELECT data FROM jobs WHERE substr(id,1,?)=? LIMIT 6", (len(key), key)
        )
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(f"Unknown job {key!r}. Use o3jobs list --all to find its ID.")
    choices = ", ".join(f"{j['id']} ({j['title']})" for j in matches)
    raise ValueError(f"Ambiguous job prefix {key!r}. Use the intended ID: {choices}.")


def save(db, job, event):
    db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), job["id"]))
    db.execute(
        "INSERT INTO events(job,data) VALUES (?,?)", (job["id"], json.dumps(event))
    )


def process_ref(pid):
    try:
        return {"pid": pid, "created": psutil.Process(pid).create_time()}
    except (psutil.Error, ValueError):
        raise ValueError(
            f"Cannot identify PID {pid}. Check the PID or omit --pid."
        ) from None


def parse_steps(value):
    steps = [name.strip() for name in value.split(",")]
    if not all(steps) or len(set(steps)) != len(steps):
        raise ValueError("Use unique, nonempty names in --steps.")
    return steps


def start(args, context):
    timestamp = now()
    steps = parse_steps(args.steps) if args.steps is not None else []
    if args.total is not None and args.total < 1:
        raise ValueError("--total must be positive.")
    if args.unit and args.total is None:
        raise ValueError("--unit needs --total.")
    if not args.title.strip():
        raise ValueError("Give the job a short title.")
    job = dict(
        id="j-" + secrets.token_hex(5),
        title=args.title,
        goal=args.goal,
        **context,
        state="running",
        started_at=timestamp,
        last_reported_at=timestamp,
        last_checked_at=None,
        last_progress_at=None,
        finished_at=None,
        result=None,
        exit_code=None,
        eta_at=deadline(args.eta, timestamp) if args.eta else None,
        eta_revised=False,
        reference=args.ref,
        process=process_ref(args.pid) if args.pid is not None else None,
        progress={
            "count": 0 if args.total else None,
            "total": args.total,
            "unit": args.unit,
            "steps": steps,
            "step": steps[0] if steps else None,
            "note": None,
        },
    )
    with database() as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO jobs VALUES (?,?)", (job["id"], json.dumps(job)))
        save(
            db,
            job,
            {
                "at": timestamp,
                "kind": "start",
                "state": job["state"],
                "eta_at": job["eta_at"],
                "progress": job["progress"],
            },
        )
    return job


def report(key, changes, actor, finish=False):
    with database() as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = find(db, key)
        if job["finished_at"]:
            if (
                finish
                and job["state"] == changes["outcome"]
                and job["result"] == changes["result"]
            ):
                return job, True
            raise ValueError(
                f"{job['id']} already {job['state']}. No change. Use o3jobs show {job['id']}."
            )
        timestamp = now()
        event = dict(
            at=timestamp, kind="finish" if finish else "update", **changes, actor=actor
        )
        if finish:
            job.update(
                state=changes["outcome"],
                finished_at=timestamp,
                result=changes["result"],
                exit_code=changes.get("exit_code"),
            )
        else:
            if not changes:
                raise ValueError(
                    "Nothing to update. Supply --count, --steps, --step, --note, --eta or --state."
                )
            progress = job["progress"]
            if "count" in changes:
                count, total = changes["count"], progress["total"]
                if total is None or not 0 <= count <= total:
                    raise ValueError(
                        f"Job {job['id']} has total {total}; count {count} is invalid. No change."
                    )
            if "steps" in changes:
                plan = parse_steps(changes["steps"])
                active = changes.get("step") or progress["step"] or plan[0]
                if active not in plan:
                    raise ValueError(
                        f"{active!r} is absent from the revised plan. Supply --step with a name from the new list. No change."
                    )
                progress.update(steps=plan, step=active)
                event.update(steps=plan, step=active)
            if "step" in changes and changes["step"] not in progress["steps"]:
                raise ValueError(
                    f"Unknown step {changes['step']!r} for {job['id']}. "
                    f"Available steps: {', '.join(progress['steps']) or '(none)'}. No change."
                )
            for field in ("count", "step", "note"):
                if field in changes:
                    progress[field] = changes[field]
                    job["last_progress_at"] = timestamp
            previous = job["state"]
            if changes.get("state") == "unverified" and previous != "unverified":
                job["state_before_unverified"] = previous
            if "state" in changes:
                job["state"] = changes["state"]
            elif previous == "unverified" and any(
                k in changes for k in ("count", "step", "note")
            ):
                job["state"] = job.get("state_before_unverified", "running")
            if job["state"] != "unverified":
                job.pop("state_before_unverified", None)
            if "eta" in changes:
                job["eta_revised"] = job["eta_at"] is not None
                job["eta_at"] = event["eta_at"] = deadline(changes["eta"], timestamp)
        job["last_reported_at"] = timestamp
        save(db, job, event)
        return job, False


def status(db, job):
    reason = None
    state = job["state"]
    if job["process"] and not job["finished_at"]:
        ref = job["process"]
        try:
            process = psutil.Process(ref["pid"])
            alive = (
                process.create_time() == ref["created"]
                and process.status() != psutil.STATUS_ZOMBIE
            )
        except psutil.Error:
            alive = False
        job["last_checked_at"] = now()
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), job["id"]))
        if not alive:
            state, reason = (
                "unverified",
                "Tracked process missing or cannot be verified. Final outcome unknown.",
            )
    elif not job["finished_at"] and job["eta_at"] and job["eta_at"] < now():
        age = datetime.now(UTC) - datetime.fromisoformat(job["last_reported_at"])
        if age >= timedelta(minutes=30):
            state, reason = (
                "unverified",
                f"ETA passed. Last report {int(age.total_seconds() // 60)}m ago.",
            )
    if state == "unverified" and not reason:
        reason = job["progress"]["note"] or "Agent reported loss of contact."
    job["status"], job["status_reason"] = state, reason
    del job["state"]
    return job


def read(key=None, *, client=None, project=None, since=None):
    """Hold a short snapshot through probes so a committed finish always takes precedence."""
    with database() as db, db:
        db.execute("BEGIN IMMEDIATE")
        if key is not None:
            jobs = [find(db, key)]
        else:
            conditions = ["json_extract(data, '$.finished_at') IS NULL"]
            values = []
            if since is not None:
                conditions[0] = (
                    "("
                    + conditions[0]
                    + " OR json_extract(data, '$.finished_at') >= ?)"
                )
                values.append(since)
            for field, value in (("client", client), ("project", project)):
                if value is not None:
                    conditions.append(f"json_extract(data, '$.{field}') = ?")
                    values.append(value)
            sql = (
                "SELECT data FROM jobs WHERE "
                + " AND ".join(conditions)
                + " ORDER BY rowid DESC"
            )
            jobs = [json.loads(row[0]) for row in db.execute(sql, values)]
        for job in jobs:
            status(db, job)
            if key is not None or since is not None:
                job["events"] = [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT data FROM events WHERE job=? ORDER BY seq", (job["id"],)
                    )
                ]
        return jobs
