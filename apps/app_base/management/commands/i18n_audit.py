"""Audit the Arabic catalog against the current source tree.

Reports:
- catalog entries with an empty translation (including every plural form);
- gettext-wrapped source strings that are missing from the catalog, which is
  what ``makemessages`` should have picked up (run it first).

Exits non-zero with ``--strict`` so it can guard a release.
"""

import ast
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

TRANSLATION_FUNCTIONS = {
    "_",
    "gettext",
    "gettext_lazy",
    "ngettext",
    "ngettext_lazy",
    "pgettext",
    "pgettext_lazy",
    "npgettext",
    "npgettext_lazy",
}
SKIP_DIRS = {
    ".venv",
    ".git",
    "__pycache__",
    "migrations",
    "tests",
    "docs",
    "htmlcov",
    "tmp",
    "static",
    "media",
}
TRANS_RE = re.compile(
    r"{%\s*(?:trans|translate)\s+(['\"])(?:\\.|(?!\1).)*\1", re.S
)
BLOCK_RE = re.compile(
    r"{%\s*(?:blocktrans|blocktranslate)[^%]*%}(.*?)"
    r"{%\s*end(?:blocktrans|blocktranslate)\s*%}",
    re.S,
)
VARIABLE_RE = re.compile(r"{{.*?}}", re.S)
TAG_RE = re.compile(r"{%.*?%}", re.S)


def parse_catalog(path):
    """Return ``{msgid: [msgstr, ...]}`` for a gettext ``.po`` file."""
    catalog = {}
    block = []

    def flush():
        if not block:
            return
        text = "\n".join(block)
        block.clear()
        if text.lstrip().startswith("#~") or "msgid" not in text:
            return
        msgid = _join(_directive(text, "msgid"))
        if not msgid:
            return
        values = re.findall(r'^msgstr(?:\[\d+\])? ((?:"(?:[^"\\]|\\.)*"\s*)+)', text, re.M)
        catalog[msgid] = [
            "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', value)) for value in values
        ] or [""]

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            flush()
            continue
        block.append(line)
    flush()
    return catalog


def _directive(text, name):
    match = re.search(
        r'^%s ((?:"(?:[^"\\]|\\.)*"\s*)+)' % name, text, re.M
    )
    return match.group(1) if match else ""


def _join(value):
    raw = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', value))
    return (
        raw.replace("\\n", "\n")
        .replace('\\"', '"')
        .replace("\\\\", "\\")
    )


def normalize(text):
    """Collapse gettext and template placeholders to one token for comparison."""
    text = re.sub(r"%\([^)]+\)[sd]", "%s", text)
    return text


def python_strings(path):
    """Yield gettext-wrapped literal strings from a Python module."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name not in TRANSLATION_FUNCTIONS:
            continue
        args = node.args[1:] if name.startswith("p") else node.args
        for arg in args[:2]:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value


def template_strings(path):
    """Yield strings wrapped by ``trans`` / ``blocktrans`` in a template."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    text = re.sub(r"{#.*?#}", "", text, flags=re.S)
    text = re.sub(
        r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}", "", text, flags=re.S
    )
    for match in TRANS_RE.finditer(text):
        yield ast.literal_eval(match.group(0)[match.group(0).index(match.group(1)):])
    for match in BLOCK_RE.finditer(text):
        singular = re.split(r"{%\s*plural\s*%}", match.group(1))[0]
        body = VARIABLE_RE.sub("%(var)s", singular)
        body = TAG_RE.sub("", body)
        yield " ".join(body.split())


class Command(BaseCommand):
    help = "Audit the Arabic catalog (missing translations and uncatalogued strings)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Exit non-zero when a gap is found (use in release checks).",
        )

    def handle(self, *args, **options):
        base = Path(settings.BASE_DIR)
        catalog = parse_catalog(base / "locale" / "ar" / "LC_MESSAGES" / "django.po")

        untranslated = [
            msgid for msgid, values in catalog.items() if not any(v.strip() for v in values)
        ]

        sources = set()
        for path in base.rglob("*.py"):
            if set(path.relative_to(base).parts) & SKIP_DIRS:
                continue
            sources.update(python_strings(path))
        for path in base.rglob("*.html"):
            if set(path.relative_to(base).parts) & SKIP_DIRS:
                continue
            sources.update(template_strings(path))

        known = {normalize(msgid) for msgid in catalog}
        uncatalogued = sorted(
            s for s in sources if s and normalize(s) not in known
        )

        if untranslated:
            self.stdout.write(self.style.ERROR(f"Untranslated entries ({len(untranslated)}):"))
            for msgid in sorted(untranslated):
                self.stdout.write(f"  {msgid[:100]!r}")
        if uncatalogued:
            self.stdout.write(
                self.style.WARNING(f"Source strings missing from the catalog ({len(uncatalogued)}):")
            )
            for text in uncatalogued:
                self.stdout.write(f"  {text[:100]!r}")
        if not untranslated and not uncatalogued:
            self.stdout.write(self.style.SUCCESS("Arabic catalog is complete."))

        if options["strict"] and (untranslated or uncatalogued):
            raise CommandError("Arabic catalog has gaps; run makemessages/translate first.")
