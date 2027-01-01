"""Near-duplicate step 2 ("Possible repeat") using word shingles and labelled identity."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.reference import load_text_similarity_settings
from sds_core.runtime.repeats.identity import page_identity_values
from sds_core.runtime.repeats.similar_files import (
    find_possible_repeat,
    same_identity,
    similarity,
    word_shingles,
)
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import JudgingModel, with_others
from tests.test_kits import MAKER, _reply

TODAY = date(2026, 12, 13)
POSSIBLE_REPEAT = "Possible repeat"
CHECK = "possible_repeat_check"


def _make_16_section_sds(
    *,
    product: str = "Quor Cleaner",
    code: str = "QC-100",
    sds_no: str = "SDS-100",
    rev_date: str = "01/25/2024",
    supplier: str = MAKER,
    flash_point: str = "93 C",
    include_labels: bool = True,
    extra_body: str = "",
) -> list[str]:
    labels = (
        f"Product name: {product}\n"
        f"Product code: {code}\n"
        f"SDS No: {sds_no}\n"
        f"Revision date: {rev_date}\n"
        f"Supplier: {supplier}\n"
        if include_labels
        else f"{product} {code} {sds_no} {rev_date} {supplier}\n"
    )
    p1 = (
        "SAFETY DATA SHEET\n"
        f"{labels}"
        "1. IDENTIFICATION\n"
        "Recommended use: Industrial surface cleaning solution for metal and glass equipment.\n"
        "Restrictions on use: Do not mix with strong oxidizing agents or concentrated acids.\n"
        "2. HAZARD(S) IDENTIFICATION\n"
        "Classification: Eye irritation Category 2A; Skin irritation Category 2.\n"
        "Signal word: Warning. Causes serious eye irritation and mild skin irritation upon prolonged contact.\n"
        "3. COMPOSITION / INFORMATION ON INGREDIENTS\n"
        "Mixture containing non-ionic surfactant 10-15 percent and buffered aqueous carrier balance.\n"
        "4. FIRST-AID MEASURES\n"
        "Eye contact: Rinse cautiously with water for at least fifteen minutes and remove contact lenses.\n"
        "Skin contact: Wash thoroughly with plenty of soap and water; seek medical attention if irritation persists.\n"
        "5. FIRE-FIGHTING MEASURES\n"
        "Suitable extinguishing media: Water spray, dry chemical powder, carbon dioxide or alcohol-resistant foam.\n"
        "6. ACCIDENTAL RELEASE MEASURES\n"
        "Personal precautions: Wear protective gloves and safety glasses; ventilate enclosed work areas.\n"
        "Environmental precautions: Prevent entry into drains, sewers, surface water and groundwater.\n"
        "7. HANDLING AND STORAGE\n"
        "Handling: Avoid breathing mist or vapor; wash hands thoroughly after handling containers.\n"
        "Storage: Keep container tightly closed in a cool, dry and well-ventilated storage area.\n"
        "8. EXPOSURE CONTROLS / PERSONAL PROTECTION\n"
        "Engineering controls: Use local exhaust ventilation where mist or spray may be generated.\n"
    )
    p2 = (
        f"{labels}"
        "9. PHYSICAL AND CHEMICAL PROPERTIES\n"
        f"Appearance: Clear colorless liquid. Odor: Mild characteristic odor. Flash point: {flash_point}.\n"
        "Boiling point: 100 degrees Celsius. Relative density: 1.04 at 20 degrees Celsius. Soluble in water.\n"
        "10. STABILITY AND REACTIVITY\n"
        "Reactivity: Stable under normal ambient storage and handling conditions.\n"
        "Incompatible materials: Strong acids, strong bases and strong oxidizing chemicals.\n"
        "11. TOXICOLOGICAL INFORMATION\n"
        "Acute oral toxicity: Estimated LD50 rat greater than 2000 mg per kg body weight.\n"
        "12. ECOLOGICAL INFORMATION\n"
        "Ecotoxicity: Not classified as acutely hazardous to aquatic life under normal dilution conditions.\n"
        "13. DISPOSAL CONSIDERATIONS\n"
        "Waste disposal: Dispose of contents and container in accordance with local and national regulations.\n"
        "14. TRANSPORT INFORMATION\n"
        "DOT / IMDG / IATA: Not regulated as dangerous goods for road, sea or air transport.\n"
        "15. REGULATORY INFORMATION\n"
        "OSHA 29 CFR 1910.1200 (United States). All components are listed on the national chemical inventory.\n"
        "16. OTHER INFORMATION\n"
        "Prepared for industrial safety compliance review. End of safety data sheet.\n"
        f"{extra_body}"
    )
    return [p1, p2]


def _make_pdf(path: Path, pages: list[str], *, title: str = "") -> Path:
    pdf = canvas.Canvas(str(path), pagesize=letter)
    pdf.setTitle(title or path.name)
    for text in pages:
        for row, line in enumerate(text.splitlines()):
            pdf.drawString(54, 740 - 13 * row, line)
        pdf.showPage()
    pdf.save()
    return path


def _ready_reply(title: str, rev: str = "01/25/2024") -> str:
    def val(value: str | None, quote: str | None = None, page: int = 1) -> dict:
        return {
            "value": value,
            "as_written": value,
            "page": page if value else None,
            "quote": quote or value,
            "basis": "explicit",
        }

    return json.dumps(
        {
            "doc_type": "SDS",
            "title": val(title, f"Product name: {title}"),
            "manufacturers": [],
            "suppliers": [val(MAKER, f"Supplier: {MAKER}")],
            "languages": [val("English")],
            "jurisdiction": val("United States", "OSHA 29 CFR 1910.1200 (United States)", page=2),
            "jurisdiction_source": "section15_or_top",
            "revision_date": val(rev, f"Revision date: {rev}"),
            "version_number": val(None),
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }
    )


class SimilarFilesUnitTests(unittest.TestCase):
    def test_word_shingles_similarity_and_same_identity(self) -> None:
        base_pages = [{"page": i, "type": "text", "text": t} for i, t in enumerate(_make_16_section_sds(), 1)]
        edit_pages = [{"page": i, "type": "text", "text": t} for i, t in enumerate(_make_16_section_sds(flash_point="115 C"), 1)]
        merged_pages = [
            {"page": i, "type": "text", "text": t}
            for i, t in enumerate(_make_16_section_sds() + _make_16_section_sds(product="Second Chem", code="SC-2", sds_no="SDS-200"), 1)
        ]

        s_base = word_shingles(base_pages)
        s_edit = word_shingles(edit_pages)
        s_merged = word_shingles(merged_pages)
        assert s_base is not None and s_edit is not None and s_merged is not None
        sim_edit = similarity(s_base, s_edit)
        sim_merged = similarity(s_base, s_merged)
        self.assertGreaterEqual(sim_edit, 0.97)
        self.assertLess(sim_edit, 1.0)
        self.assertLess(sim_merged, 0.97)

        id_base = page_identity_values(base_pages)
        id_edit = page_identity_values(edit_pages)
        self.assertTrue(same_identity(id_base, id_edit))

        # Disjoint kind -> not same
        id_rev_changed = page_identity_values(
            [{"page": i, "type": "text", "text": t} for i, t in enumerate(_make_16_section_sds(rev_date="09/15/2025"), 1)]
        )
        self.assertFalse(same_identity(id_base, id_rev_changed))

        # Fail-safe: no shared kind shown by both -> not same
        empty_id = {"products": frozenset(), "identifiers": frozenset(), "revisions": frozenset(), "versions": frozenset(), "companies_by_role": {}}
        self.assertFalse(same_identity(id_base, empty_id))

        # Scan / short pages -> None
        self.assertIsNone(word_shingles([{"page": 1, "type": "scan", "text": ""}]))
        self.assertIsNone(word_shingles([{"page": 1, "type": "text", "text": "short text only"}]))

    def test_reference_loader_rejects_bad_settings(self) -> None:
        settings = load_text_similarity_settings()
        self.assertEqual(settings["shingle_words"], 5)
        self.assertAlmostEqual(settings["min_similarity"], 0.97)
        self.assertEqual(settings["min_words"], 200)
        for bad in (
            {"shingle_words": 0, "min_similarity": 0.97, "min_words": 200},
            {"shingle_words": True, "min_similarity": 0.97, "min_words": 200},
            {"shingle_words": 5, "min_similarity": 0.0, "min_words": 200},
            {"shingle_words": 5, "min_similarity": 1.2, "min_words": 200},
            {"shingle_words": 5, "min_similarity": 0.97, "min_words": "200"},
        ):
            with tempfile.TemporaryDirectory() as tmp:
                ref_dir = Path(tmp)
                (ref_dir / "text_similarity.json").write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_text_similarity_settings(ref_dir)

    def test_find_possible_repeat_skips_exact_match_and_keeps_first_original(self) -> None:
        seen: list = []
        p_orig = [{"page": i, "type": "text", "text": t} for i, t in enumerate(_make_16_section_sds(), 1)]
        p_copy = [{"page": i, "type": "text", "text": t} for i, t in enumerate(_make_16_section_sds(flash_point="110 C"), 1)]
        e1 = {"file_number": 1, "file_hash": "h1", "path": "orig.pdf"}
        e2 = {"file_number": 2, "file_hash": "h2", "path": "copy.pdf"}
        e_same = {"file_number": 3, "file_hash": "h3", "path": "exact.pdf"}
        self.assertIsNone(find_possible_repeat(e1, word_shingles(p_orig), page_identity_values(p_orig), seen))
        match = find_possible_repeat(e2, word_shingles(p_copy), page_identity_values(p_copy), seen)
        self.assertIsNotNone(match)
        self.assertEqual(match[0]["file_number"], 1)
        # The same words under another text hash (reordered or repeated pages) are flagged too.
        # Identical cleaned text is step 1's job and never reaches this function unmarked.
        same = find_possible_repeat(e_same, word_shingles(p_orig), page_identity_values(p_orig), seen)
        self.assertEqual((same[0]["file_number"], same[1]), (1, 1.0))


class PossibleRepeatPipelineTests(unittest.TestCase):

    def test_changed_revision_sibling_different_sds_and_merged_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_orig = _make_pdf(root / "orig.pdf", _make_16_section_sds())
            p_rev = _make_pdf(root / "rev_changed.pdf", _make_16_section_sds(rev_date="06/30/2025"))
            p_sib = _make_pdf(root / "sibling.pdf", _make_16_section_sds(product="Quor Ultra", code="QU-200"))
            p_diff = _make_pdf(
                root / "different.pdf",
                _make_16_section_sds(
                    product="Zeta Acid",
                    code="ZA-900",
                    sds_no="SDS-900",
                    extra_body=" ".join(f"Unique hazard paragraph word{i}" for i in range(90)),
                ),
            )
            p_merged = _make_pdf(
                root / "merged.pdf",
                _make_16_section_sds() + _make_16_section_sds(product="Other Chem", code="OC-2", sds_no="SDS-200"),
            )
            replies = [
                _reply("Quor Cleaner", "01/25/2024"),
                _reply("Quor Cleaner", "06/30/2025"),
                _reply("Quor Ultra", "01/25/2024"),
                _reply("Zeta Acid", "01/25/2024"),
                with_others(_reply("Quor Cleaner", "01/25/2024"), (1, 2), (3, 4)),
                _reply("Other Chem", "01/25/2024"),
            ]
            recs = run_extraction(
                [p_orig, p_rev, p_sib, p_diff, p_merged],
                JudgingModel(replies),
                run_dir=root / "run",
                run_id="t159_neg",
                today=TODAY,

            )
            self.assertEqual(len(recs), 6)
            for rec in recs:
                self.assertNotEqual(rec.get("case_type"), POSSIBLE_REPEAT)
                self.assertEqual(
                    [o for o in rec.get("review_origins") or [] if o.get("check") == CHECK],
                    [],
                )

    def test_no_labelled_identity_and_short_file_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = _make_pdf(root / "unlabelled_1.pdf", _make_16_section_sds(include_labels=False, flash_point="93 C"))
            p2 = _make_pdf(root / "unlabelled_2.pdf", _make_16_section_sds(include_labels=False, flash_point="115 C"))
            p_short1 = _make_pdf(root / "short1.pdf", ["SAFETY DATA SHEET\nProduct name: Short\nSupplier: Examplo\n1. IDENTIFICATION"])
            p_short2 = _make_pdf(root / "short2.pdf", ["SAFETY DATA SHEET\nProduct name: Short\nSupplier: Examplo\n1. IDENTIFICATION\nFlash: 10 C"])
            recs = run_extraction(
                [p1, p2, p_short1, p_short2],
                JudgingModel([_reply("Quor Cleaner", "01/25/2024")] * 4),
                run_dir=root / "run",
                run_id="t159_nolab",
                today=TODAY,

            )
            self.assertEqual(len(recs), 4)
            for rec in recs:
                self.assertNotEqual(rec.get("case_type"), POSSIBLE_REPEAT)

    def test_three_files_a_a_prime_a_double_prime_both_name_a(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pa = _make_pdf(root / "A.pdf", _make_16_section_sds(flash_point="93 C"))
            pa1 = _make_pdf(root / "A_prime.pdf", _make_16_section_sds(flash_point="110 C"))
            pa2 = _make_pdf(root / "A_double.pdf", _make_16_section_sds(flash_point="125 C"))
            recs = run_extraction(
                [pa, pa1, pa2],
                JudgingModel([_reply("Quor Cleaner", "01/25/2024")] * 3),
                run_dir=root / "run",
                run_id="t159_three",
                today=TODAY,

            )
            self.assertEqual([r.get("case_type") for r in recs], [None, POSSIBLE_REPEAT, POSSIBLE_REPEAT])
            self.assertIn("Possible duplicate of A.pdf (text similarity", " ".join(recs[1]["doubts"]))
            self.assertIn("Possible duplicate of A.pdf (text similarity", " ".join(recs[2]["doubts"]))

    def test_exact_step1_copy_is_not_also_flagged_as_possible_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = _make_pdf(root / "first.pdf", _make_16_section_sds(), title="Title One")
            p2 = _make_pdf(root / "step1_copy.pdf", _make_16_section_sds(), title="Title Two")
            recs = run_extraction(
                [p1, p2],
                JudgingModel([_reply("Quor Cleaner", "01/25/2024")]),
                run_dir=root / "run",
                run_id="t159_step1",
                today=TODAY,

            )
            self.assertEqual([r.get("case_type") for r in recs], [None, "Repeat"])
            self.assertEqual([o for o in recs[1]["review_origins"] if o.get("check") == CHECK], [])


if __name__ == "__main__":
    unittest.main()
