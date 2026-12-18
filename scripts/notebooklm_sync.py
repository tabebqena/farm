#!/usr/bin/env python3
"""Sync the farm Markdown export to a Gemini Notebook (NotebookLM) notebook.

Host-side nightly companion to ``scripts/backup.sh``: generates the same
single-file Markdown database export the admin download serves
(``manage.py export_markdown``), uploads it as a new source to one notebook
through the official Gemini Notebook API, and waits until Google reports the
source ``ACTIVE``. The previous source is *not* deleted automatically: the
official API (Public Preview) has no delete endpoint yet — deletion is on
Google's roadmap — so each successful run logs an explicit "delete the
previous source in the NotebookLM UI" instruction and warns while stale
auto-export sources accumulate. ``delete_source`` below is the single place
to wire the real ``DELETE`` call in when Google ships it.

Runs on the Docker host (like the rclone upload in ``backup.sh``), never in
the app container: the OAuth refresh token lives on the host at
``~/.config/farm/notebooklm-token.json`` (mode 600, outside the repo).
Standard library only — token refresh and the multipart upload are plain
``urllib`` calls, so nothing needs pip-installing on the host.

Change detection reuses ``manage.py fingerprint`` (the same logical hash
``backup.sh`` skips on): an unchanged business database uploads nothing.
Hashing the ``.md`` file instead would never match, because the export
header embeds a ``Generated:`` timestamp. State (current source, pending
upload, fingerprint of the last successful upload) lives in a JSON file on
the host, written atomically and only after a source reaches ``ACTIVE`` —
with one exception: a *pending* marker is written before each upload so a
timeout or crash mid-upload is reconciled (by display name) on the next run
instead of blindly creating a duplicate.

Usage (normally from cron via ``scripts/notebooklm_sync.sh``)::

    notebooklm_sync.py [--dry-run] [--force] [--list-sources]
                       [--notebook notebooks/<id>] [--local]

Environment:
    FARM_NOTEBOOKLM_NOTEBOOK     required notebook resource name
                                 (``notebooks/<uuid>``)
    FARM_NOTEBOOKLM_TOKEN_FILE   OAuth token JSON (default
                                 ``~/.config/farm/notebooklm-token.json``)
    FARM_NOTEBOOKLM_PROJECT_ID   quota project id (default: the token
                                 file's ``project_id``)
    FARM_NOTEBOOKLM_STATE_FILE   state JSON (default
                                 ``$FARM_NOTEBOOKLM_DIR/state.json`` or
                                 ``~/.farm-notebooklm/state.json``)
    FARM_NOTEBOOKLM_DIR          state/log directory (default
                                 ``~/.farm-notebooklm``)
    FARM_NOTEBOOKLM_DISPLAY_PREFIX  source display-name prefix (default
                                 ``Farm database — auto-export``)
    FARM_NOTEBOOKLM_FORCE_AFTER_DAYS  re-upload at least this often even
                                 when unchanged (default 7; 0 disables)
    FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS  processing wait budget
                                 (default 900)
    FARM_NOTEBOOKLM_HEALTHCHECK_URL  optional healthchecks.io ping URL
                                 (``/fail`` suffix on failure)
    FARM_NOTEBOOKLM_LOCAL        ``1`` = run Django commands with the host
                                 venv instead of ``docker compose exec``
    FARM_APP_DIR                 compose project directory (default: the
                                 repo root containing this script)
    FARM_COMPOSE_CMD             compose command (default
                                 ``docker compose``)

One-time setup (GCP project, consent screen, client, token) is documented
in ``docs/guides/NOTEBOOKLM_SYNC.md``. The token itself is minted by
``scripts/notebooklm_auth.py``.

Exit codes: 0 ok/skipped, 2 configuration, 3 authentication, 4 upload or
source processing failure, 1 other.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://notebook.googleapis.com/v1"
UPLOAD_BASE = "https://notebook.googleapis.com/upload/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
NOTEBOOK_SCOPE = "https://www.googleapis.com/auth/notebook"

#: Official per-source limits for uploaded files (rate-limits doc).
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_WORDS = 500_000

DEFAULT_DISPLAY_PREFIX = "Farm database — auto-export"
STATE_VERSION = 1


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class SyncError(Exception):
    """A sync step failed; the message is shown to the operator."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class ConfigError(SyncError):
    def __init__(self, message: str) -> None:
        super().__init__(message, exit_code=2)


class AuthError(SyncError):
    def __init__(self, message: str) -> None:
        super().__init__(message, exit_code=3)


class UploadError(SyncError):
    """The upload request failed, or the source failed processing."""

    def __init__(self, message: str) -> None:
        super().__init__(message, exit_code=4)


class PollTimeout(UploadError):
    """The source is still PROCESSING; the pending marker is retained."""


class ApiError(SyncError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"NotebookLM API HTTP {status}: {detail}", exit_code=4)
        self.status = status
        self.detail = detail


def _snippet(body: bytes, limit: int = 400) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


# --------------------------------------------------------------------------- #
# HTTP transport (injectable for tests)
# --------------------------------------------------------------------------- #
class UrllibTransport:
    """Default transport: one ``urllib`` request, errors returned as data."""

    def request(
        self,
        method: str,
        url: str,
        headers: dict | None = None,
        body: bytes | None = None,
        timeout: float = 120,
    ) -> tuple[int, dict, bytes]:
        request = urllib.request.Request(
            url, data=body, headers=headers or {}, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return (
                    response.status,
                    {k.lower(): v for k, v in response.headers.items()},
                    response.read(),
                )
        except urllib.error.HTTPError as exc:
            return (
                exc.code,
                {k.lower(): v for k, v in (exc.headers or {}).items()},
                exc.read(),
            )
        except urllib.error.URLError as exc:
            raise SyncError(f"network error calling {url}: {exc.reason}") from exc


# --------------------------------------------------------------------------- #
# OAuth token handling
# --------------------------------------------------------------------------- #
def load_token_file(path: Path) -> dict:
    """Load and normalize the host token file.

    Canonical shape (written by ``scripts/notebooklm_auth.py``)::

        {"client_id": ..., "client_secret": ..., "refresh_token": ...,
         "project_id": ...}

    A raw Google ``client_secret.json`` (with the credentials nested under
    ``installed``/``web``) plus a ``refresh_token`` key is also accepted.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(
            f"token file not found: {path} (mint one with "
            "scripts/notebooklm_auth.py; see docs/guides/NOTEBOOKLM_SYNC.md)"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read token file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"token file {path} must contain a JSON object")

    nested = data.get("installed") or data.get("web") or {}
    normalized = {
        "client_id": data.get("client_id") or nested.get("client_id"),
        "client_secret": data.get("client_secret") or nested.get("client_secret"),
        "refresh_token": data.get("refresh_token"),
        "project_id": data.get("project_id") or nested.get("project_id"),
    }
    missing = [key for key in ("client_id", "client_secret", "refresh_token")
               if not normalized[key]]
    if missing:
        raise ConfigError(
            f"token file {path} is missing: {', '.join(missing)} "
            "(re-run scripts/notebooklm_auth.py)"
        )
    return normalized


class TokenManager:
    """Holds a refresh token and mints short-lived access tokens."""

    def __init__(self, token_data: dict, transport, clock=time.time) -> None:
        self._data = token_data
        self._transport = transport
        self._clock = clock
        self._access_token: str | None = None
        self._expires_at = 0.0

    def get_access_token(self, force_refresh: bool = False) -> str:
        if (
            not force_refresh
            and self._access_token
            and self._expires_at > self._clock() + 60
        ):
            return self._access_token

        body = urllib.parse.urlencode(
            {
                "client_id": self._data["client_id"],
                "client_secret": self._data["client_secret"],
                "refresh_token": self._data["refresh_token"],
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        status, _headers, payload = self._transport.request(
            "POST",
            TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=body,
        )
        try:
            parsed = json.loads(payload.decode("utf-8", errors="replace"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = {}
        if status != 200 or not parsed.get("access_token"):
            detail = _snippet(payload)
            if "invalid_grant" in detail:
                raise AuthError(
                    "OAuth refresh token rejected (invalid_grant). Usual "
                    "causes: the consent app is still in 'Testing' publishing "
                    "status (refresh tokens then expire after 7 days), the "
                    "grant was revoked, or the account password changed. "
                    "Remedy: publish the app in Google Auth Platform, then "
                    "re-mint the token with scripts/notebooklm_auth.py. "
                    f"Token endpoint said: {detail}"
                )
            raise AuthError(
                f"token refresh failed (HTTP {status}): {detail}"
            )
        self._access_token = parsed["access_token"]
        self._expires_at = self._clock() + float(parsed.get("expires_in", 3600))
        return self._access_token


# --------------------------------------------------------------------------- #
# Gemini Notebook API client
# --------------------------------------------------------------------------- #
def build_multipart_body(display_name: str, data: bytes, boundary: str) -> bytes:
    """Build the ``multipart/related`` UploadSource request body."""
    meta = json.dumps({"source": {"displayName": display_name}}).encode("utf-8")
    head = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + meta + b"\r\n"
    tail = (
        f"\r\n--{boundary}\r\n"
        "Content-Type: text/markdown\r\n\r\n"
    ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + tail


class NotebookLMClient:
    """Thin client for the subset of the Notebook API the sync uses."""

    def __init__(self, token_manager: TokenManager, transport,
                 project_id: str | None = None) -> None:
        self._tokens = token_manager
        self._transport = transport
        self._project_id = project_id

    # -- low level -------------------------------------------------------- #
    def _request(self, method, url, headers=None, body=None):
        """One API call; a 401 forces one token refresh and one retry."""
        last: tuple[int, dict, bytes] | None = None
        for attempt in range(2):
            request_headers = dict(headers or {})
            request_headers["Authorization"] = (
                f"Bearer {self._tokens.get_access_token(force_refresh=attempt == 1)}"
            )
            if self._project_id:
                request_headers["x-goog-user-project"] = self._project_id
            last = self._transport.request(
                method, url, headers=request_headers, body=body
            )
            if last[0] != 401 or attempt == 1:
                return last
        assert last is not None  # pragma: no cover - loop always returns
        return last  # pragma: no cover

    def _request_json(self, method, url, json_body=None, extra_headers=None):
        body = None
        headers = dict(extra_headers or {})
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, _resp_headers, payload = self._request(method, url, headers, body)
        if status >= 400:
            raise ApiError(status, _snippet(payload))
        if not payload.strip():
            return {}
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SyncError(
                f"unparseable JSON from {method} {url}: {exc}", exit_code=4
            ) from exc
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    # -- notebooks & sources ---------------------------------------------- #
    def get_notebook(self, notebook: str) -> dict:
        return self._request_json("GET", f"{API_BASE}/{notebook}")

    def list_sources(self, notebook: str) -> list[dict]:
        sources: list[dict] = []
        page_token: str | None = None
        for _page in range(100):  # hard cap: 100 pages x 100 = 10k sources
            params = {"pageSize": 100}
            if page_token:
                params["pageToken"] = page_token
            url = f"{API_BASE}/{notebook}/sources?" + urllib.parse.urlencode(params)
            page = self._request_json("GET", url)
            sources.extend(page.get("sources") or [])
            page_token = page.get("nextPageToken") or None
            if not page_token:
                break
        return sources

    def get_source(self, source_name: str) -> dict:
        return self._request_json("GET", f"{API_BASE}/{source_name}")

    def upload_file(self, notebook: str, display_name: str, data: bytes) -> dict:
        """Upload one Markdown file as a new source (multipart UploadSource)."""
        boundary = "farm-notebooklm-" + uuid.uuid4().hex
        body = build_multipart_body(display_name, data, boundary)
        url = f"{UPLOAD_BASE}/{notebook}/sources:upload?uploadType=multipart"
        parsed = self._upload_multipart(url, body, boundary)
        source = parsed.get("source", parsed)
        if not isinstance(source, dict) or not source.get("name"):
            raise UploadError(
                "upload response contained no source name; the next run "
                f"will reconcile by display name {display_name!r}: {parsed!r}"
            )
        return source

    def _upload_multipart(self, url, body, boundary):
        status, _headers, payload = self._request(
            "POST",
            url,
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            body=body,
        )
        if status >= 400:
            raise ApiError(status, _snippet(payload))
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UploadError(
                f"unparseable upload response: {exc}"
            ) from exc
        return parsed if isinstance(parsed, dict) else {}

    def delete_source(self, source_name: str) -> None:
        """Delete a source — not yet possible via the official API.

        Google's Gemini Notebook API roadmap lists "Supporting deleting
        notebooks and sources" as upcoming; until a ``DELETE`` endpoint
        exists, the operator deletes the previous auto-export source in the
        NotebookLM web UI (the sync logs exactly which one). When the
        endpoint lands, implement it here with ``self._request_json(
        "DELETE", f"{API_BASE}/{source_name}")`` and call it from
        ``run_sync`` after the replacement source reaches ``ACTIVE``.
        """
        raise UploadError(
            "the official Gemini Notebook API has no source-delete endpoint "
            f"yet; delete {source_name} manually in the NotebookLM UI"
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


def parse_fingerprint(text: str) -> dict:
    """Parse ``key=value`` lines from ``manage.py fingerprint``."""
    parsed: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key.strip()] = value.strip()
    return parsed


class DockerRunner(_SubprocessMixin):
    """Run fingerprint/export inside the ``web`` container."""

    CONTAINER_EXPORT = "/tmp/farm-database-notebooklm.md"

    def __init__(self, app_dir: Path, compose_cmd: list[str]) -> None:
        self.app_dir = app_dir
        self._compose = compose_cmd

    def _exec(self, *args: str) -> list[str]:
        return [*self._compose, "exec", "-T", "web", *args]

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

    def export_markdown_bytes(self) -> bytes:
        rc, _stdout, stderr = self._run_text(
            self._exec(
                "python", "manage.py", "export_markdown",
                "-o", self.CONTAINER_EXPORT,
            )
        )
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


class LocalRunner(_SubprocessMixin):
    """Run Django commands directly (dev checkout, no Docker)."""

    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir

    def _manage(self, *args: str) -> list[str]:
        return [sys.executable, "manage.py", *args]

    def fingerprint(self) -> dict:
        rc, stdout, stderr = self._run_text(self._manage("fingerprint"))
        if rc != 0:
            raise SyncError(f"fingerprint failed (exit {rc}): {stderr.strip()[-400:]}")
        parsed = parse_fingerprint(stdout)
        if not parsed.get("db"):
            raise SyncError("fingerprint output had no db= line")
        return parsed

    def export_markdown_bytes(self) -> bytes:
        rc, stdout, stderr = self._run_text(
            self._manage("export_markdown", "--stdout")
        )
        if rc != 0:
            raise SyncError(
                f"export_markdown failed (exit {rc}): {stderr.strip()[-400:]}"
            )
        return stdout.encode("utf-8")


# --------------------------------------------------------------------------- #
# Export validation
# --------------------------------------------------------------------------- #
def canonical_export_sha256(text: str) -> str:
    """SHA-256 of the export ignoring the ``Generated:`` header line.

    For logging/diagnostics only — the skip decision uses the database
    fingerprint, never this hash.
    """
    kept = [
        line for line in text.splitlines()
        if not line.startswith("- **Generated:**")
    ]
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


def validate_export(data: bytes) -> dict:
    """Check an exported document against the NotebookLM source limits."""
    if not data:
        raise SyncError("export is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise SyncError(
            f"export is {len(data):,} bytes, over the {MAX_UPLOAD_BYTES:,} "
            "byte NotebookLM upload limit"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SyncError(f"export is not valid UTF-8: {exc}") from exc
    words = len(text.split())
    if words > MAX_WORDS:
        raise SyncError(
            f"export has {words:,} words, over the {MAX_WORDS:,} "
            "NotebookLM per-source limit"
        )
    for sentinel in ("# Farm Financial Database", "## Financial snapshot"):
        if sentinel not in text:
            raise SyncError(f"export is missing its {sentinel!r} section")
    return {
        "bytes": len(data),
        "words": words,
        "sha256": canonical_export_sha256(text),
    }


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


def fingerprint_of(state: dict) -> dict:
    return {
        "algo": state.get("fingerprint_algo"),
        "db": state.get("fingerprint_db"),
        "media": state.get("fingerprint_media"),
    }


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


def make_display_name(prefix: str, now: datetime) -> str:
    return f"{prefix} {now.strftime('%Y-%m-%d %H:%M')}"


def auto_sources(sources: list[dict], prefix: str) -> list[dict]:
    return [
        source for source in sources
        if (source.get("displayName") or "").startswith(prefix)
        and source.get("name")
    ]


def warn_stale_auto_sources(sources, prefix, current_name, log) -> list[dict]:
    stale = [
        source for source in auto_sources(sources, prefix)
        if source.get("name") != current_name
    ]
    if stale:
        names = ", ".join(
            f"{s.get('displayName')} ({s.get('name')})" for s in stale
        )
        log(
            f"WARNING: {len(stale)} stale auto-export source(s) still in the "
            f"notebook — delete them in the NotebookLM UI: {names}"
        )
    return stale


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
    notebook: str
    state_file: Path
    app_dir: Path = field(default_factory=Path.cwd)
    display_prefix: str = DEFAULT_DISPLAY_PREFIX
    force_after_days: int = 7
    poll_timeout_seconds: float = 900.0
    healthcheck_url: str | None = None
    force: bool = False
    dry_run: bool = False


def run_sync(config: SyncConfig, client, runner, *, now_fn=None,
             sleep=time.sleep, monotonic=time.monotonic, log=print) -> int:
    """Run one sync. Returns the process exit code for handled failures."""
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    now = now_fn()

    state = load_state(config.state_file)
    if state.get("notebook") and state["notebook"] != config.notebook:
        log(
            f"note: state file described {state['notebook']}, not "
            f"{config.notebook}; starting fresh state for this notebook"
        )
        state = {"version": STATE_VERSION}
    state["notebook"] = config.notebook

    # 1. Preflight: token + notebook must work before we export anything.
    try:
        client.get_notebook(config.notebook)
        sources = client.list_sources(config.notebook)
    except ApiError as exc:
        raise AuthError(
            f"preflight against {config.notebook} failed: {exc} "
            "(check the token file, that the account has signed in to "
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
                    promote_source(state, active, pending_fp, None, now)
                    save_state(config.state_file, state)
        else:
            log("note: pending upload never landed in the notebook; "
                "clearing the pending marker")
            state["pending"] = None
            save_state(config.state_file, state)

    # 3. Change detection via the database fingerprint.
    try:
        fingerprint = runner.fingerprint()
    except SyncError as exc:
        log(f"warning: fingerprint failed; taking a full upload ({exc})")
        fingerprint = None

    if (
        not config.force
        and fingerprint is not None
        and state.get("current_source_name")
        and fingerprint_matches(state, fingerprint)
    ):
        age = state_age_days(state, now)
        if config.force_after_days > 0 and age >= config.force_after_days:
            log(f"fingerprint unchanged but last upload is {age:.1f} days old "
                f"(>= {config.force_after_days}); re-uploading")
        else:
            log("skip: no business change since the current notebook source "
                f"({state.get('current_display_name')})")
            warn_stale_auto_sources(
                sources, config.display_prefix,
                state.get("current_source_name"), log,
            )
            ping_healthcheck(config.healthcheck_url, "", log)
            return 0
    elif config.force:
        log("force: uploading regardless of fingerprint")
    elif not state.get("current_source_name"):
        log("first upload to this notebook")
    elif fingerprint is None:
        log("uploading (no fingerprint to compare against)")
    else:
        log("business data changed; uploading a fresh export")

    # 4. Export and validate.
    data = runner.export_markdown_bytes()
    info = validate_export(data)
    display_name = make_display_name(config.display_prefix, now_fn())
    log(
        f"export ready: {info['bytes']:,} bytes, {info['words']:,} words, "
        f"sha256={info['sha256'][:16]}…"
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
        "previous_source_name": state.get("current_source_name"),
    }
    save_state(config.state_file, state)

    # 6. Upload, then wait for ACTIVE. The old source stays until then.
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

    previous = state.get("current_source_name")
    if previous == active["name"]:
        previous = state.get("previous_source_name")
    promote_source(state, active, fingerprint, info, now_fn())
    state["notebook"] = config.notebook
    save_state(config.state_file, state)
    log(f"uploaded {active.get('displayName')} ({active['name']}) — ACTIVE")

    stale: list[dict] = []
    try:
        stale = warn_stale_auto_sources(
            client.list_sources(config.notebook), config.display_prefix,
            active["name"], log,
        )
    except SyncError as exc:
        log(f"warning: could not list sources after upload: {exc}")
    if previous and previous != active["name"]:
        log(
            "ACTION REQUIRED: delete the previous source in the NotebookLM "
            f"UI: {previous} (the official API cannot delete sources yet)"
        )
    elif stale:
        log("ACTION REQUIRED: delete the stale auto-export source(s) listed "
            "in the WARNING above in the NotebookLM UI")
    ping_healthcheck(config.healthcheck_url, "", log)
    return 0


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def _default_state_file() -> Path:
    override = os.environ.get("FARM_NOTEBOOKLM_STATE_FILE")
    if override:
        return Path(override)
    base = os.environ.get("FARM_NOTEBOOKLM_DIR")
    directory = Path(base) if base else Path.home() / ".farm-notebooklm"
    return directory / "state.json"


def _default_token_file() -> Path:
    override = os.environ.get("FARM_NOTEBOOKLM_TOKEN_FILE")
    if override:
        return Path(override)
    return Path.home() / ".config" / "farm" / "notebooklm-token.json"


def build_config(args: argparse.Namespace) -> tuple[SyncConfig, Path, list[str]]:
    notebook = args.notebook or os.environ.get("FARM_NOTEBOOKLM_NOTEBOOK", "")
    if not notebook:
        raise ConfigError(
            "no notebook configured: set FARM_NOTEBOOKLM_NOTEBOOK="
            "notebooks/<uuid> (create the notebook in the NotebookLM UI "
            "and copy its id from the URL; see docs/guides/NOTEBOOKLM_SYNC.md)"
        )
    if not notebook.startswith("notebooks/") or " " in notebook:
        raise ConfigError(
            f"notebook must look like notebooks/<uuid>, got {notebook!r}"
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

    app_dir = Path(
        args.app_dir
        or os.environ.get("FARM_APP_DIR")
        or Path(__file__).resolve().parent.parent
    )
    config = SyncConfig(
        notebook=notebook,
        state_file=Path(args.state_file) if args.state_file else _default_state_file(),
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
    )
    token_file = Path(args.token_file) if args.token_file else _default_token_file()
    return config, token_file, compose_cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="notebooklm_sync.py",
        description=(
            "Upload the farm Markdown export to a Gemini Notebook notebook "
            "(official API; the previous source is flagged for manual "
            "deletion until Google ships source deletion)."
        ),
    )
    parser.add_argument("--notebook", help="notebooks/<uuid> (or env FARM_NOTEBOOKLM_NOTEBOOK)")
    parser.add_argument("--token-file", type=Path, help="OAuth token JSON path")
    parser.add_argument("--state-file", type=Path, help="state JSON path")
    parser.add_argument("--project-id", help="GCP quota project id (overrides token file)")
    parser.add_argument("--app-dir", help="compose project / checkout directory")
    parser.add_argument("--local", action="store_true",
                        help="run manage.py with this interpreter instead of docker compose")
    parser.add_argument("--display-prefix", help="auto-export source display-name prefix")
    parser.add_argument("--force-after-days", type=int,
                        help="re-upload at least this often even if unchanged (0 disables)")
    parser.add_argument("--poll-timeout", type=float,
                        help="seconds to wait for a source to become ACTIVE")
    parser.add_argument("--force", action="store_true", help="upload even if unchanged")
    parser.add_argument("--dry-run", action="store_true",
                        help="fingerprint + export + validate, but send nothing")
    parser.add_argument("--list-sources", action="store_true",
                        help="list the notebook's sources and exit")
    args = parser.parse_args(argv)

    try:
        config, token_file, compose_cmd = build_config(args)
        token_data = load_token_file(token_file)
        project_id = args.project_id or os.environ.get(
            "FARM_NOTEBOOKLM_PROJECT_ID"
        ) or token_data.get("project_id")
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
            print("( * = auto-export source; delete stale ones in the "
                  "NotebookLM UI )")
            warn_stale_auto_sources(
                sources, config.display_prefix, current, print
            )
            return 0

        runner = (
            LocalRunner(config.app_dir)
            if args.local or os.environ.get("FARM_NOTEBOOKLM_LOCAL") == "1"
            else DockerRunner(config.app_dir, compose_cmd)
        )
        return run_sync(config, client, runner)
    except SyncError as exc:
        print(f"notebooklm-sync: {exc}", file=sys.stderr)
        ping_healthcheck(
            os.environ.get("FARM_NOTEBOOKLM_HEALTHCHECK_URL"), "/fail", print
        )
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
