"""Score two offline atomic-verification runs at a frozen shared answer count.

The custodian supplies the frozen policy and sign-off digests out of band.
The sign-off binds the cohort, pre-output gold, normalized runs, and output audit.
Reviewers judge the cited original and any replay evidence outside this scorer.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator


Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SheetName = Annotated[str, StringConstraints(pattern=r"\S")]
Index = Annotated[int, Field(ge=1)]
SchemaVersion = Annotated[int, Field(ge=1, le=1)]
Decision = Literal["Verified", "Contradicted", "Abstain"]
Version = Literal["v1", "v2"]
V1Mode = Literal["v1_historical", "v1_offline_lexical_fallback", "v1_bm25_semantic"]
V1Transport = Literal["unrecorded", "offline", "injected", "provider"]


def _require_true(value):
    if not value:
        raise ValueError("a true attestation is required")
    return value


Attested = Annotated[bool, AfterValidator(_require_true)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, frozen=True)


class ClaimKey(Record):
    report_sha256: Digest
    atomic_claim_id: Name

    @property
    def key(self):
        return self.report_sha256, _identity(self.atomic_claim_id)


class Policy(Record):
    schema_version: SchemaVersion
    cohort_sha256: Digest
    execution_policy_sha256: Digest
    v1_pipeline_fingerprint: Digest
    v2_pipeline_fingerprint: Digest
    target_answers: Index
    require_provider_v1: bool = False
    bootstrap_seed: int = Field(default=5660, ge=0)
    bootstrap_samples: int = Field(default=4000, ge=1000, le=20000)


class PDFPage(Record):
    kind: Literal["pdf_page"]
    page: Index


class PDFRegion(Record):
    kind: Literal["pdf_region"]
    page: Index
    bbox: tuple[float, float, float, float]

    @model_validator(mode="after")
    def check_bbox(self):
        x0, y0, x1, y1 = self.bbox
        if not (0 <= x0 < x1 and 0 <= y0 < y1):
            raise ValueError("PDF region requires positive geometry on its physical page")
        return self


class DocxParagraph(Record):
    kind: Literal["docx_paragraph"]
    paragraph: Index


class DocxCell(Record):
    kind: Literal["docx_cell"]
    table: Index
    row: Index
    column: Index


class PDFReportBlock(PDFRegion):
    kind: Literal["pdf_report_block"]
    block: Index


def report_anchor_locator(anchor):
    cell_fields = ("table", "row", "column")
    pdf_fields = ("page", "block", "bbox")
    paragraph = anchor.get("paragraph") is not None
    has_cell = any(anchor.get(field) is not None for field in cell_fields)
    has_pdf = any(anchor.get(field) is not None for field in pdf_fields)
    if sum((paragraph, has_cell, has_pdf)) != 1:
        raise ValueError("report anchor must identify a single native location")
    if paragraph:
        return {"kind": "docx_paragraph", "paragraph": anchor["paragraph"]}
    fields = pdf_fields if has_pdf else cell_fields
    if any(anchor.get(field) is None for field in fields):
        raise ValueError("report anchor has an incomplete native location")
    kind = "pdf_report_block" if has_pdf else "docx_cell"
    return {"kind": kind, **{field: anchor[field] for field in fields}}


class CohortClaim(ClaimKey):
    issuer_id: Name
    claim_sha256: Digest
    source_sha256s: list[Digest] = Field(min_length=1)
    report_anchor: Annotated[DocxParagraph | DocxCell | PDFReportBlock, Field(discriminator="kind")] | None = None


class Cohort(Record):
    schema_version: SchemaVersion
    case_split: Literal["development", "calibration", "blind"]
    rows: list[CohortClaim] = Field(min_length=1)

    @model_validator(mode="after")
    def require_blind_report_anchors(self):
        if self.case_split == "blind" and any(row.report_anchor is None for row in self.rows):
            raise ValueError("blind claims require exact source report anchors")
        return self


class ExcelRow(Record):
    kind: Literal["xlsx_row"]
    sheet: SheetName
    row: Index


class ExcelCell(Record):
    kind: Literal["xlsx_cell"]
    sheet: SheetName
    cell: Annotated[str, StringConstraints(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")]


class Citation(Record):
    source_sha256: Digest
    locator: Annotated[
        PDFPage | PDFRegion | DocxParagraph | DocxCell | ExcelRow | ExcelCell, Field(discriminator="kind")
    ]


class Prediction(ClaimKey):
    decision: Decision
    priority: float | None = None
    citations: list[Citation]
    calculation_input_citations: list[Citation] = Field(default_factory=list)
    unresolved_citation_count: int = Field(default=0, ge=0)
    calculation_trace_ids: list[Name]


class V1Execution(Record):
    mode: V1Mode
    transport: V1Transport

    @property
    def provider_semantic(self):
        return self.mode == "v1_bm25_semantic" and self.transport == "provider"


class NormalizedRun(Record):
    schema_version: SchemaVersion
    version: Version
    complete: Attested
    cohort_sha256: Digest
    pipeline_fingerprint: Digest
    execution_policy_sha256: Digest
    raw_run_sha256: list[Digest] = Field(min_length=1)
    rows: list[Prediction] = Field(min_length=1)
    v1_execution: V1Execution | None = Field(default=None, exclude_if=lambda value: value is None)


class ReviewRoles(Record):
    reviewer_a_id: Name
    reviewer_b_id: Name
    adjudicator_id: Name

    @model_validator(mode="after")
    def check_independence(self):
        if len({_identity(value) for value in self.model_dump().values()}) != 3:
            raise ValueError("review and adjudication roles must be distinct")
        return self


class GoldFinding(Record):
    decision: Decision
    objective_fact: bool
    evidence_sufficient: bool
    numeric: bool
    recalculation_required: bool
    required_evidence_groups: list[list[Citation]]


class GoldAssessment(GoldFinding):
    reviewer_id: Name


class GoldLabel(ClaimKey):
    claim_sha256: Digest
    ratings: tuple[GoldAssessment, GoldAssessment]
    adjudication: GoldAssessment | None = None


class Gold(Record):
    schema_version: SchemaVersion
    source: Literal["independent_human_review"]
    cohort_sha256: Digest
    roles: ReviewRoles
    labels: list[GoldLabel] = Field(min_length=1)


class OutputAssessment(Record):
    reviewer_id: Name
    locators_valid: bool
    evidence_entails_output: bool
    numeric_observation: Literal["matches", "mismatch", "unassessable", "not_applicable"]
    calculation_replay: Literal["matched", "failed", "missing", "not_applicable"]


class OutputReview(ClaimKey):
    run_sha256: Digest
    ratings: tuple[OutputAssessment, OutputAssessment]
    adjudication: OutputAssessment | None = None


class OutputAudit(Record):
    schema_version: SchemaVersion
    source: Literal["independent_output_review"]
    cohort_sha256: Digest
    gold_sha256: Digest
    roles: ReviewRoles
    reviews: list[OutputReview]


class Signoff(Record):
    schema_version: SchemaVersion
    source: Literal["evaluation_custodian_signoff"]
    custodian_id: Name
    policy_sha256: Digest
    cohort_sha256: Digest
    gold_sha256: Digest
    v1_sha256: Digest
    v2_sha256: Digest
    audit_sha256: Digest
    gold_frozen_before_outputs: Attested
    reviewers_blinded_to_system_identity: Attested


def claim_fingerprint(quote: str) -> str:
    normalized = " ".join(quote.split())
    if not normalized:
        raise ValueError("cannot fingerprint an empty atomic statement")
    return sha256(normalized.encode("utf-8")).hexdigest()


def _identity(value):
    return " ".join(value.split()).casefold()


def _indexed(rows, key):
    output = {}
    for row in rows:
        row_key = key(row)
        if row_key in output:
            raise ValueError("duplicate row identity")
        output[row_key] = row
    return output


def _unique(values, name):
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {name}")


def _strict_json_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object field")
    return result


def _parse(model, payload):
    json.loads(payload, object_pairs_hook=_strict_json_pairs)
    return model.model_validate_json(payload)


def _finding(assessment):
    fields = assessment.model_dump(exclude={"reviewer_id", "required_evidence_groups"})
    if isinstance(assessment, GoldAssessment):
        fields["required_evidence_groups"] = frozenset(
            frozenset(group) for group in assessment.required_evidence_groups
        )
    return fields


def _resolve(row, roles):
    a, b = row.ratings
    expected = {_identity(roles.reviewer_a_id), _identity(roles.reviewer_b_id)}
    if {_identity(a.reviewer_id), _identity(b.reviewer_id)} != expected:
        raise ValueError("both assigned independent ratings are required")
    if _finding(a) == _finding(b):
        if row.adjudication is not None:
            raise ValueError("adjudication supplied for agreed findings")
        return a
    if row.adjudication is None or _identity(row.adjudication.reviewer_id) != _identity(roles.adjudicator_id):
        raise ValueError("disputed findings need the assigned independent adjudicator")
    return row.adjudication


def _assessments(row):
    yield from row.ratings
    if row.adjudication is not None:
        yield row.adjudication


def _validate_gold(assessment, claim):
    groups = assessment.required_evidence_groups
    if (assessment.evidence_sufficient != (assessment.decision != "Abstain")
            or assessment.evidence_sufficient != bool(groups)
            or (assessment.evidence_sufficient and not assessment.objective_fact)
            or (assessment.recalculation_required and not assessment.numeric)):
        raise ValueError("invalid gold evidence, decision or numeric scope")
    _unique([frozenset(group) for group in groups], "gold evidence group")
    for group in groups:
        if not group or any(ref.source_sha256 not in claim.source_sha256s
                            or isinstance(ref.locator, (PDFPage, ExcelRow)) for ref in group):
            raise ValueError("gold evidence groups require precise in-scope source locations")
        _unique(group, "gold evidence location")


def _replay_required(prediction, gold, version):
    return gold.recalculation_required or (version == "v2" and prediction.decision == "Verified" and gold.numeric)


def _validate_assessment(assessment, prediction, gold, claim, version):
    citations = prediction.citations
    invalid_location = prediction.unresolved_citation_count or any(
        citation.source_sha256 not in claim.source_sha256s for citation in citations
    )
    if ((invalid_location and assessment.locators_valid)
            or (not citations and not invalid_location and not assessment.locators_valid)
            or (assessment.evidence_entails_output and (not citations or not assessment.locators_valid))):
        raise ValueError("audit findings conflict with the submitted citation locations")
    if gold.numeric != (assessment.numeric_observation != "not_applicable"):
        raise ValueError("audit numeric observation does not match the signed gold")
    if (assessment.numeric_observation in {"mismatch", "unassessable"} and assessment.evidence_entails_output):
        raise ValueError("incorrect or unassessable numbers cannot entail the output")
    if (assessment.calculation_replay in {"matched", "failed"}
            and not prediction.calculation_trace_ids):
        raise ValueError("audit replay needs an identified tool trace")
    if assessment.calculation_replay == "matched" and any(
        citation.source_sha256 not in claim.source_sha256s for citation in prediction.calculation_input_citations
    ):
        raise ValueError("audit replay input must use approved sources")
    if _replay_required(prediction, gold, version) and assessment.calculation_replay == "not_applicable":
        raise ValueError("audit must account for the required calculation replay")


def _faults(prediction, gold, assessment, version):
    errors = set()
    if gold.decision != prediction.decision:
        errors.add("wrong_decision")
    if not assessment.locators_valid:
        errors.add("fabricated_or_wrong_locator")
    elif not prediction.citations:
        errors.add("missing_evidence")
    elif not gold.evidence_sufficient or not assessment.evidence_entails_output:
        errors.add("non_entailing_or_incomplete_evidence")
    if assessment.numeric_observation == "mismatch":
        errors.add("numeric_mismatch")
    replay = assessment.calculation_replay
    if replay == "failed":
        errors.add("calculation_replay_failed")
    elif replay == "missing" and version == "v2" and _replay_required(prediction, gold, version):
        errors.add("required_calculation_replay_missing")
    return errors


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _totals(keys, faults, claims):
    issuers = {}
    for key in keys:
        counts = issuers.setdefault(_identity(claims[key].issuer_id), {"answered": 0, "errors": 0})
        counts["answered"] += 1
        counts["errors"] += bool(faults[key])
    errors = sum(bool(faults[key]) for key in keys)
    return {
        "answered": len(keys), "errors": errors, "error_rate": _ratio(errors, len(keys)),
        "categories": dict(sorted(Counter(reason for key in keys for reason in faults[key]).items())),
        "issuer_totals": dict(sorted(issuers.items())),
    }


def _interval(values):
    if not values:
        return None
    values.sort()
    return [values[round(q * (len(values) - 1))] for q in (0.025, 0.975)]


def _issuer_bootstrap(v1, v2, issuers, policy):
    """Resample paired issuer clusters with the already-selected answer sets held fixed."""
    result = {"method": "paired_issuer_percentile_bootstrap_fixed_selection", "issuers": len(issuers),
              "requested_samples": policy.bootstrap_samples, "relative_conditions_on_nonzero_baseline": True,
              "samples": 0, "relative_samples": 0,
              "absolute_error_rate_reduction_95": None, "relative_error_reduction_95": None}
    if len(issuers) < 2:
        return result
    empty = {"answered": 0, "errors": 0}
    counts = [[totals["issuer_totals"].get(issuer, empty) for issuer in issuers] for totals in (v1, v2)]
    rng = random.Random(policy.bootstrap_seed)
    absolute, relative = [], []
    for _ in range(policy.bootstrap_samples):
        sample = rng.choices(range(len(issuers)), k=len(issuers))
        rates = [_ratio(sum(variant[i]["errors"] for i in sample),
                        sum(variant[i]["answered"] for i in sample)) for variant in counts]
        baseline, revised = rates
        if baseline is not None and revised is not None:
            absolute.append(baseline - revised)
            if baseline:
                relative.append((baseline - revised) / baseline)
    return {**result, "samples": len(absolute), "relative_samples": len(relative),
            "absolute_error_rate_reduction_95": _interval(absolute), "relative_error_reduction_95": _interval(relative)}


def _priority(prediction):
    if prediction.priority is None:
        return True, 0, prediction.key
    return False, -prediction.priority, prediction.key


def _score_run(run, run_hash, reviews, claims, gold, roles, target_answers):
    _unique(run.raw_run_sha256, "raw run fingerprint")
    rows = _indexed(run.rows, lambda row: row.key)
    if rows.keys() != claims.keys():
        raise ValueError("run must contain exactly the frozen cohort")
    explicit = {key for key, row in rows.items() if row.decision != "Abstain"}
    if any(rows[key].priority is not None for key in rows.keys() - explicit):
        raise ValueError("an abstention cannot have a selection priority")
    if reviews.keys() != explicit:
        raise ValueError("output audit must cover exactly every explicit verdict")
    faults, auditable_numeric = {}, []
    replay_counts = Counter()
    objective = {key for key, finding in gold.items() if finding.objective_fact}
    sufficient = {key for key in objective if gold[key].evidence_sufficient}
    expected_refusals = {key for key, finding in gold.items() if finding.decision == "Abstain"}
    for key in explicit:
        row = rows[key]
        _unique(row.citations, "final citation")
        _unique(row.calculation_input_citations, "calculation input citation")
        _unique(row.calculation_trace_ids, "tool trace ID")
        review = reviews[key]
        for assessment in _assessments(review):
            _validate_assessment(assessment, row, gold[key], claims[key], run.version)
        finding = _resolve(review, roles)
        faults[key] = _faults(row, gold[key], finding, run.version)
        replay_required = _replay_required(row, gold[key], run.version)
        if replay_required:
            replay_counts[finding.calculation_replay] += 1
        if row.decision == "Verified" and gold[key].numeric and key in objective:
            auditable_numeric.append(
                not faults[key] and finding.numeric_observation == "matches"
                and (not replay_required or finding.calculation_replay == "matched")
            )
    answered = explicit & objective
    chosen = sorted(answered, key=lambda key: _priority(rows[key]))[:target_answers]
    return {
        "run_sha256": run_hash,
        "objective_coverage": _ratio(len(answered), len(objective)),
        "sufficient_answered": len(explicit & sufficient),
        "evidence_sufficient_coverage": _ratio(len(explicit & sufficient), len(sufficient)),
        "correct_abstentions": len(expected_refusals - explicit),
        "correct_abstention_rate": _ratio(len(expected_refusals - explicit), len(expected_refusals)),
        "non_objective_explicit": len(explicit - objective),
        "verified_numeric": len(auditable_numeric),
        "verified_numeric_with_valid_provenance": sum(auditable_numeric),
        "required_calculation_replay": dict(sorted(replay_counts.items())),
        "natural": _totals(answered, faults, claims),
        "matched": _totals(chosen, faults, claims) if len(chosen) == target_answers else None,
    }


def evaluate(*, policy_bytes, cohort_bytes, gold_bytes, v1_bytes, v2_bytes, audit_bytes,
             signoff_bytes, expected_policy_sha256, expected_signoff_sha256):
    payloads = {"policy": policy_bytes, "cohort": cohort_bytes, "gold": gold_bytes,
                "v1": v1_bytes, "v2": v2_bytes, "audit": audit_bytes}
    fingerprints = {f"{key}_sha256": sha256(data).hexdigest() for key, data in payloads.items()}
    signoff_hash = sha256(signoff_bytes).hexdigest()
    if fingerprints["policy_sha256"] != expected_policy_sha256 or signoff_hash != expected_signoff_sha256:
        raise ValueError("frozen policy or custodian sign-off fingerprint mismatch")
    signoff = _parse(Signoff, signoff_bytes)
    if any(getattr(signoff, key) != value for key, value in fingerprints.items()):
        raise ValueError("custodian sign-off does not bind the exact input artifacts")
    policy = _parse(Policy, policy_bytes)
    cohort = _parse(Cohort, cohort_bytes)
    gold = _parse(Gold, gold_bytes)
    audit = _parse(OutputAudit, audit_bytes)
    if ({policy.cohort_sha256, gold.cohort_sha256, audit.cohort_sha256} != {fingerprints["cohort_sha256"]}
            or audit.gold_sha256 != fingerprints["gold_sha256"]):
        raise ValueError("cohort or gold fingerprint mismatch")
    reviewers = (*gold.roles.model_dump().values(), *audit.roles.model_dump().values())
    if _identity(signoff.custodian_id) in {_identity(reviewer) for reviewer in reviewers}:
        raise ValueError("custodian must be independent of the reviewers and adjudicators")
    claims = _indexed(cohort.rows, lambda row: row.key)
    labels = _indexed(gold.labels, lambda row: row.key)
    if labels.keys() != claims.keys():
        raise ValueError("gold must cover exactly the frozen cohort")
    truth = {}
    reports = {}
    for key, label in labels.items():
        claim = claims[key]
        _unique(claim.source_sha256s, "approved source fingerprint")
        if label.claim_sha256 != claim.claim_sha256:
            raise ValueError("gold claim fingerprint mismatch")
        issuer = _identity(claim.issuer_id)
        if reports.setdefault(claim.report_sha256, issuer) != issuer:
            raise ValueError("a report cannot belong to multiple issuers")
        for assessment in _assessments(label):
            _validate_gold(assessment, claim)
        truth[key] = _resolve(label, gold.roles)

    objective_count = sum(finding.objective_fact for finding in truth.values())
    sufficient_count = sum(finding.evidence_sufficient for finding in truth.values())
    if policy.target_answers > objective_count:
        raise ValueError("frozen answer count exceeds the objective cohort")
    run_hashes = {fingerprints["v1_sha256"], fingerprints["v2_sha256"]}
    reviews = {run_hash: {} for run_hash in run_hashes}
    for review in audit.reviews:
        if review.run_sha256 not in reviews or review.key in reviews[review.run_sha256]:
            raise ValueError("duplicate or unbound output review")
        reviews[review.run_sha256][review.key] = review
    variants = {}
    baseline_execution = None
    for version in ("v1", "v2"):
        run = _parse(NormalizedRun, payloads[version])
        run_hash = fingerprints[f"{version}_sha256"]
        if (run.version != version or run.cohort_sha256 != policy.cohort_sha256
                or run.execution_policy_sha256 != policy.execution_policy_sha256
                or run.pipeline_fingerprint != getattr(policy, f"{version}_pipeline_fingerprint")):
            raise ValueError("run identity or frozen execution policy mismatch")
        if version == "v1":
            baseline_execution = run.v1_execution
            if policy.require_provider_v1 and (baseline_execution is None or not baseline_execution.provider_semantic):
                raise ValueError("frozen execution policy requires provider-backed v1 semantic replay")
        elif run.v1_execution is not None:
            raise ValueError("v1 execution metadata is reserved for the legacy run")
        variants[version] = _score_run(run, run_hash, reviews[run_hash], claims, truth,
                                       audit.roles, policy.target_answers)
    baseline, revised = (variants[version]["matched"] for version in ("v1", "v2"))
    comparison = {"status": "insufficient_explicit_answers"}
    gates = {
        "blind_cohort": cohort.case_split == "blind" and len(claims) >= 150
        and len(reports) >= 10 and len(set(reports.values())) >= 5,
        "same_coverage_fact_error_reduction": False,
        "evidence_sufficient_coverage": sufficient_count > 0
        and 5 * variants["v2"]["sufficient_answered"] >= 4 * sufficient_count,
        "verified_numeric_provenance": variants["v2"]["verified_numeric"] > 0
        and variants["v2"]["verified_numeric_with_valid_provenance"] == variants["v2"]["verified_numeric"],
    }
    if baseline is not None and revised is not None:
        decrease = baseline["errors"] - revised["errors"]
        comparison = {
            "status": "scored",
            "coverage": _ratio(policy.target_answers, objective_count),
            "absolute_error_rate_reduction": decrease / policy.target_answers,
            "relative_error_reduction": _ratio(decrease, baseline["errors"]),
            "issuer_cluster_uncertainty": _issuer_bootstrap(
                baseline, revised, sorted(set(reports.values())), policy
            ),
        }
        gates["same_coverage_fact_error_reduction"] = 10 * revised["errors"] <= 7 * baseline["errors"]
    return {
        "schema_version": 1, "case_split": cohort.case_split, **fingerprints, "signoff_sha256": signoff_hash,
        "claim_count": len(claims), "objective_count": objective_count, "evidence_sufficient_count": sufficient_count,
        "report_count": len(reports), "issuer_count": len(set(reports.values())),
        "target_answers": policy.target_answers, "variants": variants, "comparison": comparison, "gates": gates,
        "v1_execution": baseline_execution.model_dump(mode="json") if baseline_execution else None,
        "comparison_gates_met": all(gates.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "cohort", "gold", "v1", "v2", "audit", "signoff"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--signoff-sha256", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = evaluate(**{
            f"{name}_bytes": getattr(args, name).read_bytes()
            for name in ("policy", "cohort", "gold", "v1", "v2", "audit", "signoff")
        }, expected_policy_sha256=args.policy_sha256, expected_signoff_sha256=args.signoff_sha256)
        payload = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                output.write(payload)
        else:
            print(payload, end="")
    except ValidationError:
        # Pydantic errors can include entire source input values.
        parser.exit(2, "Paired evaluation rejected an invalid artifact schema.\n")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Paired evaluation failed ({exc}).\n")
    if not result["comparison_gates_met"]:
        parser.exit(1, "Paired evaluation did not meet the comparison gates.\n")


if __name__ == "__main__":
    main()
