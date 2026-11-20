"""Bundle format: build, read, validate, checksum.

A bundle is a plain JSON document so it can be reviewed, diffed and archived.
The journal stays in the database; files are transport only.

Layout (version 1)::

    {
      "format": "farm.audit-replay",
      "version": 1,
      "integrity": {"sha256": "..."},
      "source": {"version": "...", "exported_at": "..."},
      "seed": {"rows": [...], "fingerprint": {...}},
      "users": [...],
      "prelude": [...],
      "traces": [...],
      "skipped": [...]
    }
"""

import datetime
import hashlib
import json

FORMAT = "farm.audit-replay"
VERSION = 1


class BundleError(Exception):
    """The bundle is unreadable, unsupported or inconsistent."""


def canonical_json(doc: dict) -> str:
    """Stable JSON encoding used for checksums."""
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compute_sha256(doc: dict) -> str:
    """Checksum of *doc* excluding its own ``integrity`` member."""
    body = {key: value for key, value in doc.items() if key != "integrity"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def dumps(doc: dict) -> str:
    """Serialize a bundle for writing (pretty, UTF-8, checksum sealed)."""
    doc = dict(doc)
    doc["integrity"] = {"sha256": compute_sha256(doc)}
    return json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def load(path) -> dict:
    """Read and validate a bundle file."""
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
    except OSError as exc:
        raise BundleError(f"cannot read bundle: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BundleError(f"bundle is not valid JSON: {exc}") from exc
    validate(doc)
    return doc


def validate(doc: dict) -> None:
    """Raise :class:`BundleError` when *doc* is not a supported bundle."""
    if not isinstance(doc, dict):
        raise BundleError("bundle root must be a JSON object")
    if doc.get("format") != FORMAT:
        raise BundleError(
            f"unsupported bundle format {doc.get('format')!r} (expected {FORMAT!r})"
        )
    version = doc.get("version")
    if version != VERSION:
        raise BundleError(
            f"unsupported bundle version {version!r} (this build reads {VERSION})"
        )
    for section in ("seed", "users", "traces"):
        if section not in doc:
            raise BundleError(f"bundle is missing the {section!r} section")
    if not isinstance(doc.get("traces"), list):
        raise BundleError("bundle 'traces' must be a list")
    expected = (doc.get("integrity") or {}).get("sha256")
    if expected and expected != compute_sha256(doc):
        raise BundleError(
            "bundle checksum mismatch — the file was modified after export"
        )


def now_iso() -> str:
    """Current UTC timestamp in ISO-8601 (bundle metadata only)."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
