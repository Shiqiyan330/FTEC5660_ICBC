import json
import sys
from decimal import Decimal
from hashlib import sha256

import httpx
import pytest
from openai import OpenAI
from openpyxl import Workbook

from case_security.budgeted_model import ENDPOINT, MODEL
from case_security.model_budget_ledger import BudgetLedgerError, ModelBudgetLedger
from claim_verification.atomic import AtomicClaim, report_segments
from scripts.adapt_legacy_review_for_paired import AdapterError, adapt
from scripts.evaluate_atomic_paired import claim_fingerprint, report_anchor_locator
from scripts.project_legacy_queries_for_paired import project
from scripts import replay_legacy_semantic_for_paired
from scripts.replay_legacy_semantic_for_paired import MODE, STAGE_PREFIX, replay
from scripts.run_atomic_verification import CaseManifest


EMAIL = "synthetic.owner@example.com"
CLAIM = "Synthetic FY2024 revenue was 1250 million."


def _json(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _digest(value):
    return sha256(value).hexdigest()


def _case(root, *, candidates=3, nodes=640, padding="", claim_count=1, require_provider=False):
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open() as document:
        for index in range(claim_count):
            page = document.new_page()
            page.insert_text((50, 80), CLAIM if index == 0 else "Synthetic FY2024 revenue reached 1250 million.")
        report = document.tobytes()
    with pymupdf.open() as document:
        document.new_page()
        page = document.new_page()
        page.insert_text((50, 80), f"Synthetic consolidated revenue FY2024 1250 million. Email: {EMAIL}.")
        issuer = document.tobytes()
    (root / "report.pdf").write_bytes(report)
    (root / "issuer.pdf").write_bytes(issuer)
    workbook = Workbook()
    workbook.active.title = "Financials"
    workbook.active.append(["Metric", "FY2024", "Notes"])
    for index in range(candidates - 1):
        workbook.active.append(["Synthetic revenue", 1250, f"Consolidated FY2024 unit {index} {padding}"])
    workbook.save(root / "financials.xlsx")
    sources = ["financials.xlsx", "issuer.pdf"]
    claims = [
        AtomicClaim(
            atomic_claim_id=f"a{index}", parent_claim_id=f"p{index}", quote=segment.text, anchor=segment.anchor,
            question="What was synthetic consolidated revenue in FY2024?", claim_type="financial_history",
        )
        for index, segment in enumerate(report_segments(report, "report.pdf"), 1)
    ]
    case = CaseManifest(case_id="synthetic", report="report.pdf", sources=sources,
                        claims=claims, data_classification="public_or_synthetic")
    case_bytes = case.model_dump_json().encode()
    cohort = _json({
        "schema_version": 1, "case_split": "blind", "rows": [{
            "report_sha256": _digest(report), "atomic_claim_id": claim.atomic_claim_id, "issuer_id": "synthetic issuer",
            "claim_sha256": claim_fingerprint(claim.quote),
            "source_sha256s": [_digest((root / name).read_bytes()) for name in sources],
            "report_anchor": report_anchor_locator(claim.anchor.model_dump(mode="json")),
        } for claim in claims],
    })
    manifest, mapping = project(
        case_manifest_bytes=case_bytes, expected_case_manifest_sha256=_digest(case_bytes),
        cohort_bytes=cohort, expected_cohort_sha256=_digest(cohort), source_root=root,
    )
    paired_policy = {
        "schema_version": 1, "cohort_sha256": _digest(cohort), "execution_policy_sha256": "a" * 64,
        "v1_pipeline_fingerprint": "b" * 64, "v2_pipeline_fingerprint": "c" * 64, "target_answers": 1,
        "require_provider_v1": require_provider,
    }
    approved_mapping = json.loads(mapping)
    approval = {
        "schema_version": 1, "data_classification": "public_or_synthetic",
        "execution_policy_sha256": paired_policy["execution_policy_sha256"], "cohort_sha256": _digest(cohort),
        "v1_pipeline_fingerprint": paired_policy["v1_pipeline_fingerprint"], "query_manifest_sha256": _digest(manifest),
        "query_mapping_sha256": _digest(mapping), "report_sha256": _digest(report),
        "source_document_sha256": approved_mapping["source_document_sha256"], "model": MODEL,
        "max_output_tokens": 600, "max_payload_items": nodes, "paid_budget_cny": "1",
        "paid_ledger_cap_cny": "1", "max_paid_calls": 3 * claim_count,
    }
    options = {
        "manifest_bytes": manifest, "mapping_bytes": mapping, "expected_mapping_sha256": _digest(mapping),
        "policy_bytes": _json(paired_policy), "expected_policy_sha256": _digest(_json(paired_policy)),
        "approval_bytes": _json(approval), "expected_approval_sha256": _digest(_json(approval)),
        "source_root": root, "report": "report.pdf", "sources": sources, "trace": True,
        "ledger_path": root / "ledger.sqlite", "budget_cny": Decimal("1"), "ledger_cap_cny": Decimal("1"),
        "max_calls": 3 * claim_count, "output": root / "replay.json",
    }
    return options, cohort


def _approve(options, **changes):
    encoded = _json({**json.loads(options["approval_bytes"]), **changes})
    return {**options, "approval_bytes": encoded, "expected_approval_sha256": _digest(encoded)}


def _adapt(options, cohort):
    result = options["output"].read_bytes()
    return adapt(
        **{key: options[key] for key in ("manifest_bytes", "mapping_bytes", "expected_mapping_sha256",
                                         "policy_bytes", "expected_policy_sha256")},
        legacy_run_bytes=result, expected_legacy_run_sha256=_digest(result), cohort_bytes=cohort,
    )


class CompletionFixture:
    def __init__(self, *, fail_at=None, invalid=False):
        self.calls = []
        self.fail_at = fail_at
        self.invalid = invalid

    def __call__(self, request):
        assert str(request.url) == ENDPOINT
        payload = json.loads(request.content)
        system, user = payload["messages"]
        assert (system["role"], user["role"]) == ("system", "user")
        assert payload["model"] == MODEL and payload["max_tokens"] == 600 and payload["temperature"] == 0
        assert CLAIM not in system["content"] and "[EMAIL]" not in system["content"]
        assert EMAIL not in request.content.decode()
        stage, = [stage for stage, prefix in STAGE_PREFIX.items() if system["content"].startswith(prefix)]
        fields = json.loads(user["content"])
        self.calls.append((stage, fields))
        if self.fail_at == len(self.calls):
            if not self.invalid:
                return httpx.Response(503, json={"error": {"message": "synthetic provider outage"}})
            response = {"unexpected": EMAIL}
        elif stage == "selection":
            pdf, = [candidate for candidate in fields["candidates"] if "page" in candidate["location"]]
            assert "[EMAIL]" in pdf["content"]
            first_row = next(candidate for candidate in fields["candidates"] if candidate["location"].get("row") == 2)
            ids = [pdf["evidence_id"], first_row["evidence_id"]]
            response = {"selected_evidence_ids": ids, "decisions": [
                {"evidence_id": evidence_id, "relation": "support", "rationale": "Synthetic disclosure"} for evidence_id in ids
            ]}
        else:
            if stage == "judgement":
                question, = fields["review_questions"]
                evidence = fields["evidence"]
            else:
                question, = fields["question_summary"]
                evidence = fields["selected_evidence"]
            response = {
                "status": "supported", "confidence": 0.9, "reason": "Synthetic disclosure", "required": False,
                "question_results": [{"question_id": question["question_id"], "status": "supported",
                                      "evidence_ids": [item["evidence_id"] for item in evidence]}],
            }
        return httpx.Response(200, json={
            "id": "fixture", "object": "chat.completion", "created": 0, "model": "synthetic-mock",
            "usage": {"prompt_tokens": 125, "completion_tokens": 55, "total_tokens": 180},
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(response)}}],
        })


def _run(options, mock):
    with httpx.Client(transport=httpx.MockTransport(mock), follow_redirects=False, trust_env=False) as transport:
        with OpenAI(api_key="offline-fixture", base_url="https://api.deepseek.com", max_retries=0,
                    http_client=transport) as client:
            return replay(**options, client=client)


@pytest.mark.parametrize("candidates,nodes", [(3, 128), (20, 640)])
def test_replays_all_stages_with_exact_evidence_locations(tmp_path, candidates, nodes):
    options, cohort = _case(tmp_path, candidates=candidates, nodes=nodes)
    ledger = ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    mock = CompletionFixture()
    payload, digest = _run(options, mock)
    assert payload["complete"] and payload["llm_enabled"] and payload["failure"] is None
    assert digest == _digest(options["output"].read_bytes())
    assert payload["run_provenance"]["mode"] == MODE
    assert payload["run_provenance"]["execution_policy_sha256"] == "a" * 64
    assert [stage for stage, _ in mock.calls] == list(STAGE_PREFIX)
    assert len(mock.calls[0][1]["candidates"]) == candidates
    assert payload["usage"]["reported_models"] == {"synthetic-mock": 3}
    assert payload["usage"]["prompt_tokens"] == 375
    assert payload["usage"]["completion_tokens"] == 165
    assert all((receipt["prompt_tokens"], receipt["completion_tokens"]) == (125, 55)
               for receipt in payload["stage_receipts"])
    assert Decimal(ledger.status()["reserved_cny"]) == Decimal(payload["usage"]["reserved_cny"])
    assert Decimal(payload["usage"]["reserved_cny"]) == sum(
        Decimal(receipt["reservation_cny"]) for receipt in payload["stage_receipts"]
    )
    normalized = _adapt(options, cohort)
    assert normalized["v1_execution"] == {"mode": MODE, "transport": "injected"}
    row, = normalized["rows"]
    assert row["decision"] == "Verified"
    assert [item["locator"] for item in row["citations"]] == [
        {"kind": "pdf_page", "page": 2}, {"kind": "xlsx_row", "sheet": "Financials", "row": 2},
    ]


@pytest.mark.parametrize("nodes,padding", [(128, ""), (640, "annual " * 900)])
def test_payload_caps_deny_egress_before_reservation(tmp_path, nodes, padding):
    options, cohort = _case(tmp_path, candidates=20, nodes=nodes, padding=padding)
    ledger = ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    mock = CompletionFixture()
    payload, _ = _run(options, mock)
    assert not payload["complete"] and not mock.calls
    assert payload["failure"]["stage"] == "selection"
    assert payload["failure"]["code"] == "payload_limit"
    assert Decimal(ledger.status()["reserved_cny"]) == 0
    with pytest.raises(AdapterError, match="incomplete_legacy_run"):
        _adapt(options, cohort)


@pytest.mark.parametrize("failure", ["local_budget", "shared_budget", "call_cap", "outage", "bad_response"])
def test_aborts_after_first_failure_and_preserves_previous_claims(tmp_path, failure):
    options, cohort = _case(tmp_path, claim_count=2)
    if failure == "local_budget":
        options = _approve({**options, "budget_cny": Decimal("0.000001")}, paid_budget_cny="0.000001")
    if failure == "call_cap":
        options = _approve({**options, "max_calls": 1}, max_paid_calls=1)
    ledger = ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    if failure == "shared_budget":
        assert ledger.reserve(options["ledger_cap_cny"])
    mock = CompletionFixture(fail_at=4 if failure in {"outage", "bad_response"} else None,
                             invalid=failure == "bad_response")
    payload, _ = _run(options, mock)
    expected = {
        "local_budget": (0, "selection", "paid_evaluation_limit_reached"),
        "shared_budget": (0, "selection", "shared_evaluation_budget_limit_reached"),
        "call_cap": (1, "judgement", "paid_evaluation_limit_reached"),
        "outage": (4, "selection", "provider_request_failed"),
        "bad_response": (4, "selection", "invalid_model_response"),
    }
    calls, stage, code = expected[failure]
    assert not payload["complete"]
    assert len(mock.calls) == payload["usage"]["calls"] == calls
    assert payload["part_count"] == (1 if calls == 4 else 0)
    assert payload["failure"] == {"claim_id": "part_002" if calls == 4 else "part_001", "stage": stage, "code": code}
    assert EMAIL.encode() not in options["output"].read_bytes()
    with pytest.raises(AdapterError, match="incomplete_legacy_run"):
        _adapt(options, cohort)


@pytest.mark.parametrize("field,value,expected", [
    ("expected_approval_sha256", "1" * 64, "semantic_approval_sha256_mismatch"),
    ("execution_policy_sha256", "d" * 64, "semantic_approval_case_mismatch"),
    ("v1_pipeline_fingerprint", "d" * 64, "semantic_approval_case_mismatch"),
    ("cohort_sha256", "d" * 64, "semantic_approval_case_mismatch"),
    ("query_manifest_sha256", "d" * 64, "semantic_approval_case_mismatch"),
    ("report_sha256", "d" * 64, "semantic_approval_case_mismatch"),
    ("data_classification", "restricted", "invalid_semantic_approval"),
    ("max_paid_calls", 4, "semantic_approval_limits_mismatch"),
])
def test_approval_must_match_inputs_and_paired_policy(tmp_path, field, value, expected):
    options, _ = _case(tmp_path)
    if field == "expected_approval_sha256":
        options[field] = value
    else:
        options = _approve(options, **{field: value})
    mock = CompletionFixture()
    with pytest.raises(AdapterError, match=expected):
        _run(options, mock)
    assert not mock.calls and not options["output"].exists()


def test_existing_output_is_rejected_before_any_request(tmp_path):
    options, _ = _case(tmp_path)
    options["output"].write_bytes(b"existing")
    mock = CompletionFixture()
    with pytest.raises(AdapterError, match="semantic_output_already_exists"):
        _run(options, mock)
    assert not mock.calls
    assert options["output"].read_bytes() == b"existing"


def test_requires_initialized_ledger_before_creating_output(tmp_path):
    options, _ = _case(tmp_path)
    mock = CompletionFixture()
    with pytest.raises(BudgetLedgerError, match="budget_ledger_unavailable"):
        _run(options, mock)
    assert not mock.calls and not options["output"].exists() and not options["ledger_path"].exists()


def test_formal_baseline_policy_rejects_injected_transport(tmp_path):
    options, cohort = _case(tmp_path, require_provider=True)
    ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    _run(options, CompletionFixture())
    with pytest.raises(AdapterError, match="legacy_provider_semantic_required"):
        _adapt(options, cohort)


@pytest.mark.parametrize("section,key,value,code", [
    ("run_provenance", "execution_policy_sha256", "d" * 64, "legacy_semantic_provenance_mismatch"),
    ("run_provenance", "query_manifest_sha256", "d" * 64, "legacy_semantic_provenance_mismatch"),
    ("run_provenance", "semantic_approval_sha256", None, "legacy_semantic_provenance_mismatch"),
    ("usage", "calls", 2, "legacy_semantic_stage_receipts_mismatch"),
    ("usage", "completion_tokens", 2, "legacy_semantic_usage_mismatch"),
])
def test_adapter_rejects_inconsistent_semantic_provenance(tmp_path, section, key, value, code):
    options, cohort = _case(tmp_path)
    ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    payload, _ = _run(options, CompletionFixture())
    payload[section][key] = value
    options["output"].write_bytes(_json(payload))
    with pytest.raises(AdapterError, match=code):
        _adapt(options, cohort)


def test_cli_requires_explicit_execution_and_prints_output_hash(tmp_path, monkeypatch, capsys):
    options, _ = _case(tmp_path)
    ModelBudgetLedger.initialize(options["ledger_path"], cap_cny=options["ledger_cap_cny"])
    paths = [tmp_path / f"{name}.json" for name in ("manifest", "mapping", "policy", "approval")]
    for path in paths:
        path.write_bytes(options[f"{path.stem}_bytes"])
    script = [
        "replay_legacy_semantic_for_paired.py",
        "--manifest", str(paths[0]), "--mapping", str(paths[1]), "--mapping-sha256", options["expected_mapping_sha256"],
        "--policy", str(paths[2]), "--policy-sha256", options["expected_policy_sha256"],
        "--approval", str(paths[3]), "--approval-sha256", options["expected_approval_sha256"],
        "--source-root", str(tmp_path), "--report", "report.pdf", "--source", "issuer.pdf",
        "--source", "financials.xlsx", "--paid-budget-cny", "1", "--paid-ledger-cap-cny", "1",
        "--paid-budget-ledger", str(options["ledger_path"]), "--max-paid-calls", "3",
        "--output", str(options["output"]),
    ]
    mock = CompletionFixture()
    monkeypatch.setattr(replay_legacy_semantic_for_paired, "replay", lambda **kwargs: _run(kwargs, mock))
    monkeypatch.setattr(sys, "argv", script)
    with pytest.raises(SystemExit) as rejected:
        replay_legacy_semantic_for_paired.main()
    assert rejected.value.code == 2
    assert not mock.calls and not options["output"].exists()

    monkeypatch.setattr(sys, "argv", [*script, "--execute-approved-semantic"])
    assert replay_legacy_semantic_for_paired.main() == 0
    reported = json.loads(capsys.readouterr().out)
    assert reported["complete"] and reported["part_count"] == 1
    assert reported["raw_run_sha256"] == _digest(options["output"].read_bytes())
