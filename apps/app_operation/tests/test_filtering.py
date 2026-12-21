"""Unit tests for the shared operation-list filtering helpers.

These cover the pure parsing/scoring helpers in
:mod:`apps.app_operation.filtering`; the end-to-end list and export behaviour
is covered by the view tests in ``tests/views``.
"""

from decimal import Decimal

from django.test import RequestFactory, SimpleTestCase

from apps.app_operation.filtering import (
    DESCRIPTION_SIMILARITY_THRESHOLD,
    description_similarity,
    parse_filters,
)


def make_request(query=""):
    return RequestFactory().get(f"/operations/{query}")


class AmountFilterParsingTest(SimpleTestCase):
    """``amount_op`` + ``amount`` must both be present and valid to filter."""

    def parse(self, query=""):
        return parse_filters(make_request(query), available_types=set())

    def test_each_operator_parses_to_a_quantized_decimal(self):
        for operator in ("gt", "eq", "lt"):
            with self.subTest(operator=operator):
                filters = self.parse(f"?amount_op={operator}&amount=100.5")
                self.assertEqual(filters["amount_op"], operator)
                self.assertEqual(filters["amount"], Decimal("100.5000"))
                self.assertEqual(filters["amount_raw"], "100.5")

    def test_amount_without_operator_is_ignored(self):
        filters = self.parse("?amount=100")
        self.assertIsNone(filters["amount"])
        self.assertEqual(filters["amount_op"], "")

    def test_operator_without_amount_is_ignored(self):
        filters = self.parse("?amount_op=gt")
        self.assertIsNone(filters["amount"])
        self.assertEqual(filters["amount_op"], "gt")

    def test_unknown_operator_is_ignored(self):
        filters = self.parse("?amount_op=gte&amount=100")
        self.assertIsNone(filters["amount"])
        self.assertEqual(filters["amount_op"], "")

    def test_unparseable_amount_is_ignored_but_raw_is_kept(self):
        for bogus in ("abc", "1.2.3", "NaN", "Infinity", "1e999"):
            with self.subTest(bogus=bogus):
                filters = self.parse(f"?amount_op=gt&amount={bogus}")
                self.assertIsNone(filters["amount"])
                self.assertEqual(filters["amount_raw"], bogus)

    def test_equality_amount_is_quantized_to_the_money_quantum(self):
        filters = self.parse("?amount_op=eq&amount=100")
        self.assertEqual(filters["amount"], Decimal("100.0000"))
        filters = self.parse("?amount_op=eq&amount=100.123456")
        self.assertEqual(filters["amount"], Decimal("100.1235"))


class DescriptionFilterParsingTest(SimpleTestCase):
    """The description query is stored stripped, blank when absent."""

    def test_description_is_stripped(self):
        filters = parse_filters(
            make_request("?description=%20feed%20purchase%20"),
            available_types=set(),
        )
        self.assertEqual(filters["description"], "feed purchase")

    def test_missing_description_is_empty(self):
        filters = parse_filters(make_request(""), available_types=set())
        self.assertEqual(filters["description"], "")


class ShowReversedParsingTest(SimpleTestCase):
    """Reversed/reversal rows are hidden by default and opt-in via show_reversed."""

    def test_default_is_false(self):
        filters = parse_filters(make_request(""), available_types=set())
        self.assertFalse(filters["show_reversed"])

    def test_truthy_values_enable(self):
        for value in ("1", "true", "on", "yes"):
            with self.subTest(value=value):
                filters = parse_filters(
                    make_request(f"?show_reversed={value}"),
                    available_types=set(),
                )
                self.assertTrue(filters["show_reversed"])

    def test_falsy_values_stay_disabled(self):
        for value in ("0", "false", "off", "no", ""):
            with self.subTest(value=value):
                filters = parse_filters(
                    make_request(f"?show_reversed={value}"),
                    available_types=set(),
                )
                self.assertFalse(filters["show_reversed"])


class DescriptionSimilarityTest(SimpleTestCase):
    """Token-wise fuzzy scoring: phrases, typos, Arabic variants, misses."""

    def test_exact_phrase_scores_one(self):
        self.assertEqual(
            description_similarity("feed purchase", "Monthly feed purchase payment"),
            1.0,
        )

    def test_case_and_punctuation_are_folded(self):
        self.assertEqual(description_similarity("FEED, Purchase!", "feed purchase"), 1.0)

    def test_word_order_does_not_matter(self):
        self.assertEqual(
            description_similarity("purchase feed", "feed for the purchase"), 1.0
        )

    def test_typo_still_matches(self):
        score = description_similarity("feed purchse", "Feed purchase for cattle")
        self.assertGreaterEqual(score, DESCRIPTION_SIMILARITY_THRESHOLD)

    def test_single_typo_word_matches(self):
        score = description_similarity("invoce payment", "Invoice payment received")
        self.assertGreaterEqual(score, DESCRIPTION_SIMILARITY_THRESHOLD)

    def test_unrelated_text_scores_below_threshold(self):
        score = description_similarity("zzzzqq", "Monthly feed purchase payment")
        self.assertLess(score, DESCRIPTION_SIMILARITY_THRESHOLD)

    def test_empty_inputs_score_zero(self):
        self.assertEqual(description_similarity("", "feed"), 0.0)
        self.assertEqual(description_similarity("feed", ""), 0.0)
        self.assertEqual(description_similarity("feed", None), 0.0)
        self.assertEqual(description_similarity(None, None), 0.0)

    def test_arabic_letter_variants_match(self):
        # ة/ه and ي/ى variants of the same words must still match.
        score = description_similarity("علف ماشيه", "شراء علف ماشية اليوم")
        self.assertGreaterEqual(score, DESCRIPTION_SIMILARITY_THRESHOLD)

    def test_arabic_diacritics_are_ignored(self):
        score = description_similarity("علف", "عَلَف للماشية")
        self.assertEqual(score, 1.0)

    def test_partial_word_containment_helps(self):
        score = description_similarity("invoice", "the invoicing was delayed")
        self.assertGreaterEqual(score, DESCRIPTION_SIMILARITY_THRESHOLD)
