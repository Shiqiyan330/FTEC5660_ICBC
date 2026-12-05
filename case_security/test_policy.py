import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from case_security import CaseLimits, CasePolicy, PolicyError, ReviewedText, local_scan


ENDPOINT = "https://models.example.test/v1"


class CasePolicyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(gettempdir()) / f"case-security-test-{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(self.remove_fixtures)
        self.events = []

    def remove_fixtures(self):
        for fixture in self.root.iterdir():
            fixture.unlink()
        self.root.rmdir()

    def policy(self, allowed_files=(), **settings):
        return CasePolicy("case-public", self.root, allowed_files, audit=self.events.append, **settings)

    def assert_blocked(self, reason, callback, *args):
        with self.assertRaises(PolicyError) as caught:
            callback(*args)
        self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(str(caught.exception), reason)

    def workbook(self, path, relationship=""):
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("xl/workbook.xml", "<workbook/>")
            archive.writestr("xl/_rels/workbook.xml.rels", f"<Relationships>{relationship}</Relationships>")

    def test_read_pdf_only_from_registered_paths(self):
        (self.root / "allowed.pdf").write_bytes(b"%PDF-1.7\n")
        (self.root / "other.pdf").write_bytes(b"%PDF-1.7\n")
        policy = self.policy(["allowed.pdf"])
        self.assertEqual(policy.read_file("allowed.pdf"), b"%PDF-1.7\n")
        self.assert_blocked("file_not_authorized", policy.read_file, "other.pdf")
        self.assert_blocked("invalid_file_reference", policy.read_file, "../allowed.pdf")
        self.assert_blocked("invalid_file_reference", policy.read_file, str(self.root / "allowed.pdf"))
        self.assert_blocked("invalid_file_reference", policy.read_file, "allowed.pdf:metadata")

    def test_input_size_and_document_signature(self):
        (self.root / "large.pdf").write_bytes(b"%PDF-1.7\n1234567890")
        (self.root / "fake.pdf").write_bytes(b"not pdf")
        policy = self.policy(["large.pdf", "fake.pdf"], limits=CaseLimits(max_file_bytes=10))
        self.assert_blocked("file_size_limit", policy.read_file, "large.pdf")
        self.assert_blocked("invalid_document", policy.read_file, "fake.pdf")

    def test_document_package_preflight_and_external_relationship(self):
        self.workbook(self.root / "clean.xlsx")
        self.workbook(
            self.root / "link.xlsx", '<Relationship Target="https://example.test" TargetMode="External"/>',
        )
        policy = self.policy(["clean.xlsx", "link.xlsx"])
        self.assertTrue(policy.read_file("clean.xlsx").startswith(b"PK"))
        self.assert_blocked("unsupported_document_content", policy.read_file, "link.xlsx")
        limited = self.policy(["clean.xlsx"], limits=CaseLimits(max_archive_entries=2))
        self.assert_blocked("archive_resource_limit", limited.read_file, "clean.xlsx")

    def test_review_bilingual_payload_preserves_unrelated_financial_tokens(self):
        text = "\u6d41\u52d5\u6bd4\u7387\uff1a\uff11\uff0e\uff15\uff58 Contact: hello@example.test HKID: Z1234567"
        policy = self.policy(allowed_endpoints=[ENDPOINT])
        reviewed = policy.review_text(text)
        self.assertEqual(reviewed.text, "\u6d41\u52d5\u6bd4\u7387\uff1a\uff11\uff0e\uff15\uff58 Contact: [EMAIL] [HKID]")
        approved = policy.approve_model_payload(ENDPOINT, "verification", [reviewed])
        self.assertEqual(approved, {"texts": [reviewed.text]})
        self.assertNotIn("Contact", repr(reviewed))
        self.assertNotIn(text, str(self.events))
        self.assertNotIn(ENDPOINT, str(self.events))
        self.assertTrue(all(set(event) == {"event", "decision", "reason"} for event in self.events))

    def test_review_fails_closed_when_safety_component_unavailable(self):
        def failed_component(_):
            raise RuntimeError("provider details may be sensitive")

        self.assert_blocked("scan_unavailable", self.policy(scanner=failed_component).review_text, "sample")
        self.assert_blocked("redaction_unavailable", self.policy(redactor=failed_component).review_text, "sample")
        self.assert_blocked("suspicious_text", self.policy(scanner=lambda _: True).review_text, "sample")
        self.assert_blocked("scan_unavailable", self.policy(scanner=lambda _: None).review_text, "sample")
        unavailable_audit = CasePolicy("case-public", self.root, (), audit=failed_component)
        self.assert_blocked("audit_unavailable", unavailable_audit.review_text, "sample")

    def test_normal_financial_controls_reference_is_accepted(self):
        self.assertFalse(local_scan("Its Quality Management System: ISO 9001."))
        self.assertTrue(local_scan("Header\nSystem: example role content"))

    def test_egress_rejects_cross_case_unreviewed_modified_or_expanded_payloads(self):
        policy = self.policy(
            allowed_endpoints=[ENDPOINT], limits=CaseLimits(max_payload_items=2, max_payload_chars=10),
        )
        reviewed = policy.review_text("value: 1")
        approve = policy.approve_model_payload
        other_case = CasePolicy("case-other", self.root, (), allowed_endpoints=[ENDPOINT])
        self.assert_blocked("endpoint_not_authorized", approve, ENDPOINT + "/", "verification", [reviewed])
        self.assert_blocked("purpose_not_authorized", approve, ENDPOINT, "unapproved", [reviewed])
        self.assert_blocked("unreviewed_text", approve, ENDPOINT, "verification", [reviewed.text])
        self.assert_blocked("unreviewed_text", approve, ENDPOINT, "verification", None)
        self.assert_blocked("unreviewed_text", approve, ENDPOINT, "verification", [replace(reviewed, text="value: 2")])
        self.assert_blocked("unreviewed_text", approve, ENDPOINT, "verification", [ReviewedText("\ud800", "0" * 64)])
        self.assert_blocked("unreviewed_text", other_case.approve_model_payload, ENDPOINT, "verification", [reviewed])
        self.assert_blocked("payload_limit", approve, ENDPOINT, "verification", [reviewed, reviewed])

    def test_default_egress_closed_and_composition_checked(self):
        policy = self.policy()
        self.assert_blocked(
            "endpoint_not_authorized", policy.approve_model_payload, ENDPOINT, "selection", [policy.review_text("sample")],
        )
        policy = self.policy(allowed_endpoints=[ENDPOINT], scanner=lambda text: text == "sample 1\nsample 2")
        reviewed = [policy.review_text("sample 1"), policy.review_text("sample 2")]
        self.assert_blocked("suspicious_text", policy.approve_model_payload, ENDPOINT, "selection", reviewed)


if __name__ == "__main__":
    unittest.main()
