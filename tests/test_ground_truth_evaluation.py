import json
import sys
from pathlib import Path

from scripts.evaluate_ground_truth import main


def test_query_metric_uses_reviewed_questions_and_counts_missing_as_wrong(monkeypatch):
    gt = {"entries": [
        {"query_id": "q1", "part_id": "p1", "ground_truth_status": "supported"},
        {"query_id": "q2", "part_id": "p1", "ground_truth_status": "insufficient_evidence"},
        {"query_id": "q3", "part_id": "p2", "ground_truth_status": "supported"},
    ]}
    prediction = {"llm_enabled": True, "complete": True, "results": [
        {"claim_id": "p1", "status": "needs_review", "question_results": [
            {"question_id": "q1", "status": "supported"},
            {"question_id": "q2", "status": "insufficient_evidence"},
        ]},
        {"claim_id": "p2", "status": "insufficient_evidence", "question_results": []},
    ]}
    root = Path(".pytest-tmp")
    root.mkdir(exist_ok=True)
    gt_path, prediction_path, output_path = [root / name for name in ("gt.json", "pred.json", "eval.json")]
    gt_path.write_text(json.dumps(gt), encoding="utf-8")
    prediction_path.write_text(json.dumps(prediction), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["evaluate_ground_truth.py", str(gt_path), str(prediction_path),
                                     "--output", str(output_path)])
    main()
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["query_status_exact"] == {"correct": 2, "total": 3}
    assert result["query_status_accuracy"] == 2 / 3
    assert result["part_status_exact"] == {"correct": 1, "total": 2}
    assert not result["query_rows"][2]["status_match"]
