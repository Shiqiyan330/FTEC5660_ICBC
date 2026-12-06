import json
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from docx import Document

from claim_verification.atomic import AtomicClaim, report_segments
from scripts import export_atomic_verification_web as exporter
from scripts.run_atomic_verification import CaseManifest, run


def test_export_cli_consumes_the_reviewed_prediction_bytes(monkeypatch, capsys):
    Path(".pytest-tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=Path(".pytest-tmp")) as directory:
        root = Path(directory)
        manifest_path = root / "case.json"
        prediction_path = root / "prediction.json"
        output_path = root / "public.json"
        manifest_path.write_text(json.dumps({
            "case_id": "synthetic", "report": "report.docx", "sources": ["source.pdf"],
            "data_classification": "public_or_synthetic",
        }), encoding="utf-8")
        approved = b'{"decision":"Verified"}\n'
        digest = sha256(approved).hexdigest()
        monkeypatch.setattr(sys, "argv", [
            "export_atomic_verification_web.py", str(manifest_path), str(prediction_path),
            "--source-root", str(root), "--output", str(output_path), "--prediction-sha256", digest,
        ])
        calls = []

        def build_payload(manifest, prediction, source_root):
            assert manifest.case_id == "synthetic"
            assert source_root == root
            calls.append(prediction)
            return {"claims": [prediction], "evidence": {}}

        monkeypatch.setattr(exporter, "build_web_payload", build_payload)
        prediction_path.write_bytes(approved.replace(b"Verified", b"Contradicted"))
        with pytest.raises(SystemExit) as failed:
            exporter.main()
        assert failed.value.code == 2
        assert "prediction file does not match" in capsys.readouterr().err
        assert not output_path.exists()
        assert not calls

        prediction_path.write_bytes(approved)
        exporter.main()
        assert json.loads(output_path.read_bytes())["claims"] == [{"decision": "Verified"}]


def test_reviewed_export_keeps_each_grounded_quote_with_its_claim():
    Path(".pytest-tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=Path(".pytest-tmp")) as directory:
        root = Path(directory)
        report = Document()
        report.add_paragraph("Example Limited was incorporated in Hong Kong.")
        report.save(root / "report.docx")
        source = Document()
        source.add_paragraph("Corporate register. Example Limited was incorporated in Hong Kong.")
        source.save(root / "source.docx")
        segment, = report_segments((root / "report.docx").read_bytes(), "report.docx")
        claim = AtomicClaim(atomic_claim_id="a1", parent_claim_id="p1", quote=segment.text, anchor=segment.anchor,
                            question="Where was Example Limited incorporated?", claim_type="borrower_fact",
                            high_materiality=False)
        manifest = CaseManifest(case_id="synthetic", report="report.docx", sources=["source.docx"],
                                data_classification="public_or_synthetic", claims=[claim])

        class Judge:
            def invoke_data(self, prompt, data, *, purpose):
                return json.dumps({"relation": "supports", "scope_aligned": True, "reason": "Company register",
                                   "citations": {"e1": "incorporated in Hong Kong"}})

            def usage(self):
                return {"calls": 0}

        prediction = run(manifest, root, model_for=lambda policy: Judge())
        payload = exporter.build_web_payload(manifest, prediction, root)
        citation, = payload["claims"][0]["evidence"]
        assert citation["quote"] == "incorporated in Hong Kong"
        prediction["results"][0]["citation_quotes"][citation["evidence_id"]] = "incorporated in Macau"
        with pytest.raises(ValueError, match="quotation must exist"):
            exporter.build_web_payload(manifest, prediction, root)
