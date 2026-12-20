"""Tests for the host-side NotebookLM sync scripts.

``scripts/notebooklm_sync.py`` (and ``notebooklm_auth.py``) run on the Docker
host, outside Django's import tree, so they are loaded by file path here.
All Google HTTP traffic is faked: a scripted transport for the client/unit
tests and a fake client+runner for the ``run_sync`` state machine (skip when
unchanged, upload-then-poll, pending reconciliation, manual-delete warnings).
"""

import importlib.util
import itertools
import json
import os
import sys
import tempfile
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"


def _load(name: str, filename: str):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sync = _load("notebooklm_sync_under_test", "notebooklm_sync.py")
auth = _load("notebooklm_auth_under_test", "notebooklm_auth.py")

NOW = datetime(2026, 12, 18, 2, 45, tzinfo=timezone.utc)
NOTEBOOK = "notebooks/nb1"
PREFIX = sync.DEFAULT_DISPLAY_PREFIX

VALID_EXPORT = (
    "# Farm Financial Database — Complete Data Export\n\n"
    "- **Generated:** 2026-12-18 02:45 (UTC)\n"
    "- **Export mode:** Delta (changes only)\n"
    "- **Rows in this export:** 1\n\n"
    "## How the data fits together\n\n"
    "### How to calculate the key figures\n\n"
    "| id | name |\n| --- | --- |\n| 1 | Musa |\n"
).encode("utf-8")


EMPTY_DELTA_EXPORT = VALID_EXPORT.replace(
    b"- **Rows in this export:** 1", b"- **Rows in this export:** 0"
)


def _json_body(payload) -> bytes:
    return payload if isinstance(payload, bytes) else json.dumps(payload).encode()


class FakeTransport:
    """Scripted responses, in order; records every request."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    def request(self, method, url, headers=None, body=None, timeout=120):
        self.requests.append((method, url, headers or {}, body or b""))
        if not self._responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        status, payload = self._responses.pop(0)
        return status, {}, _json_body(payload)


def _token_manager(responses):
    transport = FakeTransport(responses)
    manager = sync.TokenManager(
        {
            "client_id": "cid",
            "client_secret": "secret",
            "refresh_token": "refresh-1",
        },
        transport,
        clock=lambda: 1000.0,
    )
    return manager, transport


class TokenManagerTests(SimpleTestCase):
    def test_refresh_caches_access_token(self):
        manager, transport = _token_manager(
            [(200, {"access_token": "tok-1", "expires_in": 3600})]
        )
        self.assertEqual(manager.get_access_token(), "tok-1")
        self.assertEqual(manager.get_access_token(), "tok-1")
        self.assertEqual(len(transport.requests), 1)
        method, url, _headers, body = transport.requests[0]
        self.assertEqual((method, url), ("POST", sync.TOKEN_URL))
        form = urllib.parse.parse_qs(body.decode())
        self.assertEqual(form["grant_type"], ["refresh_token"])
        self.assertEqual(form["refresh_token"], ["refresh-1"])

    def test_invalid_grant_explains_the_publishing_trap(self):
        manager, _transport = _token_manager(
            [(400, {"error": "invalid_grant"})]
        )
        with self.assertRaises(sync.AuthError) as caught:
            manager.get_access_token()
        self.assertEqual(caught.exception.exit_code, 3)
        self.assertIn("invalid_grant", str(caught.exception))
        self.assertIn("publish the app", str(caught.exception).lower())

    def test_load_env_file_reads_dotenv_without_overriding_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\n"
                "FARM_NOTEBOOKLM_CLIENT_ID=cid-from-file\n"
                "export FARM_NOTEBOOKLM_CLIENT_SECRET='secret-from-file'\n"
                "FARM_NOTEBOOKLM_REFRESH_TOKEN=\"rt\"\n"
                "FARM_NOTEBOOKLM_PROJECT_ID=farm-proj\n",
                encoding="utf-8",
            )
            env = {"FARM_NOTEBOOKLM_CLIENT_ID": "cid-from-env"}
            loaded = sync.load_env_file(path, env)
        self.assertEqual(loaded, 3)
        self.assertEqual(env["FARM_NOTEBOOKLM_CLIENT_ID"], "cid-from-env")
        self.assertEqual(env["FARM_NOTEBOOKLM_CLIENT_SECRET"], "secret-from-file")
        self.assertEqual(env["FARM_NOTEBOOKLM_REFRESH_TOKEN"], "rt")
        self.assertEqual(env["FARM_NOTEBOOKLM_PROJECT_ID"], "farm-proj")

    def test_load_env_file_missing_is_noop(self):
        self.assertEqual(sync.load_env_file(Path("/nonexistent/.env"), {}), 0)

    def test_token_data_from_env_requires_three_keys(self):
        with self.assertRaises(sync.ConfigError) as caught:
            sync.token_data_from_env({})
        self.assertEqual(caught.exception.exit_code, 2)
        data = sync.token_data_from_env({
            "FARM_NOTEBOOKLM_CLIENT_ID": "cid",
            "FARM_NOTEBOOKLM_CLIENT_SECRET": "cs",
            "FARM_NOTEBOOKLM_REFRESH_TOKEN": "rt",
            "FARM_NOTEBOOKLM_PROJECT_ID": "farm-proj",
        })
        self.assertEqual(data["client_id"], "cid")
        self.assertEqual(data["project_id"], "farm-proj")


class NotebookLMClientTests(SimpleTestCase):
    def _client(self, responses):
        manager, transport = _token_manager(
            [(200, {"access_token": "tok", "expires_in": 3600}), *responses]
        )
        return sync.NotebookLMClient(manager, transport), transport

    def test_list_sources_paginates(self):
        client, transport = self._client([
            (200, {"sources": [{"name": "s1"}], "nextPageToken": "t2"}),
            (200, {"sources": [{"name": "s2"}]}),
        ])
        names = [s["name"] for s in client.list_sources(NOTEBOOK)]
        self.assertEqual(names, ["s1", "s2"])
        self.assertIn("pageToken=t2", transport.requests[-1][1])

    def test_401_forces_one_refresh_and_retries(self):
        manager, transport = _token_manager([
            (200, {"access_token": "tok-1", "expires_in": 3600}),
            (401, {"error": "unauthenticated"}),
            (200, {"access_token": "tok-2", "expires_in": 3600}),
            (200, {"name": NOTEBOOK}),
        ])
        client = sync.NotebookLMClient(manager, transport)
        self.assertEqual(client.get_notebook(NOTEBOOK)["name"], NOTEBOOK)
        self.assertEqual(len(transport.requests), 4)

    def test_upload_file_posts_multipart_markdown(self):
        client, transport = self._client([
            (200, {"source": {
                "name": "notebooks/nb1/sources/s1",
                "displayName": "Farm database — auto-export 2026-12-18 02:45",
                "state": "PROCESSING",
            }}),
        ])
        source = client.upload_file(
            NOTEBOOK, "Farm database — auto-export 2026-12-18 02:45",
            VALID_EXPORT,
        )
        self.assertEqual(source["name"], "notebooks/nb1/sources/s1")
        method, url, headers, body = transport.requests[-1]
        self.assertEqual(method, "POST")
        self.assertIn("sources:upload?uploadType=multipart", url)
        self.assertTrue(
            headers["Content-Type"].startswith("multipart/related; boundary=")
        )
        self.assertIn(b'"displayName": "Farm database', body)
        self.assertIn(b"Content-Type: text/markdown", body)
        self.assertIn(b"# Farm Financial Database", body)

    def test_build_multipart_body_structure(self):
        body = sync.build_multipart_body("Title", b"data-bytes", "BND")
        self.assertTrue(body.startswith(b"--BND\r\n"))
        self.assertTrue(body.endswith(b"--BND--\r\n"))
        self.assertIn(b"data-bytes", body)

    def test_delete_source_is_explicitly_unsupported(self):
        client, _transport = self._client([])
        with self.assertRaises(sync.UploadError) as caught:
            client.delete_source("notebooks/nb1/sources/s1")
        self.assertIn("no source-delete endpoint", str(caught.exception))


class ExportValidationTests(SimpleTestCase):
    def test_valid_export(self):
        info = sync.validate_export(VALID_EXPORT)
        self.assertEqual(info["bytes"], len(VALID_EXPORT))
        self.assertGreater(info["words"], 0)

    def test_generated_line_does_not_change_canonical_hash(self):
        other = VALID_EXPORT.replace(b"2026-12-18 02:45", b"2027-01-01 00:00")
        self.assertEqual(
            sync.canonical_export_sha256(VALID_EXPORT.decode()),
            sync.canonical_export_sha256(other.decode()),
        )

    def test_rejects_empty_and_missing_sections(self):
        with self.assertRaises(sync.SyncError):
            sync.validate_export(b"")
        with self.assertRaises(sync.SyncError):
            sync.validate_export(b"# Something else\n")

    def test_rejects_over_word_limit(self):
        text = (
            "# Farm Financial Database\n## How the data fits together\n"
            "### How to calculate the key figures\n"
            + " ".join(["word"] * 20)
        )
        with mock.patch.dict(sync.validate_export.__globals__, {"MAX_WORDS": 5}):
            with self.assertRaises(sync.SyncError):
                sync.validate_export(text.encode())

    def test_parse_fingerprint(self):
        parsed = sync.parse_fingerprint("algo=1\ndb=sha256:abc\nmedia=x\nnoise\n")
        self.assertEqual(parsed["db"], "sha256:abc")
        self.assertEqual(parsed["algo"], "1")


class FakeRunner:
    def __init__(self, fingerprint=None, export=VALID_EXPORT, fail=False):
        self._fingerprint = fingerprint or {"algo": "1", "db": "db-new",
                                             "media": "media-new"}
        self._export = export
        self._fail = fail
        self.export_calls = []
        self.marked = []

    def fingerprint(self):
        if self._fail:
            raise sync.SyncError("fingerprint boom")
        return dict(self._fingerprint)

    def export_markdown_bytes(self, entity_id, *, since=None, until=None):
        assert entity_id == 7
        self.export_calls.append((since, until))
        return self._export

    def mark_exported(self, entity_id, *, exported_from, exported_through,
                      source_name=""):
        assert entity_id == 7
        self.marked.append((exported_from, exported_through, source_name))


class FakeClient:
    def __init__(self, sources=(), poll_states=()):
        self.sources = [dict(s) for s in sources]
        self.poll_states = list(poll_states)
        self.uploads = []
        self._counter = itertools.count(100)

    def get_notebook(self, notebook):
        return {"name": notebook}

    def list_sources(self, notebook):
        return [dict(s) for s in self.sources]

    def upload_file(self, notebook, display_name, data):
        name = f"{notebook}/sources/s{next(self._counter)}"
        source = {"name": name, "displayName": display_name,
                  "state": "PROCESSING"}
        self.sources.append(source)
        self.uploads.append(source)
        return dict(source)

    def get_source(self, name):
        if self.poll_states:
            state = self.poll_states.pop(0)
        else:
            state = "ACTIVE"
        for source in self.sources:
            if source["name"] == name:
                source["state"] = state
                result = dict(source)
                break
        else:  # pragma: no cover - test helper guard
            result = {"name": name, "state": state}
        if state == "FAILED":
            result["error"] = {"code": 3, "message": "too long"}
        return result


def _source(name, display, state="ACTIVE"):
    return {"name": name, "displayName": display, "state": state}


class RunSyncTests(SimpleTestCase):
    def _config(self, tmp, **overrides):
        kwargs = {
            "entity_id": 7,
            "entity_name": "Test Project",
            "notebook": NOTEBOOK,
            "state_file": Path(tmp) / "state.json",
            "poll_timeout_seconds": 60,
            "exported_from": datetime(2026, 12, 16, 2, 45, tzinfo=timezone.utc),
            "exported_through": datetime(2026, 12, 17, 2, 45, tzinfo=timezone.utc),
        }
        kwargs.update(overrides)
        return sync.SyncConfig(**kwargs)

    def _run(self, config, client, runner):
        logs: list[str] = []
        counter = itertools.count(0, 10)
        rc = sync.run_sync(
            config, client, runner,
            now_fn=lambda: NOW,
            sleep=lambda _seconds: None,
            monotonic=lambda: float(next(counter)),
            log=logs.append,
        )
        return rc, logs

    def _seed_state(self, config, **overrides):
        state = {
            "version": 1,
            "entity_id": 7,
            "notebook": NOTEBOOK,
            "current_source_name": f"{NOTEBOOK}/sources/old",
            "current_display_name": f"{PREFIX} 2026-12-17 02:45",
            "previous_source_name": None,
            "fingerprint_algo": "1",
            "fingerprint_db": "db-old",
            "fingerprint_media": "media-old",
            "uploaded_at": "2026-12-17T02:45:00+00:00",
            "pending": None,
        }
        state.update(overrides)
        sync.save_state(config.state_file, state)
        return state

    def test_skip_when_scoped_export_digest_unchanged_after_global_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            export_hash = sync.canonical_export_sha256(
                VALID_EXPORT.decode("utf-8")
            )
            self._seed_state(config, export_sha256=export_hash)
            client = FakeClient(sources=[
                _source(f"{NOTEBOOK}/sources/old", f"{PREFIX} — Test Project (#7) — 2026-12-17 02:45"),
            ])
            # Global fingerprint changed (another entity / audit row), but the
            # entity-scoped delta has no changed rows.
            runner = FakeRunner(
                {"algo": "1", "db": "db-other-entity", "media": "m"},
                export=EMPTY_DELTA_EXPORT,
            )
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(client.uploads, [])
            self.assertTrue(any("scoped export unchanged" in l for l in logs))

    def test_skip_when_fingerprint_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(config)
            client = FakeClient(sources=[
                _source(f"{NOTEBOOK}/sources/old", f"{PREFIX} 2026-12-17 02:45"),
            ])
            runner = FakeRunner({"algo": "1", "db": "db-old", "media": "m"})
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(client.uploads, [])
            self.assertTrue(any("skip:" in line for line in logs))

    def test_first_upload_success_is_base_and_saves_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, exported_from=None, exported_through=None)
            client = FakeClient(poll_states=["PROCESSING", "ACTIVE"])
            runner = FakeRunner()
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(len(client.uploads), 1)
            self.assertIn("BASE", client.uploads[0]["displayName"])
            self.assertEqual(len(runner.marked), 1)
            self.assertIsNone(runner.marked[0][0])
            self.assertIsNotNone(runner.marked[0][1])
            state = sync.load_state(config.state_file)
            self.assertEqual(state["current_source_name"],
                             client.uploads[0]["name"])
            self.assertIsNone(state["previous_source_name"])
            self.assertIsNone(state["pending"])
            self.assertEqual(state["fingerprint_db"], "db-new")
            self.assertTrue(any("ACTIVE" in line for line in logs))

    def test_delta_upload_keeps_previous_sources_without_delete_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(config)
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} — Test Project (#7) — BASE — through 2026-12-17 02:45 UTC")],
                poll_states=["ACTIVE"],
            )
            runner = FakeRunner()
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(len(client.uploads), 1)
            self.assertIn("DELTA", client.uploads[0]["displayName"])
            self.assertEqual(runner.marked[0][0], config.exported_through)
            self.assertIsNotNone(runner.marked[0][1])
            state = sync.load_state(config.state_file)
            self.assertEqual(state["previous_source_name"],
                             f"{NOTEBOOK}/sources/old")
            joined = "\n".join(logs)
            self.assertNotIn("ACTION REQUIRED", joined)

    def test_failed_source_keeps_old_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(config)
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} 2026-12-17 02:45")],
                poll_states=["FAILED"],
            )
            rc, _logs = self._run(config, client, FakeRunner())
            self.assertEqual(rc, 4)
            state = sync.load_state(config.state_file)
            self.assertEqual(state["current_source_name"],
                             f"{NOTEBOOK}/sources/old")
            self.assertIsNone(state["pending"])

    def test_poll_timeout_retains_pending_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, poll_timeout_seconds=0)
            self._seed_state(config)
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} 2026-12-17 02:45")],
                poll_states=["PROCESSING"] * 10,
            )
            rc, _logs = self._run(config, client, FakeRunner())
            self.assertEqual(rc, 4)
            state = sync.load_state(config.state_file)
            self.assertEqual(state["current_source_name"],
                             f"{NOTEBOOK}/sources/old")
            self.assertTrue(
                state["pending"]["display_name"].startswith(PREFIX)
            )

    def test_pending_active_source_is_adopted_not_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            pending_name = f"{NOTEBOOK}/sources/pending1"
            pending_display = f"{PREFIX} 2026-12-18 02:45"
            self._seed_state(
                config,
                current_source_name=f"{NOTEBOOK}/sources/older",
                pending={
                    "display_name": pending_display,
                    "fingerprint_algo": "1",
                    "fingerprint_db": "db-new",
                    "fingerprint_media": "media-new",
                },
            )
            client = FakeClient(sources=[
                _source(f"{NOTEBOOK}/sources/older", f"{PREFIX} 2026-12-16 02:45"),
                _source(pending_name, pending_display),
            ])
            runner = FakeRunner({"algo": "1", "db": "db-new", "media": "mm"})
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(client.uploads, [])
            state = sync.load_state(config.state_file)
            self.assertEqual(state["current_source_name"], pending_name)
            self.assertEqual(state["previous_source_name"],
                             f"{NOTEBOOK}/sources/older")
            self.assertTrue(any("adopted pending" in l for l in logs))

    def test_pending_not_found_clears_and_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(
                config,
                pending={"display_name": f"{PREFIX} 2026-12-18 02:44",
                         "fingerprint_db": "db-new"},
            )
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} 2026-12-17 02:45")],
                poll_states=["ACTIVE"],
            )
            rc, _logs = self._run(config, client, FakeRunner())
            self.assertEqual(rc, 0)
            self.assertEqual(len(client.uploads), 1)

    def test_dry_run_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, dry_run=True)
            self._seed_state(config)
            client = FakeClient()
            rc, logs = self._run(config, client, FakeRunner())
            self.assertEqual(rc, 0)
            self.assertEqual(client.uploads, [])
            self.assertTrue(any("dry-run" in l for l in logs))
            state = sync.load_state(config.state_file)
            self.assertIsNone(state["pending"])

    def test_force_after_days_reuploads_unchanged_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, force_after_days=7)
            self._seed_state(config, uploaded_at="2026-12-01T02:45:00+00:00")
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} 2026-12-01 02:45")],
                poll_states=["ACTIVE"],
            )
            runner = FakeRunner({"algo": "1", "db": "db-old", "media": "m"})
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            self.assertEqual(len(client.uploads), 1)
            self.assertTrue(any("days old" in l for l in logs))

    def test_fingerprint_failure_still_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(config)
            client = FakeClient(
                sources=[_source(f"{NOTEBOOK}/sources/old",
                                 f"{PREFIX} 2026-12-17 02:45")],
                poll_states=["ACTIVE"],
            )
            rc, logs = self._run(config, client, FakeRunner(fail=True))
            self.assertEqual(rc, 0)
            self.assertEqual(len(client.uploads), 1)
            self.assertTrue(any("fingerprint failed" in l for l in logs))

    def test_old_auto_sources_are_not_called_stale_on_delta_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            self._seed_state(config)
            client = FakeClient(sources=[
                _source(f"{NOTEBOOK}/sources/old", f"{PREFIX} 2026-12-17 02:45"),
                _source(f"{NOTEBOOK}/sources/stale1", f"{PREFIX} 2026-12-15 02:45"),
                _source(f"{NOTEBOOK}/sources/manual", "My hand-written notes"),
            ])
            runner = FakeRunner({"algo": "1", "db": "db-old", "media": "m"})
            rc, logs = self._run(config, client, runner)
            self.assertEqual(rc, 0)
            joined = "\n".join(logs)
            self.assertNotIn("ACTION REQUIRED", joined)
            self.assertNotIn("My hand-written notes", joined)

    def test_state_roundtrip_and_corrupt_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            sync.save_state(path, {"version": 1, "notebook": NOTEBOOK})
            self.assertEqual(sync.load_state(path)["notebook"], NOTEBOOK)
            self.assertFalse((Path(tmp) / "state.json.tmp").exists())
            path.write_text("{nope", encoding="utf-8")
            with self.assertRaises(sync.ConfigError):
                sync.load_state(path)


class PollSourceTests(SimpleTestCase):
    def test_failed_state_raises_with_google_error(self):
        client = FakeClient(poll_states=["FAILED"])
        with self.assertRaises(sync.UploadError) as caught:
            sync.poll_source(client, f"{NOTEBOOK}/sources/x", 60,
                             lambda _s: None, lambda: 0.0)
        self.assertIn("too long", str(caught.exception))


class MainConfigTests(SimpleTestCase):
    def test_missing_entity_id_is_exit_2(self):
        with (
            mock.patch.object(sync, "load_env_file"),
            mock.patch.dict(os.environ),
        ):
            os.environ.pop("ENTITY_ID", None)
            self.assertEqual(sync.main([]), 2)

    def test_invalid_entity_id_is_exit_2(self):
        with mock.patch.object(sync, "load_env_file"):
            with self.assertRaises(SystemExit) as caught:
                sync.main(["--entity-id", "abc"])
            self.assertEqual(caught.exception.code, 2)
            self.assertEqual(sync.main(["--entity-id", "0"]), 2)

    def test_parse_target_json(self):
        self.assertEqual(
            sync.parse_target_json('noise\n{"entity_id": 7, "notebook_uid": "nb-1"}\n'),
            {"entity_id": 7, "notebook_uid": "nb-1"},
        )
        with self.assertRaises(sync.ConfigError):
            sync.parse_target_json("not json")

    def test_main_resolves_notebook_uid_from_the_entity_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = mock.Mock()
            runner.entity_target.return_value = {
                "entity_id": 7,
                "name": "Notebook Project",
                "entity_type": "project",
                "notebook_uid": "nb-77",
            }
            client_cls = mock.Mock()
            with (
                mock.patch.object(sync, "load_env_file") as load_env,
                mock.patch.object(sync, "LocalRunner", return_value=runner),
                mock.patch.object(
                    sync,
                    "token_data_from_env",
                    return_value={
                        "client_id": "cid",
                        "client_secret": "cs",
                        "refresh_token": "rt",
                        "project_id": "gcp-proj",
                    },
                ) as token_from_env,
                mock.patch.object(sync, "NotebookLMClient", client_cls),
                mock.patch.object(sync, "run_sync", return_value=0) as run_sync,
            ):
                rc = sync.main([
                    "--local",
                    "--entity-id", "7",
                    "--state-file", str(Path(tmp) / "state-7.json"),
                    "--dry-run",
                ])
        self.assertEqual(rc, 0)
        run_sync.assert_called_once()
        config = run_sync.call_args.args[0]
        self.assertEqual(config.entity_id, 7)
        self.assertEqual(config.notebook, "notebooks/nb-77")
        self.assertEqual(config.entity_name, "Notebook Project")
        runner.entity_target.assert_called_once_with(7)
        token_from_env.assert_called_once()
        load_env.assert_called_once()
        client_cls.assert_called_once()

    def test_main_errors_when_entity_has_no_notebook_uid(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = mock.Mock()
            runner.entity_target.return_value = {
                "entity_id": 7,
                "name": "No Notebook",
                "entity_type": "person",
                "notebook_uid": "",
            }
            with (
                mock.patch.object(sync, "load_env_file"),
                mock.patch.object(sync, "LocalRunner", return_value=runner),
            ):
                rc = sync.main([
                    "--local",
                    "--entity-id", "7",
                    "--state-file", str(Path(tmp) / "state-7.json"),
                ])
        self.assertEqual(rc, 2)


class AuthScriptTests(SimpleTestCase):
    def test_pkce_challenge_matches_verifier(self):
        verifier, challenge = auth.pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotIn("=", challenge)
        digest = auth.hashlib.sha256(verifier.encode()).digest()
        expected = auth.base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        self.assertEqual(challenge, expected)

    def test_authorize_url_requests_only_notebook_scope(self):
        url = auth.build_authorize_url("cid", "http://127.0.0.1:9/", "st", "ch")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["scope"], [auth.NOTEBOOK_SCOPE])
        self.assertEqual(query["prompt"], ["consent"])
        self.assertEqual(query["code_challenge_method"], ["S256"])

    def test_parse_callback_query(self):
        self.assertEqual(
            auth.parse_callback_query({"code": ["abc"], "state": ["s1"]}, "s1"),
            "abc",
        )
        with self.assertRaises(auth.AuthFlowError):
            auth.parse_callback_query({"code": ["abc"], "state": ["bad"]}, "s1")
        with self.assertRaises(auth.AuthFlowError):
            auth.parse_callback_query({"error": ["access_denied"]}, "s1")

    def test_exchange_code_requires_refresh_token(self):
        seen = {}

        def transport(method, url, body, headers):
            seen["form"] = urllib.parse.parse_qs(body.decode())
            return 200, json.dumps(
                {"access_token": "a", "refresh_token": "r1"}
            ).encode()

        client = {"client_id": "cid", "client_secret": "cs"}
        tokens = auth.exchange_code(
            client, "code1", "http://127.0.0.1:9/", "verifier1",
            transport=transport,
        )
        self.assertEqual(tokens["refresh_token"], "r1")
        self.assertEqual(seen["form"]["code_verifier"], ["verifier1"])
        self.assertEqual(seen["form"]["grant_type"], ["authorization_code"])

        def no_refresh(method, url, body, headers):
            return 200, json.dumps({"access_token": "a"}).encode()

        with self.assertRaises(auth.AuthFlowError):
            auth.exchange_code(client, "c", "http://127.0.0.1:9/", "v",
                               transport=no_refresh)

    def test_load_client_config_and_write_token_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "client_secret.json"
            secret.write_text(json.dumps({
                "installed": {"client_id": "cid", "client_secret": "cs"},
                "project_id": "farm-proj",
            }), encoding="utf-8")
            client = auth.load_client_config(secret)
            self.assertEqual(client["project_id"], "farm-proj")

            token_path = Path(tmp) / "cfg" / "token.json"
            auth.write_token_file(token_path, client, "rt-9", "farm-proj")
            self.assertEqual(oct(token_path.stat().st_mode & 0o777), "0o600")
            data = json.loads(token_path.read_text(encoding="utf-8"))
            self.assertEqual(data["refresh_token"], "rt-9")
            self.assertEqual(data["project_id"], "farm-proj")
