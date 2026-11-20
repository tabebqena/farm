"""Tests for the bundle file format (``apps.app_replay.bundle``)."""

import datetime
import json
import tempfile

from django.test import SimpleTestCase

from apps.app_replay import bundle


def sample_doc(**overrides):
    doc = {
        "format": bundle.FORMAT,
        "version": bundle.VERSION,
        "seed": {"rows": [], "fingerprint": {}},
        "users": [],
        "traces": [],
    }
    doc.update(overrides)
    return doc


class ChecksumTests(SimpleTestCase):
    def test_integrity_is_excluded_from_its_own_checksum(self):
        doc = sample_doc()
        first = bundle.compute_sha256(doc)
        doc["integrity"] = {"sha256": "not-the-real-one"}
        self.assertEqual(bundle.compute_sha256(doc), first)

    def test_dumps_seals_the_document(self):
        payload = bundle.dumps(sample_doc())
        restored = json.loads(payload)
        self.assertEqual(
            restored["integrity"]["sha256"], bundle.compute_sha256(restored)
        )
        self.assertTrue(payload.endswith("\n"))

    def test_canonical_json_is_stable(self):
        self.assertEqual(
            bundle.canonical_json({"b": 1, "a": 2}),
            bundle.canonical_json({"a": 2, "b": 1}),
        )


class LoadTests(SimpleTestCase):
    def _write(self, payload):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        handle.write(payload)
        handle.close()
        return handle.name

    def test_round_trip(self):
        path = self._write(bundle.dumps(sample_doc()))
        doc = bundle.load(path)
        self.assertEqual(doc["format"], bundle.FORMAT)

    def test_missing_file(self):
        with self.assertRaises(bundle.BundleError):
            bundle.load("/nonexistent/bundle.json")

    def test_invalid_json(self):
        path = self._write("{not json")
        with self.assertRaises(bundle.BundleError):
            bundle.load(path)

    def test_tampered_bundle_is_rejected(self):
        payload = json.loads(bundle.dumps(sample_doc(users=[{"username": "a"}])))
        payload["users"].append({"username": "intruder"})
        path = self._write(json.dumps(payload))
        with self.assertRaises(bundle.BundleError):
            bundle.load(path)


class ValidateTests(SimpleTestCase):
    def test_root_must_be_an_object(self):
        with self.assertRaises(bundle.BundleError):
            bundle.validate([])

    def test_format_is_checked(self):
        with self.assertRaises(bundle.BundleError):
            bundle.validate(sample_doc(format="other"))

    def test_version_is_checked(self):
        with self.assertRaises(bundle.BundleError):
            bundle.validate(sample_doc(version=999))

    def test_required_sections(self):
        for section in ("seed", "users", "traces"):
            doc = sample_doc()
            del doc[section]
            with self.assertRaises(bundle.BundleError):
                bundle.validate(doc)

    def test_traces_must_be_a_list(self):
        with self.assertRaises(bundle.BundleError):
            bundle.validate(sample_doc(traces={}))

    def test_now_iso_is_aware(self):
        moment = datetime.datetime.fromisoformat(bundle.now_iso())
        self.assertIsNotNone(moment.tzinfo)
