import json
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from scripts import export_atomic_verification_web as exporter


def test_export_cli_consumes_the_reviewed_prediction_bytes(monkeypatch, capsys):
    with TemporaryDirectory(dir=Path.cwd()) as directory:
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
