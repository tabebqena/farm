#!/usr/bin/env python3
"""Mint the OAuth refresh token ``scripts/notebooklm_sync.py`` uses.

One-time setup, run interactively (not from cron). It implements the OAuth
2.0 loopback flow for a *Desktop app* client with PKCE, using only the
standard library:

1. Start a one-shot HTTP server on ``127.0.0.1`` (ephemeral port).
2. Open the Google consent URL requesting the single scope
   ``https://www.googleapis.com/auth/notebook`` (``access_type=offline``
   and ``prompt=consent`` so Google issues a fresh refresh token).
3. Receive the authorization code on the loopback redirect, exchange it at
   the token endpoint, and write
   ``{client_id, client_secret, refresh_token, project_id}`` to the token
   file (mode 600, atomic replace).

Run it on the machine whose browser you will approve the consent with —
for the production host that is usually your laptop; copy the resulting
token's fields into the host checkout's ``.env`` afterwards (both the web
container and the host cron script read ``FARM_NOTEBOOKLM_*`` from there)::

    ./scripts/notebooklm_auth.py --client-secret ~/Downloads/client_secret.json
    # then fill FARM_NOTEBOOKLM_CLIENT_ID / _CLIENT_SECRET / _REFRESH_TOKEN
    # (and _PROJECT_ID) in ~/farm-hisab/.env from the printed file

The client must belong to a GCP project whose OAuth consent screen is
**Published (In production)** — with a consent screen still in "Testing",
Google expires refresh tokens after 7 days. The app may stay *unverified*
(same as the farm backup's Drive app): you click through the unverified-app
warning once, at consent time. See ``docs/guides/NOTEBOOKLM_SYNC.md``.

Usage::

    notebooklm_auth.py --client-secret client_secret.json
                       [--token-file PATH] [--project-id ID] [--no-browser]

Exit codes: 0 ok, 2 configuration/usage, 1 other.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
NOTEBOOK_SCOPE = "https://www.googleapis.com/auth/notebook"

#: Keep in step with notebooklm_sync.py's default token location.
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "farm" / "notebooklm-token.json"


class AuthFlowError(Exception):
    """Any failure of the one-time authorization flow (exit 1 or 2)."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def load_client_config(path: Path) -> dict:
    """Load a Desktop OAuth ``client_secret.json`` (``installed``/``web``)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AuthFlowError(f"client secret file not found: {path}", 2) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthFlowError(f"cannot read {path}: {exc}", 2) from exc
    nested = data.get("installed") or data.get("web") or data
    client_id = nested.get("client_id") or data.get("client_id")
    client_secret = nested.get("client_secret") or data.get("client_secret")
    if not client_id or not client_secret:
        raise AuthFlowError(
            f"{path} has no client_id/client_secret — download a *Desktop "
            "app* OAuth client JSON from Google Auth Platform → Clients",
            2,
        )
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "project_id": data.get("project_id") or nested.get("project_id"),
    }


def pkce_pair() -> tuple[str, str]:
    """Return ``(code_verifier, S256 code_challenge)``."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(client_id: str, redirect_uri: str, state: str,
                        code_challenge: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": NOTEBOOK_SCOPE,
        "access_type": "offline",
        # prompt=consent forces a fresh consent screen (we need a *new*
        # refresh token for this scope, not a silent re-grant).
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)


def parse_callback_query(query: dict, expected_state: str) -> str:
    """Extract the authorization code from the loopback redirect query."""
    if query.get("error"):
        raise AuthFlowError(
            f"Google returned an authorization error: {query['error'][0]}"
        )
    if query.get("state") != [expected_state]:
        raise AuthFlowError("state mismatch on the OAuth callback; aborting")
    codes = query.get("code") or []
    if not codes:
        raise AuthFlowError("no authorization code in the OAuth callback")
    return codes[0]


def _urllib_transport(method, url, body, headers):
    request = urllib.request.Request(url, data=body, headers=headers,
                                       method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise AuthFlowError(f"network error calling the token endpoint: "
                            f"{exc.reason}") from exc


def exchange_code(client: dict, code: str, redirect_uri: str,
                  code_verifier: str, transport=None) -> dict:
    """Exchange the authorization code; requires a refresh token back."""
    transport = transport or _urllib_transport
    body = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    status, payload = transport(
        "POST", TOKEN_URL, body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        parsed = json.loads(payload.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = {}
    if status != 200 or not parsed.get("access_token"):
        raise AuthFlowError(
            f"code exchange failed (HTTP {status}): "
            f"{payload.decode('utf-8', errors='replace').strip()[:400]}"
        )
    if not parsed.get("refresh_token"):
        raise AuthFlowError(
            "Google did not return a refresh token. Revoke this app's "
            "access at https://myaccount.google.com/permissions and re-run "
            "so a fresh grant (with prompt=consent) issues one"
        )
    return parsed


def write_token_file(path: Path, client: dict, refresh_token: str,
                     project_id: str | None) -> None:
    """Write the sync token file atomically with mode 600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "refresh_token": refresh_token,
    }
    if project_id:
        data["project_id"] = project_id
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def run_loopback_flow(client: dict, open_browser: bool = True,
                      timeout: float = 300) -> tuple[str, str, str]:
    """Run the loopback consent flow; return ``(code, redirect_uri, verifier)``."""
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(32)
    received: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib handler naming
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            try:
                received["code"] = parse_callback_query(query, state)
                message = (
                    "Farm NotebookLM authorization received. You can close "
                    "this tab and return to the terminal."
                )
                status = 200
            except AuthFlowError as exc:
                received["error"] = str(exc)
                message = f"Authorization failed: {exc}"
                status = 400
            body = (
                "<html><body style='font-family:sans-serif'>"
                f"<p>{message}</p></body></html>"
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # silence the default access log
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = timeout
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/"
    url = build_authorize_url(client["client_id"], redirect_uri, state,
                              challenge)
    print("Open this URL in your browser and approve the NotebookLM scope")
    print("(click through the 'unverified app' warning if shown):")
    print()
    print(url)
    print()
    if open_browser:
        webbrowser.open(url)
    print(f"Waiting up to {timeout:.0f}s for Google's redirect to "
          f"{redirect_uri} …")
    try:
        server.handle_request()
    finally:
        server.server_close()
    if "error" in received:
        raise AuthFlowError(received["error"])
    if "code" not in received:
        raise AuthFlowError(
            f"timed out after {timeout:.0f}s waiting for the OAuth callback"
        )
    return received["code"], redirect_uri, verifier


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="notebooklm_auth.py",
        description="Mint the NotebookLM OAuth refresh token (one-time setup).",
    )
    parser.add_argument("--client-secret", required=True, type=Path,
                        help="Desktop OAuth client JSON (client_secret.json)")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE,
                        help=f"where to write the token (default {DEFAULT_TOKEN_FILE})")
    parser.add_argument("--project-id",
                        help="GCP project id to store in the token file "
                             "(default: from the client JSON)")
    parser.add_argument("--no-browser", action="store_true",
                        help="print the URL instead of opening a browser")
    args = parser.parse_args(argv)

    try:
        client = load_client_config(args.client_secret)
        code, redirect_uri, verifier = run_loopback_flow(
            client, open_browser=not args.no_browser
        )
        tokens = exchange_code(client, code, redirect_uri, verifier)
        project_id = args.project_id or client.get("project_id")
        write_token_file(args.token_file, client, tokens["refresh_token"],
                         project_id)
    except AuthFlowError as exc:
        print(f"notebooklm-auth: {exc}", file=sys.stderr)
        return exc.exit_code
    print(
        f"Wrote {args.token_file} (mode 600). Put its client_id, "
        "client_secret, refresh_token and project_id into the host "
        "checkout's .env as FARM_NOTEBOOKLM_CLIENT_ID, "
        "FARM_NOTEBOOKLM_CLIENT_SECRET, FARM_NOTEBOOKLM_REFRESH_TOKEN and "
        "FARM_NOTEBOOKLM_PROJECT_ID — both the web button and the cron "
        "script read those keys (see docs/guides/NOTEBOOKLM_SYNC.md)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
