#!/usr/bin/env python3
"""Sync one entity's Markdown export to its Gemini Notebook (NotebookLM).

Host-side companion to ``scripts/backup.sh``: requires an **ENTITY_ID**, looks
up that entity's registered ``notebook_uid`` and saved export range
(``EntityNotebookExport``), exports that entity's records with ``manage.py
export_markdown --entity-id <id>``, uploads the document as a new source
through the official Gemini Notebook API, and waits until Google reports the
source ``ACTIVE``. The first upload (or ``--full``) is a full **BASE**; later
uploads are change-time **DELTAs** for rows whose ``created_at``/``updated_at``
fall after the saved ``exported_through`` watermark. The new range is recorded
on the entity with ``manage.py entity_notebook_mark_exported`` only after
``ACTIVE``.

Old BASE/DELTA sources are kept intentionally: the official API has no delete
endpoint yet (deletion is on Google's roadmap). A new BASE logs the superseded
old chain for manual deletion in the NotebookLM UI. ``delete_source`` in
``notebooklm_client.py`` is the single place to wire the real ``DELETE`` call
in when Google ships it.

Runs on the Docker host (like the rclone upload in ``backup.sh``), never in
the app container. OAuth credentials come from the same ``FARM_NOTEBOOKLM_*``
environment keys the Django upload view uses: values from the checkout
``.env`` (loaded automatically; real env vars win) or the process environment.
Standard library only — the HTTP/OAuth client is shared with the Django view
from ``apps/app_base/notebooklm_client.py``.

Change detection: the whole-database ``fingerprint`` is the cheap precheck when
a saved range exists; otherwise a DELTA with zero changed rows is skipped
without uploading. Changes outside this entity (other projects, audit rows,
logins) therefore do not trigger an upload. State is written atomically only
after the new source reaches ``ACTIVE`` — except a *pending* marker written
before each upload so a timeout/crash is reconciled by display name on the next
run instead of creating duplicates.

Usage (normally from cron via ``scripts/notebooklm_sync.sh``)::

    ENTITY_ID=7 notebooklm_sync.py [--dry-run] [--force] [--full]
                                   [--list-sources] [--entity-id 7] [--local]

Environment:
    ENTITY_ID                     required farm Entity id to export (also
                                  accepted as ``--entity-id``)
    FARM_NOTEBOOKLM_CLIENT_ID     OAuth desktop client id (required)
    FARM_NOTEBOOKLM_CLIENT_SECRET OAuth desktop client secret (required)
    FARM_NOTEBOOKLM_REFRESH_TOKEN OAuth refresh token (required)
    FARM_NOTEBOOKLM_PROJECT_ID    optional GCP quota project id
    FARM_NOTEBOOKLM_DIR           state/log directory (default
                                  ``~/.farm-notebooklm``)
    FARM_NOTEBOOKLM_STATE_FILE    state JSON override (default
                                  ``$FARM_NOTEBOOKLM_DIR/state-<ENTITY_ID>.json``)
    FARM_NOTEBOOKLM_DISPLAY_PREFIX  source display-name prefix (default
                                  ``Farm database — auto-export``)
    FARM_NOTEBOOKLM_FORCE_AFTER_DAYS  upload a fresh BASE at least this
                                  often (default 7; 0 disables)
    FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS  processing wait budget (default 900)
    FARM_NOTEBOOKLM_HEALTHCHECK_URL  optional healthchecks.io ping URL
                                  (``/fail`` suffix on failure)
    FARM_NOTEBOOKLM_LOCAL         ``1`` = run Django commands with the host
                                  venv instead of ``docker compose exec``
    FARM_APP_DIR                  compose project directory (default: the
                                  repo root containing this script)
    FARM_COMPOSE_CMD              compose command (default ``docker compose``)

Exit codes: 0 ok/skipped, 2 configuration, 3 authentication, 4 upload or
source processing failure, 1 other.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# Make the shared stdlib client importable when this script is run directly
# from a checkout or from cron.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from apps.app_base.notebooklm_client import (  # noqa: E402
    API_BASE,
    MAX_UPLOAD_BYTES,
    MAX_WORDS,
    NOTEBOOK_SCOPE,
    TOKEN_URL,
    UPLOAD_BASE,
    ApiError,
    AuthError,
    ConfigError,
    NotebookLMClient,
    PollTimeout,
    SyncError,
    TokenManager,
    UploadError,
    UrllibTransport,
    build_multipart_body,
    canonical_export_sha256,
    load_env_file,
    notebook_resource,
    token_data_from_env,
    validate_export,
)

DEFAULT_DISPLAY_PREFIX = "Farm database — auto-export"
STATE_VERSION = 1


def parse_fingerprint(text: str) -> dict:
    """Parse ``key=value`` lines from ``manage.py fingerprint``."""
    parsed: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key.strip()] = value.strip()
    return parsed


def parse_target_json(text: str) -> dict:
    """Parse the JSON line printed by ``manage.py entity_notebook_target``."""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    raise ConfigError(
        "entity_notebook_target returned no JSON object; is the app up to date?"
    )


# --------------------------------------------------------------------------- #
# Running Django commands (docker compose on the host, or --local)
# --------------------------------------------------------------------------- #
class _SubprocessMixin:
    app_dir: Path

    def _run_text(self, argv: list[str]) -> tuple[int, str, str]:
        proc = subprocess.run(
            argv,
            cwd=str(self.app_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr

    def _run_bytes(self, argv: list[str]) -> tuple[int, bytes, str]:
        proc = subprocess.run(argv, cwd=str(self.app_dir), capture_output=True)
        return proc.returncode, proc.stdout, proc.stderr.decode(
            "utf-8", errors="replace"
        )


class DockerRunner(_SubprocessMixin):
    """Run Django commands inside the running ``web`` container."""

    CONTAINER_EXPORT = "/tmp/farm-database-notebooklm.md"

    def __init__(self, app_dir: Path, compose_cmd: list[str]) -> None:
        self.app_dir = app_dir
        self._compose = compose_cmd

    def _exec(self, *args: str) -> list[str]:
        return [*self._compose, "exec", "-T", "web", *args]

    def entity_target(self, entity_id: int) -> dict:
        rc, stdout, stderr = self._run_text(
            self._exec(
                "python", "manage.py", "entity_notebook_target",
                "--entity-id", str(entity_id),
            )
        )
        if rc != 0:
            raise ConfigError(
                f"could not resolve entity #{entity_id} (exit {rc}): "
                f"{stderr.strip()[-400:]}"
            )
        return parse_target_json(stdout)

    def fingerprint(self) -> dict:
        rc, stdout, stderr = self._run_text(
            self._exec("python", "manage.py", "fingerprint")
        )
        if rc != 0:
            raise SyncError(
                f"fingerprint failed (exit {rc}): {stderr.strip()[-400:]}"
            )
        parsed = parse_fingerprint(stdout)
        if not parsed.get("db"):
            raise SyncError("fingerprint output had no db= line")
        return parsed

    def export_markdown_bytes(
        self,
        entity_id: int,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> bytes:
        command = [
            "python", "manage.py", "export_markdown",
            "--entity-id", str(entity_id),
            "-o", self.CONTAINER_EXPORT,
        ]
        if since is not None:
            command += ["--since", since.isoformat()]
        if until is not None:
            command += ["--until", until.isoformat()]
        rc, _stdout, stderr = self._run_text(self._exec(*command))
        if rc != 0:
            raise SyncError(
                f"export_markdown failed inside the container (exit {rc}): "
                f"{stderr.strip()[-400:]}"
            )
        try:
            rc, data, stderr = self._run_bytes(
                self._exec("cat", self.CONTAINER_EXPORT)
            )
            if rc != 0:
                raise SyncError(
                    f"reading the export out of the container failed "
                    f"(exit {rc}): {stderr.strip()[-400:]}"
                )
            return data
        finally:
            # Best-effort: the file lives in the container's /tmp.
            self._run_text(self._exec("rm", "-f", self.CONTAINER_EXPORT))

    def mark_exported(
        self,
        entity_id: int,
        *,
        exported_from: datetime | None,
        exported_through: datetime,
        source_name: str = "",
    ) -> None:
        command = [
            "python", "manage.py", "entity_notebook_mark_exported",
            "--entity-id", str(entity_id),
            "--exported-through", exported_through.isoformat(),
            "--source-name", source_name,
        ]
        if exported_from is not None:
            command += ["--exported-from", exported_from.isoformat()]
        rc, _stdout, stderr = self._run_text(self._exec(*command))
        if rc != 0:
            raise SyncError(
                "entity_notebook_mark_exported failed inside the container "
                f"(exit {rc}): {stderr.strip()[-400:]}"
            )


class LocalRunner(_SubprocessMixin):
    """Run Django commands directly (dev checkout, no Docker)."""

    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir

    def _manage(self, *args: str) -> list[str]:
        return [sys.executable, "manage.py", *args]

    def entity_target(self, entity_id: int) -> dict:
        rc, stdout, stderr = self._run_text(
            self._manage(
                "entity_notebook_target", "--entity-id", str(entity_id)
            )
        )
        if rc != 0:
            raise ConfigError(
                f"could not resolve entity #{entity_id} (exit {rc}): "
                f"{stderr.strip()[-400:]}"
            )
        return parse_target_json(stdout)

    def fingerprint(self) -> dict:
        rc, stdout, stderr = self._run_text(self._manage("fingerprint"))
        if rc != 0:
            raise SyncError(f"fingerprint failed (exit {rc}): {stderr.strip()[-400:]}")
        parsed = parse_fingerprint(stdout)
        if not parsed.get("db"):
            raise SyncError("fingerprint output had no db= line")
        return parsed

    def export_markdown_bytes(
        self,
        entity_id: int,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> bytes:
        args = [
            "export_markdown", "--entity-id", str(entity_id), "--stdout"
        ]
        if since is not None:
            args += ["--since", since.isoformat()]
        if until is not None:
            args += ["--until", until.isoformat()]
        rc, stdout, stderr = self._run_text(self._manage(*args))
        if rc != 0:
            raise SyncError(
                f"export_markdown failed (exit {rc}): {stderr.strip()[-400:]}"
            )
        return stdout.encode("utf-8")

    def mark_exported(
        self,
        entity_id: int,
        *,
        exported_from: datetime | None,
        exported_through: datetime,
        source_name: str = "",
    ) -> None:
        args = [
            "entity_notebook_mark_exported",
            "--entity-id", str(entity_id),
            "--exported-through", exported_through.isoformat(),
            "--source-name", source_name,
        ]
        if exported_from is not None:
            args += ["--exported-from", exported_from.isoformat()]
        rc, _stdout, stderr = self._run_text(self._manage(*args))
        if rc != 0:
            raise SyncError(
                "entity_notebook_mark_exported failed "
                f"(exit {rc}): {stderr.strip()[-400:]}"
            )


# --------------------------------------------------------------------------- #
# State file
# --------------------------------------------------------------------------- #
def load_state(path: Path) -> dict:
    if not path.is_file():
        return {"version": STATE_VERSION}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"state file {path} must contain a JSON object")
    data.setdefault("version", STATE_VERSION)
    return data


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def fingerprint_matches(state: dict, fingerprint: dict | None) -> bool:
    if not fingerprint or not fingerprint.get("db"):
        return False
    if not state.get("fingerprint_db"):
        return False
    if fingerprint.get("algo") and state.get("fingerprint_algo"):
        if fingerprint["algo"] != state["fingerprint_algo"]:
            return False
    return fingerprint["db"] == state["fingerprint_db"]


def _parse_iso(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def state_age_days(state: dict, now: datetime) -> float:
    uploaded = _parse_iso(state.get("uploaded_at"))
    if uploaded is None:
        return float("inf")
    return max(0.0, (now - uploaded).total_seconds()) / 86400.0


def _format_range_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


_ROW_COUNT_RE = re.compile(r"^- \*\*Rows in this export:\*\* ([0-9,]+)", re.MULTILINE)


def parse_export_row_count(text: str) -> int:
    """Parse the ``Rows in this export`` header line (None -> 0)."""
    match = _ROW_COUNT_RE.search(text)
    if not match:
        return 0
    return int(match.group(1).replace(",", ""))


def make_display_name(
    prefix: str,
    now: datetime,
    entity_name: str = "",
    entity_id: int | None = None,
    *,
    mode: str = "base",
    exported_from: datetime | None = None,
    exported_through: datetime | None = None,
) -> str:
    if exported_through is not None:
        label = (entity_name or "Entity").strip()
        ident = f" (#{entity_id})" if entity_id is not None else ""
        if mode == "delta":
            return (
                f"{prefix} — {label}{ident} — DELTA — "
                f"{_format_range_time(exported_from)} → "
                f"{_format_range_time(exported_through)}"
            )
        return (
            f"{prefix} — {label}{ident} — BASE — through "
            f"{_format_range_time(exported_through)}"
        )
    stamp = now.strftime("%Y-%m-%d %H:%M")
    if entity_name or entity_id is not None:
        label = (entity_name or "Entity").strip()
        ident = f" (#{entity_id})" if entity_id is not None else ""
        return f"{prefix} — {label}{ident} — {stamp}"
    return f"{prefix} {stamp}"


def auto_sources(sources: list[dict], prefix: str) -> list[dict]:
    return [
        source for source in sources
        if (source.get("displayName") or "").startswith(prefix)
        and source.get("name")
    ]


def warn_stale_auto_sources(sources, prefix, current_name, log) -> list[dict]:
    """List auto-export sources other than *current_name* (without demanding
    deletion).

    In the base+delta model old sources are intentional; superseded chains are
    warned about only when a new base upload replaces them.
    """
    others = [
        source for source in auto_sources(sources, prefix)
        if source.get("name") != current_name
    ]
    return others


def warn_superseded_auto_sources(sources, prefix, current_name, log) -> list[dict]:
    superseded = warn_stale_auto_sources(sources, prefix, current_name, log)
    if superseded:
        names = ", ".join(
            f"{s.get('displayName')} ({s.get('name')})" for s in superseded
        )
        log(
            f"ACTION REQUIRED: this new BASE supersedes {len(superseded)} "
            f"older auto-export source(s); delete the old chain in the "
            f"NotebookLM UI: {names}"
        )
    return superseded


def promote_source(state, source, fingerprint, export_info, now) -> dict:
    """Record *source* as current; the old current becomes the deletion todo."""
    name = source.get("name")
    previous = state.get("previous_source_name")
    old_current = state.get("current_source_name")
    if old_current and old_current != name:
        previous = old_current
    if previous == name:
        previous = None
    state.update(
        {
            "version": STATE_VERSION,
            "current_source_name": name,
            "current_display_name": source.get("displayName"),
            "previous_source_name": previous,
            "uploaded_at": now.astimezone(timezone.utc).isoformat(
                timespec="seconds"
            ),
            "pending": None,
        }
    )
    if fingerprint:
        state["fingerprint_algo"] = fingerprint.get("algo")
        state["fingerprint_db"] = fingerprint.get("db")
        state["fingerprint_media"] = fingerprint.get("media")
    if export_info:
        state["export_bytes"] = export_info.get("bytes")
        state["export_words"] = export_info.get("words")
        state["export_sha256"] = export_info.get("sha256")
        if "exported_from" in export_info:
            state["exported_from"] = export_info.get("exported_from")
        if "exported_through" in export_info:
            state["exported_through"] = export_info.get("exported_through")
    return state


def ping_healthcheck(url: str | None, suffix: str, log) -> None:
    if not url:
        return
    try:
        urllib.request.urlopen(url.rstrip("/") + suffix, timeout=10).close()
    except Exception as exc:  # noqa: BLE001 - a failed ping must not fail the run
        log(f"warning: healthcheck ping failed: {exc}")


# --------------------------------------------------------------------------- #
# Polling
# --------------------------------------------------------------------------- #
def poll_source(client, source_name, timeout_seconds, sleep, monotonic,
                initial=5.0, maximum=30.0):
    deadline = monotonic() + timeout_seconds
    interval = initial
    while True:
        source = client.get_source(source_name)
        state = source.get("state")
        if state == "ACTIVE":
            return source
        if state == "FAILED":
            error = source.get("error") or {}
            raise UploadError(
                f"source {source_name} failed processing: "
                f"code={error.get('code')} message={error.get('message')}"
            )
        if monotonic() >= deadline:
            raise PollTimeout(
                f"source {source_name} still {state or 'PROCESSING'} after "
                f"{timeout_seconds:.0f}s; the pending marker is retained and "
                "the next run will reconcile it instead of re-uploading"
            )
        sleep(interval)
        interval = min(interval * 2, maximum)


# --------------------------------------------------------------------------- #
# The sync itself
# --------------------------------------------------------------------------- #
@dataclass
class SyncConfig:
    entity_id: int
    state_file: Path
    notebook: str = ""
    entity_name: str = ""
    entity_type: str = ""
    app_dir: Path = field(default_factory=Path.cwd)
    display_prefix: str = DEFAULT_DISPLAY_PREFIX
    force_after_days: int = 7
    poll_timeout_seconds: float = 900.0
    healthcheck_url: str | None = None
    force: bool = False
    dry_run: bool = False
    exported_from: datetime | None = None
    exported_through: datetime | None = None
    full: bool = False


def run_sync(config: SyncConfig, client, runner, *, now_fn=None,
             sleep=time.sleep, monotonic=time.monotonic, log=print) -> int:
    """Run one sync. Returns the process exit code for handled failures."""
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    now = now_fn()

    state = load_state(config.state_file)
    if (
        (state.get("notebook") and state["notebook"] != config.notebook)
        or (
            state.get("entity_id") is not None
            and state["entity_id"] != config.entity_id
        )
    ):
        log(
            "note: state file described "
            f"{state.get('notebook') or 'another entity'}; starting fresh "
            f"state for entity #{config.entity_id} in {config.notebook}"
        )
        state = {"version": STATE_VERSION}
    state["notebook"] = config.notebook
    state["entity_id"] = config.entity_id

    # 1. Preflight: token + notebook must work before we export anything.
    try:
        client.get_notebook(config.notebook)
        sources = client.list_sources(config.notebook)
    except ApiError as exc:
        raise AuthError(
            f"preflight against {config.notebook} failed: {exc} "
            "(check FARM_NOTEBOOKLM_CLIENT_ID / _CLIENT_SECRET / "
            "_REFRESH_TOKEN in .env, that the account has signed in to "
            "notebook.google.com once, and that the Google account is a "
            "personal account — Workspace accounts are rejected in preview)"
        ) from exc

    # 2. Reconcile a pending upload from an interrupted earlier run.
    pending = state.get("pending") or {}
    if pending.get("display_name"):
        matches = [
            s for s in sources
            if s.get("displayName") == pending["display_name"] and s.get("name")
        ]
        if matches:
            candidate = matches[0]
            pending_fp = {
                "algo": pending.get("fingerprint_algo"),
                "db": pending.get("fingerprint_db"),
                "media": pending.get("fingerprint_media"),
            }
            if candidate.get("state") == "FAILED":
                log(f"note: pending source {candidate['name']} FAILED; "
                    "clearing the pending marker and uploading fresh")
                state["pending"] = None
                save_state(config.state_file, state)
            else:
                try:
                    active = poll_source(
                        client, candidate["name"],
                        config.poll_timeout_seconds, sleep, monotonic,
                    )
                except PollTimeout:
                    ping_healthcheck(config.healthcheck_url, "/fail", log)
                    return 4
                except UploadError as exc:
                    log(f"note: pending source did not become ACTIVE ({exc}); "
                        "clearing the pending marker and uploading fresh")
                    state["pending"] = None
                    save_state(config.state_file, state)
                else:
                    log(f"adopted pending source {active['name']} "
                        f"({active.get('displayName')}) from the previous run")
                    pending_from = _parse_iso(pending.get("exported_from"))
                    pending_through = _parse_iso(pending.get("exported_through"))
                    if pending_through is not None:
                        try:
                            runner.mark_exported(
                                config.entity_id,
                                exported_from=pending_from,
                                exported_through=pending_through,
                                source_name=active["name"],
                            )
                        except SyncError as exc:
                            log(
                                "ERROR: could not record the adopted pending "
                                f"export range: {exc}"
                            )
                            ping_healthcheck(
                                config.healthcheck_url, "/fail", log
                            )
                            return 4
                        config.exported_from = pending_from
                        config.exported_through = pending_through
                    pending_export = (
                        {
                            "sha256": pending.get("export_sha256"),
                            "bytes": pending.get("export_bytes"),
                            "words": pending.get("export_words"),
                            "exported_from": pending.get("exported_from"),
                            "exported_through": pending.get("exported_through"),
                        }
                        if pending.get("export_sha256")
                        else None
                    )
                    promote_source(
                        state, active, pending_fp, pending_export, now
                    )
                    save_state(config.state_file, state)
        else:
            log("note: pending upload never landed in the notebook; "
                "clearing the pending marker")
            state["pending"] = None
            save_state(config.state_file, state)

    # 3. Change detection via the database fingerprint (fast precheck).
    full_upload = config.full or config.exported_through is None
    try:
        fingerprint = runner.fingerprint()
    except SyncError as exc:
        log(f"warning: fingerprint failed; checking the export directly ({exc})")
        fingerprint = None

    if (
        not config.force
        and not full_upload
        and fingerprint is not None
        and state.get("current_source_name")
        and fingerprint_matches(state, fingerprint)
    ):
        age = state_age_days(state, now)
        if config.force_after_days > 0 and age >= config.force_after_days:
            full_upload = True
            log(
                f"fingerprint unchanged but last upload is {age:.1f} days old "
                f"(>= {config.force_after_days}); uploading a fresh BASE"
            )
        else:
            log("skip: no business change since the current notebook source "
                f"({state.get('current_display_name')})")
            ping_healthcheck(config.healthcheck_url, "", log)
            return 0
    elif config.force:
        log("force: checking the export regardless of fingerprint")
    elif full_upload and state.get("current_source_name"):
        log(
            f"uploading a fresh BASE for entity #{config.entity_id} "
            f"(saved range: through {_format_range_time(config.exported_through)})"
        )
    elif full_upload:
        log(f"first upload (BASE) for entity #{config.entity_id}")
    elif fingerprint is None:
        log("uploading (no fingerprint to compare against)")
    else:
        log(
            "exporting the DELTA since "
            f"{_format_range_time(config.exported_through)}"
        )

    # 4. Export the entity-scoped document (base or change-time delta).
    since = None if full_upload else config.exported_through
    export_until = now_fn()
    data = runner.export_markdown_bytes(
        config.entity_id, since=since, until=export_until
    )
    info = validate_export(data)
    is_delta = since is not None
    rows = parse_export_row_count(data.decode("utf-8", errors="replace"))
    log(
        f"export ready: mode={'DELTA' if is_delta else 'BASE'}, rows={rows:,}, "
        f"{info['bytes']:,} bytes, {info['words']:,} words, "
        f"sha256={info['sha256'][:16]}…"
    )
    if is_delta and rows == 0:
        log(
            "skip: no new changes for entity "
            f"#{config.entity_id} (scoped export unchanged since the current "
            f"notebook source {state.get('current_display_name')})"
        )
        ping_healthcheck(config.healthcheck_url, "", log)
        return 0

    display_name = make_display_name(
        config.display_prefix,
        export_until,
        config.entity_name,
        config.entity_id,
        mode="delta" if is_delta else "base",
        exported_from=since,
        exported_through=export_until,
    )

    if config.dry_run:
        log(
            f"dry-run: would upload {display_name!r} to {config.notebook} "
            f"(current: {state.get('current_source_name')}); nothing sent"
        )
        return 0

    # 5. Pending marker first, so a crash/timeout can be reconciled later.
    state["pending"] = {
        "display_name": display_name,
        "started_at": now_fn().astimezone(timezone.utc).isoformat(
            timespec="seconds"
        ),
        "fingerprint_algo": (fingerprint or {}).get("algo"),
        "fingerprint_db": (fingerprint or {}).get("db"),
        "fingerprint_media": (fingerprint or {}).get("media"),
        "export_sha256": info.get("sha256"),
        "export_bytes": info.get("bytes"),
        "export_words": info.get("words"),
        "exported_from": since.isoformat() if since is not None else None,
        "exported_through": export_until.isoformat(),
        "previous_source_name": state.get("current_source_name"),
    }
    save_state(config.state_file, state)

    # 6. Upload, then wait for ACTIVE. The old sources stay in the notebook.
    try:
        source = client.upload_file(config.notebook, display_name, data)
    except SyncError as exc:
        log(f"ERROR: upload failed: {exc} (pending marker retained for "
            "reconciliation on the next run)")
        ping_healthcheck(config.healthcheck_url, "/fail", log)
        return 4

    try:
        if source.get("state") == "ACTIVE":
            active = source
        else:
            active = poll_source(
                client, source["name"], config.poll_timeout_seconds,
                sleep, monotonic,
            )
    except PollTimeout as exc:
        log(f"ERROR: {exc}")
        ping_healthcheck(config.healthcheck_url, "/fail", log)
        return 4
    except UploadError as exc:
        log(f"ERROR: {exc}; the previous source remains current")
        state["pending"] = None
        save_state(config.state_file, state)
        ping_healthcheck(config.healthcheck_url, "/fail", log)
        return 4

    # Persist the new range only after Google reports the source ACTIVE.
    try:
        runner.mark_exported(
            config.entity_id,
            exported_from=since,
            exported_through=export_until,
            source_name=active["name"],
        )
    except SyncError as exc:
        log(
            "ERROR: source is ACTIVE but recording the export range failed: "
            f"{exc} (pending marker retained for reconciliation)"
        )
        ping_healthcheck(config.healthcheck_url, "/fail", log)
        return 4

    info_with_range = {
        **info,
        "exported_from": since.isoformat() if since is not None else None,
        "exported_through": export_until.isoformat(),
    }
    promote_source(state, active, fingerprint, info_with_range, now_fn())
    state["notebook"] = config.notebook
    state["entity_id"] = config.entity_id
    save_state(config.state_file, state)
    log(
        f"uploaded {active.get('displayName')} ({active['name']}) — ACTIVE; "
        f"range saved through {_format_range_time(export_until)}"
    )

    if not is_delta:
        try:
            warn_superseded_auto_sources(
                client.list_sources(config.notebook), config.display_prefix,
                active["name"], log,
            )
        except SyncError as exc:
            log(f"warning: could not list sources after upload: {exc}")
    ping_healthcheck(config.healthcheck_url, "", log)
    return 0


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def _default_state_file(entity_id: int) -> Path:
    override = os.environ.get("FARM_NOTEBOOKLM_STATE_FILE")
    if override:
        return Path(override)
    base = os.environ.get("FARM_NOTEBOOKLM_DIR")
    directory = Path(base) if base else Path.home() / ".farm-notebooklm"
    return directory / f"state-{entity_id}.json"


def _parse_entity_id(raw) -> int:
    if raw is None or str(raw).strip() == "":
        raise ConfigError(
            "ENTITY_ID is required: set ENTITY_ID=<entity id> (or pass "
            "--entity-id <id>) so the script can read the entity's "
            "notebook_uid from the database"
        )
    try:
        entity_id = int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"ENTITY_ID must be an integer, got {raw!r}") from exc
    if entity_id <= 0:
        raise ConfigError(f"ENTITY_ID must be a positive integer, got {raw!r}")
    return entity_id


def build_config(args: argparse.Namespace) -> tuple[SyncConfig, list[str]]:
    app_dir = Path(
        args.app_dir
        or os.environ.get("FARM_APP_DIR")
        or Path(__file__).resolve().parent.parent
    )
    # Host cron does not inherit the shell env; load the same checkout .env
    # the Django web container/docker compose uses. Real env vars still win.
    load_env_file(app_dir / ".env")

    entity_id = _parse_entity_id(
        args.entity_id
        if args.entity_id is not None
        else os.environ.get("ENTITY_ID")
    )

    if args.local or os.environ.get("FARM_NOTEBOOKLM_LOCAL") == "1":
        compose_cmd: list[str] = []
    else:
        compose_cmd = shlex.split(
            os.environ.get("FARM_COMPOSE_CMD") or "docker compose"
        )

    def _int_env(name: str, default: int) -> int:
        raw = os.environ.get(name)
        if raw is None or raw == "":
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc

    config = SyncConfig(
        entity_id=entity_id,
        state_file=(
            Path(args.state_file)
            if args.state_file
            else _default_state_file(entity_id)
        ),
        app_dir=app_dir,
        display_prefix=args.display_prefix
        or os.environ.get("FARM_NOTEBOOKLM_DISPLAY_PREFIX")
        or DEFAULT_DISPLAY_PREFIX,
        force_after_days=(
            args.force_after_days
            if args.force_after_days is not None
            else _int_env("FARM_NOTEBOOKLM_FORCE_AFTER_DAYS", 7)
        ),
        poll_timeout_seconds=(
            float(args.poll_timeout)
            if args.poll_timeout is not None
            else float(_int_env("FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS", 900))
        ),
        healthcheck_url=os.environ.get("FARM_NOTEBOOKLM_HEALTHCHECK_URL"),
        force=args.force,
        dry_run=args.dry_run,
        full=args.full,
    )
    return config, compose_cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="notebooklm_sync.py",
        description=(
            "Upload one entity's scoped Markdown export to the Gemini "
            "Notebook notebook registered on that entity's notebook_uid: "
            "first run uploads a full BASE, later runs upload change-time "
            "DELTAs from the range saved on the entity."
        ),
    )
    parser.add_argument(
        "--entity-id",
        type=int,
        default=None,
        help="farm Entity id (or env ENTITY_ID); its notebook_uid is used",
    )
    parser.add_argument("--state-file", type=Path, help="state JSON path")
    parser.add_argument("--project-id", help="GCP quota project id (overrides env)")
    parser.add_argument("--app-dir", help="compose project / checkout directory")
    parser.add_argument("--local", action="store_true",
                        help="run manage.py with this interpreter instead of docker compose")
    parser.add_argument("--display-prefix", help="auto-export source display-name prefix")
    parser.add_argument("--force-after-days", type=int,
                        help="upload a fresh BASE at least this often (0 disables)")
    parser.add_argument("--poll-timeout", type=float,
                        help="seconds to wait for a source to become ACTIVE")
    parser.add_argument("--force", action="store_true",
                        help="check the export even if the fingerprint is unchanged")
    parser.add_argument("--full", action="store_true",
                        help="upload a full BASE and reset the saved range")
    parser.add_argument("--dry-run", action="store_true",
                        help="fingerprint + export + validate, but send nothing")
    parser.add_argument("--list-sources", action="store_true",
                        help="list the entity's notebook sources and exit")
    args = parser.parse_args(argv)

    try:
        config, compose_cmd = build_config(args)
        use_local = args.local or os.environ.get("FARM_NOTEBOOKLM_LOCAL") == "1"
        runner = (
            LocalRunner(config.app_dir)
            if use_local
            else DockerRunner(config.app_dir, compose_cmd)
        )
        target = runner.entity_target(config.entity_id)
        config.entity_name = str(target.get("name") or "")
        config.entity_type = str(target.get("entity_type") or "")
        uid = str(target.get("notebook_uid") or "").strip()
        if not uid:
            raise ConfigError(
                f"entity #{config.entity_id} ({config.entity_name or 'unnamed'}) "
                "has no notebook_uid configured; set it in the entity edit "
                "form first"
            )
        config.notebook = notebook_resource(uid)
        try:
            config.exported_from = _parse_iso(target.get("exported_from"))
            config.exported_through = _parse_iso(target.get("exported_through"))
        except ValueError as exc:
            raise ConfigError(
                f"invalid saved export range on entity #{config.entity_id}: {exc}"
            ) from exc

        token_data = token_data_from_env()
        project_id = args.project_id or token_data.get("project_id")
        transport = UrllibTransport()
        client = NotebookLMClient(
            TokenManager(token_data, transport), transport,
            project_id=project_id,
        )

        if args.list_sources:
            client.get_notebook(config.notebook)
            sources = client.list_sources(config.notebook)
            state = load_state(config.state_file)
            current = state.get("current_source_name")
            for source in sources:
                mark = "*" if (
                    source.get("displayName") or ""
                ).startswith(config.display_prefix) else " "
                print(
                    f"{mark} {source.get('name')} state={source.get('state')} "
                    f"created={source.get('createTime')} "
                    f"title={source.get('displayName')}"
                )
            print(
                "( * = auto-export source; BASE + DELTA sources are kept — "
                "delete an old chain after uploading a new BASE )"
            )
            return 0

        return run_sync(config, client, runner)
    except SyncError as exc:
        print(f"notebooklm-sync: {exc}", file=sys.stderr)
        ping_healthcheck(
            os.environ.get("FARM_NOTEBOOKLM_HEALTHCHECK_URL"), "/fail", print
        )
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
