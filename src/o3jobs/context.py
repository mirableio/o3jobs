"""Resolve project and session attribution without guessing a chat from its directory."""

import json
import os
import subprocess
import time
import tomllib
from pathlib import Path


def location():
    cwd = Path.cwd()
    config = Path(
        os.getenv("O3JOBS_CONFIG", "~/.config/o3jobs/config.toml")
    ).expanduser()
    settings = {}
    roots = []
    if config.is_file():
        with config.open("rb") as stream:
            settings = tomllib.load(stream)
        entries = settings.get("roots", [])
        if not isinstance(entries, list):
            raise ValueError(f"{config}: define mappings with [[roots]].")
        for entry in entries:
            if not (
                isinstance(entry, dict)
                and isinstance(entry.get("path"), str)
                and entry["path"].strip()
            ):
                raise ValueError(f"{config}: each [[roots]] entry needs a path.")
            for field in ("client", "project"):
                if field in entry and not isinstance(entry[field], str):
                    raise ValueError(f"{config}: {field} must be a display name.")
            root = Path(entry["path"]).expanduser().resolve()
            if cwd.is_relative_to(root):
                roots.append((root, entry))
    match = max(roots, key=lambda pair: len(pair[0].parts))[1] if roots else {}
    if "workspace_root" in settings:
        workspace = settings["workspace_root"]
        if not isinstance(workspace, str) or not workspace.strip():
            raise ValueError(f"{config}: workspace_root must be a directory path.")
        root = Path(workspace).expanduser().resolve()
        if cwd.is_relative_to(root):
            parts = cwd.relative_to(root).parts
            client = parts[0] if parts else None
            project = parts[1] if len(parts) > 1 else None
            return match.get("client", client), match.get("project", project)
    repo = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    return match.get("client"), match.get("project") or repo.name or str(repo)


def identity(args):
    def get(key):
        return getattr(args, key, None) or os.getenv("O3JOBS_" + key.upper())

    agent, session = get("agent"), get("session_id")
    claude = os.getenv("CLAUDE_CODE_SESSION_ID")
    codex = {v for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID") if (v := os.getenv(k))}
    if not agent:
        if claude and not codex:
            agent = "claude"
        elif codex and not claude:
            agent = "codex"
    if not session:
        if agent == "claude":
            session = claude
        elif agent == "codex" and len(codex) == 1:
            session = next(iter(codex))
    return {"agent": agent, "session_id": session, "session_name": get("session_name")}


def attribution(args):
    client, project = location()
    project = args.project or os.getenv("O3JOBS_PROJECT") or project
    client = args.client or os.getenv("O3JOBS_CLIENT") or client
    if not (client or project):
        raise ValueError(
            "Cannot infer a client or project here. No job started. "
            "Run from a client or project folder, or supply --client or --project."
        )
    return dict(
        client=client,
        project=project,
        **identity(args),
    )


_title_cache = {}


def display_titles(jobs):
    """Batch optional title lookup per provider. Never use a title to identify a job."""
    agents = {j["agent"] for j in jobs if j["session_id"]} & {"claude", "codex"}
    for agent in agents:
        stamp, titles = _title_cache.get(agent, (-1e9, {}))
        if time.monotonic() - stamp >= 60:
            try:
                result = subprocess.run(
                    ["ml3session", agent, "list", "--json", "--limit", "10000"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=True,
                )
                titles = {
                    row["session"]: row["title"]
                    for line in result.stdout.splitlines()
                    if (row := json.loads(line)).get("title")
                }
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                pass
            _title_cache[agent] = time.monotonic(), titles
        for job in jobs:
            if job["agent"] == agent:
                job["session_name"] = (
                    titles.get(job["session_id"]) or job["session_name"]
                )
