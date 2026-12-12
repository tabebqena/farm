"""Arabic (i18n) support tests: navigation keys, locale formats, catalog health."""

import re
from datetime import date
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.core.management import call_command
from django.test import RequestFactory, SimpleTestCase
from django.utils import formats, translation

from apps.app_base.money import display_currency_symbol
from apps.app_base.navigation import get_navigation_context, set_entity_navigation

CATALOG = Path(settings.BASE_DIR) / "locale" / "ar" / "LC_MESSAGES" / "django.po"


def parse_po(path):
    """Return ``[(msgid, [msgstr, ...]), ...]`` for a gettext catalog.

    Handles multi-line entries, plurals and obsolete blocks without a third
    party dependency (the project's test venv has no ``polib``).
    """
    entries = []
    block = []
    for raw in path.read_text(encoding="utf-8").splitlines() + [""]:
        if raw.strip() == "":
            if block:
                entries.append(_parse_block(block))
                block = []
            continue
        block.append(raw)
    return [entry for entry in entries if entry and entry[0]]


def _quoted(value):
    match = re.match(r'\s*"((?:[^"\\]|\\.)*)"\s*$', value)
    return match.group(1) if match else None


def _parse_block(lines):
    if any(line.startswith("#~") for line in lines):
        return None
    msgid, translations, current = [], {}, None
    for line in lines:
        if line.startswith("msgid "):
            current = "id"
            value = _quoted(line[6:])
            if value is not None:
                msgid.append(value)
        elif line.startswith("msgstr"):
            match = re.match(r"msgstr(?:\[(\d+)\])? ", line)
            if match:
                current = int(match.group(1) or 0)
                translations.setdefault(current, [])
                value = _quoted(line[match.end() - 1 :])
                if value is not None:
                    translations[current].append(value)
        elif line.startswith('"') and current is not None:
            value = _quoted(line)
            if value is None:
                continue
            if current == "id":
                msgid.append(value)
            else:
                translations[current].append(value)
    joined = "".join(msgid)
    if not joined:
        return None
    return joined, ["".join(part) for _, part in sorted(translations.items())]


class LocaleFormatTests(SimpleTestCase):
    def test_arabic_numbers_use_dot_decimal_and_comma_grouping(self):
        with translation.override("ar"):
            self.assertEqual(formats.number_format(1234.5, 2), "1234.50")
            self.assertEqual(
                formats.number_format(1234567.5, 2, force_grouping=True),
                "1,234,567.50",
            )

    def test_arabic_short_date_is_day_first(self):
        with translation.override("ar"):
            self.assertEqual(
                formats.date_format(date(2026, 12, 12), "SHORT_DATE_FORMAT"),
                "12/12/2026",
            )

    def test_arabic_month_name_is_translated(self):
        with translation.override("ar"):
            rendered = formats.date_format(date(2026, 12, 12), "DATE_FORMAT")
        self.assertIn("ديسمبر", rendered)

    def test_currency_symbol_follows_language(self):
        with translation.override("ar"):
            self.assertEqual(display_currency_symbol(), "ج.م")
        with translation.override("en"):
            self.assertEqual(display_currency_symbol(), "E£")

    def test_explicit_currency_symbol_still_wins(self):
        from apps.app_base.templatetags.money import money

        self.assertEqual(money(1, "$"), "$ 1.00")


class NavigationTranslationTests(SimpleTestCase):
    def test_related_links_carry_stable_keys(self):
        context = get_navigation_context(
            "operation_detail_view", {"pk": 1}
        )
        keys = [view["key"] for view in context["related_views"]]
        self.assertEqual(
            keys, ["source_entity", "destination_entity", "edit", "reverse"]
        )

    def test_navigation_title_translates(self):
        with translation.override("ar"):
            context = get_navigation_context("entity_list", {})
            self.assertEqual(str(context["title"]), "الكيانات")

    def test_entity_navigation_override_is_keyed(self):
        request = RequestFactory().get("/")
        entity = SimpleNamespace(
            entity_type="person",
            pk=7,
            get_display_name=lambda: "Ali",
        )
        set_entity_navigation(request, entity)
        overrides = request.navigation_overrides["related_urls"]
        self.assertIn("entity", overrides)


class CatalogHealthTests(SimpleTestCase):
    def test_every_entry_has_an_arabic_translation(self):
        entries = parse_po(CATALOG)
        self.assertTrue(entries, "Arabic catalog is missing or empty")
        empty = [msgid for msgid, msgs in entries if not any(m.strip() for m in msgs)]
        self.assertEqual(empty, [], "untranslated Arabic catalog entries")

    def test_placeholders_are_preserved(self):
        pattern = re.compile(r"%\([^)]+\)[sd]|%[sd]|\{[a-z_]+\}")
        broken = []
        for msgid, msgs in parse_po(CATALOG):
            expected = sorted(pattern.findall(msgid))
            for msg in msgs:
                if sorted(pattern.findall(msg)) != expected:
                    broken.append(msgid)
                    break
        self.assertEqual(broken, [], "translations with mismatched placeholders")


class I18nAuditCommandTests(SimpleTestCase):
    def test_catalog_is_complete(self):
        """The audit command must stay green: no empties, no uncatalogued strings."""
        out = StringIO()
        call_command("i18n_audit", "--strict", stdout=out)
        self.assertIn("Arabic catalog is complete", out.getvalue())


class TextareaDirectionTests(SimpleTestCase):
    """Free-text areas follow their content, not the page language."""

    def test_script_is_loaded_site_wide(self):
        base = Path(settings.BASE_DIR) / "templates" / "base.html"
        self.assertIn("js/textarea-direction.js", base.read_text(encoding="utf-8"))

    def test_script_handles_both_directions(self):
        script = (
            Path(settings.BASE_DIR) / "static" / "js" / "textarea-direction.js"
        ).read_text(encoding="utf-8")
        # Arabic-first flips to RTL, anything else to LTR.
        self.assertIn("'rtl'", script)
        self.assertIn("'ltr'", script)
        # Empty content must fall back to the page direction.
        self.assertIn("removeAttribute('dir')", script)

