"""Stdlib-only client for the Gemini Notebook (NotebookLM) API.

Used by both the host-side sync script (``scripts/notebooklm_sync.py``) and the
Django entity upload button. Keeping it free of Django imports lets the host
script run outside the app environment with no extra dependencies.

Authentication is OAuth 2.0 with a refresh token granted the
``https://www.googleapis.com/auth/notebook`` scope. Credentials come either
from a token JSON file on the host or, for the web container, from environment
variables (see ``docs/guides/NOTEBOOKLM_SYNC.md``).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

API_BASE = "https://notebook.googleapis.com/v1"
UPLOAD_BASE = "https://notebook.googleapis.com/upload/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
NOTEBOOK_SCOPE = "https://www.googleapis.com/auth/notebook"

#: Official per-source limits for uploaded files (rate-limits doc).
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_WORDS = 500_000

#: Environment variables the Django web container reads for uploading.
ENV_CLIENT_ID = "FARM_NOTEBOOKLM_CLIENT_ID"
ENV_CLIENT_SECRET = "FARM_NOTEBOOKLM_CLIENT_SECRET"
ENV_REFRESH_TOKEN = "FARM_NOTEBOOKLM_REFRESH_TOKEN"
ENV_PROJECT_ID = "FARM_NOTEBOOKLM_PROJECT_ID"


class NotebookLMError(Exception):
    """Base error for the NotebookLM client; carries a CLI exit code."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class SyncError(NotebookLMError):
    """A sync/API step failed (host script compatibility name)."""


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


class ApiError(UploadError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"NotebookLM API HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def _snippet(body: bytes, limit: int = 400) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def notebook_resource(notebook_uid: str) -> str:
    """Return the API resource name ``notebooks/<uid>`` for a stored id."""
    value = (notebook_uid or "").strip()
    if not value:
        raise ConfigError("notebook_uid is empty: this entity has no notebook configured")
    if value.startswith("notebooks/"):
        return value
    return f"notebooks/{value}"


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
def load_env_file(path, env=None) -> int:
    """Load simple ``KEY=VALUE`` entries from a ``.env`` file.

    Existing environment variables always win (a real env var overrides the
    file). Returns the number of keys loaded. Missing/unreadable files are a
    no-op so a checkout without ``.env`` still uses process env.
    """
    env = os.environ if env is None else env
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    loaded = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in env:
            env[key] = value
            loaded += 1
    return loaded


def token_data_from_env(env=None) -> dict:
    """Read web-upload credentials from the environment.

    Required: ``FARM_NOTEBOOKLM_CLIENT_ID``, ``FARM_NOTEBOOKLM_CLIENT_SECRET``
    and ``FARM_NOTEBOOKLM_REFRESH_TOKEN``. ``FARM_NOTEBOOKLM_PROJECT_ID`` is an
    optional GCP quota project id.
    """
    env = os.environ if env is None else env
    data = {
        "client_id": (env.get(ENV_CLIENT_ID) or "").strip(),
        "client_secret": (env.get(ENV_CLIENT_SECRET) or "").strip(),
        "refresh_token": (env.get(ENV_REFRESH_TOKEN) or "").strip(),
        "project_id": (env.get(ENV_PROJECT_ID) or "").strip() or None,
    }
    missing = [
        key
        for key in ("client_id", "client_secret", "refresh_token")
        if not data[key]
    ]
    if missing:
        raise ConfigError(
            "NotebookLM uploads are not configured on this server: set "
            f"{ENV_CLIENT_ID}, {ENV_CLIENT_SECRET} and {ENV_REFRESH_TOKEN} "
            "(see docs/guides/NOTEBOOKLM_SYNC.md)"
        )
    return data


def notebooklm_configured(env=None) -> bool:
    """True when the three required web environment credentials are set."""
    env = os.environ if env is None else env
    return all(
        bool((env.get(name) or "").strip())
        for name in (ENV_CLIENT_ID, ENV_CLIENT_SECRET, ENV_REFRESH_TOKEN)
    )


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
            raise AuthError(f"token refresh failed (HTTP {status}): {detail}")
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
    """Thin client for the subset of the Notebook API the app uses."""

    def __init__(
        self,
        token_manager: TokenManager,
        transport,
        project_id: str | None = None,
    ) -> None:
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
            raise UploadError(f"unparseable upload response: {exc}") from exc
        return parsed if isinstance(parsed, dict) else {}

    def delete_source(self, source_name: str) -> None:
        """Delete a source — not yet possible via the official API.

        Google's Gemini Notebook API roadmap lists "Supporting deleting
        notebooks and sources" as upcoming; until a ``DELETE`` endpoint
        exists, the operator deletes the previous source in the NotebookLM
        web UI. When the endpoint lands, implement it here with
        ``self._request_json("DELETE", f"{API_BASE}/{source_name}")``.
        """
        raise UploadError(
            "the official Gemini Notebook API has no source-delete endpoint "
            f"yet; delete {source_name} manually in the NotebookLM UI"
        )


def poll_source(
    client,
    source_name: str,
    timeout_seconds: float,
    sleep=time.sleep,
    monotonic=time.monotonic,
    initial: float = 5.0,
    maximum: float = 30.0,
) -> dict:
    """Poll a source until it is ``ACTIVE``; raise on FAILED/timeout."""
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
# Export validation
# --------------------------------------------------------------------------- #
def canonical_export_sha256(text: str) -> str:
    """SHA-256 of the export ignoring the ``Generated:`` header line.

    Comparing this digest lets the sync avoid uploading when only unrelated
    data (another entity, audit rows, a login) changed, and avoids the
    timestamp-only difference every re-render has.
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
    for sentinel in (
        "# Farm Financial Database",
        "## How the data fits together",
        "### How to calculate the key figures",
    ):
        if sentinel not in text:
            raise SyncError(f"export is missing its {sentinel!r} section")
    return {
        "bytes": len(data),
        "words": words,
        "sha256": canonical_export_sha256(text),
    }
