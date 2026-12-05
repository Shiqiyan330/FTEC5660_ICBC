import importlib.util
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from case_security import CasePolicy, PolicyError
from case_security.page_review import review_page_image


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Page review uses the optional layout dependency")
class PageReviewTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image

        self.policy = CasePolicy("visual-fixture", Path.cwd(), ())
        self.executable = Path(sys.executable).resolve()
        image = Image.new("RGB", (200, 100), "white")
        pixels = io.BytesIO()
        image.save(pixels, format="PNG")
        self.png = pixels.getvalue()

    def _record(self, text, confidence="96", left=15, top=15, width=85, height=20):
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        row = f"5\t1\t1\t1\t1\t1\t{left}\t{top}\t{width}\t{height}\t{confidence}\t{text}\n"
        return (header + row).encode()

    @patch("case_security.page_review.subprocess.run")
    def test_detected_contact_gets_opaque_preview_but_still_requires_review(self, ocr):
        from PIL import Image

        ocr.return_value = subprocess.CompletedProcess([], 0, self._record("review-team@example.test"), b"")
        screened = review_page_image(self.png, self.policy, executable=self.executable)
        self.assertEqual(screened.masked_lines, 1)
        self.assertEqual(screened.ocr_lines, 1)
        self.assertTrue(screened.requires_human_review)
        with Image.open(io.BytesIO(screened.image)) as image:
            self.assertEqual(image.getpixel((20, 20)), (0, 0, 0))
            self.assertEqual(image.getpixel((130, 20)), (255, 255, 255))
        self.assertNotIn("review-team", repr(screened))

    @patch("case_security.page_review.subprocess.run")
    def test_missing_partial_or_uncertain_ocr_goes_to_review(self, ocr):
        cases = [
            (self._record("text", confidence="40"), b"", "image_ocr_low_confidence"),
            (self._record("text", left=190), b"", "image_ocr_unavailable"),
            (self._record("text"), b"Error opening data file", "image_ocr_unavailable"),
            (self._record("valid text") + b"5\t1\t1\t1\t2\t1\t60\t30\t85\t20\t95\n", b"", "image_ocr_unavailable"),
            (b"", b"", "image_ocr_empty"),
        ]
        for stdout, stderr, code in cases:
            with self.subTest(code=code):
                ocr.return_value = subprocess.CompletedProcess([], 0, stdout, stderr)
                with self.assertRaisesRegex(PolicyError, f"^{code}$"):
                    review_page_image(self.png, self.policy, executable=self.executable)

    @patch("case_security.page_review.subprocess.run")
    def test_clean_ocr_is_not_image_egress_approval(self, ocr):
        ocr.return_value = subprocess.CompletedProcess([], 0, self._record("clean title"), b"")
        screened = review_page_image(self.png, self.policy, executable=self.executable)
        self.assertEqual(screened.masked_lines, 0)
        self.assertTrue(screened.requires_human_review)
        with self.assertRaises(PolicyError):
            self.policy.approve_model_payload("https://example.test", "visual", [screened.image])


if __name__ == "__main__":
    unittest.main()
