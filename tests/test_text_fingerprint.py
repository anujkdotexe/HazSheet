"""The cleaned-text fingerprint of a file's pages (pure functions, made-up text only)."""

from __future__ import annotations

import unittest

from sds_core.read import text_fingerprint as tf

BODY = (
    "Safety data sheet for a made-up cleaner called Quor. Product name: Quor Cleaner. "
    "Manufacturer: Example Chemical Co. Revision date: 01/25/2024. Section 2 hazards: none known. "
    "Section 3 composition: water and a made-up surfactant. Section 4 first aid: rinse with water."
)


def _text_page(number: int, text: str) -> dict:
    return {"page": number, "type": "text", "text": text}


def _pages(*texts: str) -> list[dict]:
    return [_text_page(i, t) for i, t in enumerate(texts, 1)]


_LINES = "one\ntwo\nthree\nfour\nfive\nsix"
_LINES_CLEAN = "onetwothreefourfivesix"


class CleanTextTests(unittest.TestCase):
    def test_whitespace_runs_case_and_line_breaks_are_removed(self) -> None:
        self.assertEqual(tf.clean_page_text("Product  Name:\r\n  Quor\tCleaner"), "productname:quorcleaner")

    def test_unicode_is_folded_to_nfkc(self) -> None:
        self.assertEqual(tf.clean_page_text("ＡＢＣ\u00a0ﬁne"), "abcfine")

    def test_standalone_page_number_lines_are_removed(self) -> None:
        for line in ("Page 3 of 12", "page 3", "PAGE 3/12", "Page  3", "3/12", "3 of 12", "Page 3 of 12 "):
            with self.subTest(line=line):
                self.assertEqual(tf.clean_page_text(f"alpha\n{line}\nbeta"), "alphabeta")
                self.assertEqual(tf.clean_page_text(f"{_LINES}\n{line}\n{_LINES}"), _LINES_CLEAN * 2)  # also mid-page

    def test_a_lone_number_is_removed_only_in_the_first_or_last_lines_of_a_page(self) -> None:
        for line in ("7", "  12  ", "123"):
            with self.subTest(line=line):
                self.assertEqual(tf.clean_page_text(f"{line}\n{_LINES}"), _LINES_CLEAN)  # first line
                self.assertEqual(tf.clean_page_text(f"{_LINES}\n{line}"), _LINES_CLEAN)  # last line
                self.assertEqual(tf.clean_page_text(f"{_LINES}\n{line}\n\n"), _LINES_CLEAN)  # blank lines do not count
                self.assertNotEqual(tf.clean_page_text(f"{_LINES}\n{line}\n{_LINES}"), _LINES_CLEAN * 2)  # a table cell

    def test_a_lone_number_in_the_middle_is_content_so_a_changed_cell_changes_the_text(self) -> None:
        self.assertNotEqual(
            tf.clean_page_text(f"{_LINES}\n30\n{_LINES}"), tf.clean_page_text(f"{_LINES}\n35\n{_LINES}")
        )

    def test_page_number_text_inside_a_longer_line_stays(self) -> None:
        for line in ("Page 3 of 12 Example Co", "Example Co - Page 3 of 12", "Section 3", "pH 7", "3.5", "2024", "1234"):
            with self.subTest(line=line):
                self.assertNotEqual(tf.clean_page_text(f"alpha\n{line}\nbeta"), "alphabeta")

    def test_nothing_else_is_removed(self) -> None:
        self.assertEqual(tf.clean_page_text("Header: Example Co.\nBody, with punctuation (and brackets)!"),
                         "header:exampleco.body,withpunctuation(andbrackets)!")

    def test_empty_text_gives_empty(self) -> None:
        self.assertEqual(tf.clean_page_text(""), "")
        self.assertEqual(tf.clean_page_text(None), "")  # type: ignore[arg-type]


class FingerprintTests(unittest.TestCase):
    def test_same_text_with_other_spacing_and_page_numbers_gives_one_fingerprint(self) -> None:
        first = _pages(f"{BODY}\nPage 1 of 2", f"{BODY} two\nPage 2 of 2")
        second = _pages(f"  {BODY.replace('. ', '.\n')}\n1/3", f"{BODY}   two\n\n2")
        self.assertIsNotNone(tf.text_fingerprint(first))
        self.assertEqual(tf.text_fingerprint(first), tf.text_fingerprint(second))

    def test_one_changed_word_gives_another_fingerprint(self) -> None:
        self.assertNotEqual(
            tf.text_fingerprint(_pages(BODY)), tf.text_fingerprint(_pages(BODY.replace("water", "oil", 1)))
        )

    def test_a_changed_digit_in_a_longer_line_gives_another_fingerprint(self) -> None:
        self.assertNotEqual(
            tf.text_fingerprint(_pages(BODY)), tf.text_fingerprint(_pages(BODY.replace("01/25/2024", "01/26/2024")))
        )

    def test_page_boundaries_count(self) -> None:
        half = len(BODY) // 2
        one_page = _pages(BODY)
        two_pages = _pages(BODY[:half], BODY[half:])
        self.assertNotEqual(tf.text_fingerprint(one_page), tf.text_fingerprint(two_pages))

    def test_page_order_counts(self) -> None:
        self.assertNotEqual(
            tf.text_fingerprint(_pages(BODY, f"{BODY} two")), tf.text_fingerprint(_pages(f"{BODY} two", BODY))
        )

    def test_too_little_text_gives_none(self) -> None:
        short = "Product name: Quor Cleaner. Manufacturer: Example Chemical Co."
        self.assertLess(len(tf.clean_page_text(short)), tf.min_cleaned_chars())
        self.assertIsNone(tf.text_fingerprint(_pages(short)))

    def test_exactly_the_minimum_counts(self) -> None:
        minimum = tf.min_cleaned_chars()
        self.assertIsNotNone(tf.text_fingerprint(_pages("a" * minimum)))
        self.assertIsNone(tf.text_fingerprint(_pages("a" * (minimum - 1))))

    def test_no_pages_gives_none(self) -> None:
        self.assertIsNone(tf.text_fingerprint([]))

    def test_a_scan_page_without_ocr_text_gives_none_for_the_whole_file(self) -> None:
        pages = [*_pages(BODY), {"page": 2, "type": "scan", "text": ""}]
        self.assertIsNone(tf.text_fingerprint(pages))

    def test_a_doubtful_page_gives_none_even_with_a_little_text(self) -> None:
        pages = [*_pages(BODY), {"page": 2, "type": "doubtful", "text": "x y z"}]
        self.assertIsNone(tf.text_fingerprint(pages))



    def test_the_fingerprint_is_a_hex_string(self) -> None:
        value = tf.text_fingerprint(_pages(BODY))
        self.assertRegex(value or "", r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
