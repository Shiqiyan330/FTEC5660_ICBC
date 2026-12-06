"""Compare retrieval runs against a split-validated, location-level relevance manifest."""

import argparse
import json
import math
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, StringConstraints


EvidenceID = Annotated[StrictStr, StringConstraints(pattern=r"\S")]
EvidenceIDs = Annotated[list[EvidenceID], Field(strict=True, min_length=1)]
RelevanceGrade = Annotated[StrictInt, Field(ge=0, le=3)]


class GoldQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: str = Field(min_length=1)
    report_id: str = Field(min_length=1)
    issuer_id: str = Field(min_length=1)
    split: Literal["development", "calibration", "blind"]
    relevance: dict[str, StrictInt]
    exact_relevance: Annotated[dict[EvidenceID, RelevanceGrade], Field(strict=True)] | None = None
    required_evidence_groups: Annotated[list[EvidenceIDs], Field(strict=True, min_length=1)] | None = None
    mandatory_counter_evidence: EvidenceIDs | None = None

    @property
    def actionable_ids(self):
        grades = self.relevance if self.exact_relevance is None else self.exact_relevance
        return {key for key, grade in grades.items() if grade >= 2}


class GoldManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: list[GoldQuery] = Field(min_length=1)


def _text_key(value):
    return " ".join(value.split()).casefold()


def validate_gold(payload):
    manifest = GoldManifest.model_validate(payload)
    query_ids = set()
    issuer_splits = {}
    reports = {}
    for row in manifest.queries:
        issuer_id, report_id = _text_key(row.issuer_id), _text_key(row.report_id)
        if not issuer_id or not report_id or not row.query_id.strip() or row.query_id in query_ids:
            raise ValueError("Gold query IDs must be nonempty and unique, with issuer/report IDs")
        query_ids.add(row.query_id)
        if issuer_splits.setdefault(issuer_id, row.split) != row.split:
            raise ValueError(f"Issuer crosses splits: {row.issuer_id}")
        if reports.setdefault(report_id, (issuer_id, row.split)) != (issuer_id, row.split):
            raise ValueError(f"Report crosses issuers or splits: {row.report_id}")
        if any(not key.strip() or not 0 <= grade <= 3 for key, grade in row.relevance.items()):
            raise ValueError(f"Relevance must use nonempty evidence IDs and integer grades 0–3: {row.query_id}")
        groups = row.required_evidence_groups or []
        if len({frozenset(group) for group in groups}) != len(groups) or any(
            len(set(group)) != len(group) for group in groups
        ):
            raise ValueError(f"Required evidence groups and their IDs must be unique: {row.query_id}")
        counter = row.mandatory_counter_evidence or []
        if len(set(counter)) != len(counter):
            raise ValueError(f"Mandatory counter-evidence IDs must be unique: {row.query_id}")
    return manifest.queries


def candidate_ranks(payload, aliases=None, *, exact=False, field="candidates", optional=False):
    """Read historical candidate dictionaries or a separate ID-only v2 run artifact."""
    if not isinstance(payload, Mapping):
        raise ValueError("A retrieval run must be a JSON object")
    if payload.get("schema_version") == "2.0" and payload.get("complete") is not True:
        raise ValueError("A complete v2 retrieval run is required")
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise ValueError("A retrieval run requires a results list")
    aliases = aliases or {}
    if not isinstance(aliases, Mapping) or any(
        not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not value.strip()
        for key, value in aliases.items()
    ):
        raise ValueError("ID alignment requires an object mapping run IDs to canonical IDs")
    if exact and len(set(aliases.values())) != len(aliases):
        raise ValueError("Exact ID alignment must be one-to-one")
    by_query = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("Each retrieval run result must be an object")
        query_id = row.get("query_id")
        if not isinstance(query_id, str) or not query_id.strip() or query_id in by_query:
            raise ValueError("A run must contain one row per query_id")
        if optional and field not in row:
            by_query[query_id] = None
            continue
        candidates = row.get(field)
        if not isinstance(candidates, list):
            raise ValueError(f"A full candidate list is required for Recall@20: {query_id} ({field})")
        evidence = [item.get("evidence_id") if isinstance(item, Mapping) else item for item in candidates]
        if any(not isinstance(key, str) or not key.strip() for key in evidence):
            raise ValueError(f"Ranked candidate IDs must be nonempty strings: {query_id}")
        if len(evidence) != len(set(evidence)):
            raise ValueError(f"Ranked candidate IDs must be unique: {query_id}")
        canonical = [aliases.get(key, key) for key in evidence]
        if exact and len(canonical) != len(set(canonical)):
            raise ValueError(f"Exact ID alignment duplicates a candidate ID: {query_id}")
        seen = set()
        ranked = []
        for key in canonical:
            ranked.append(None if key in seen else key)
            seen.add(key)
        by_query[query_id] = ranked
    return by_query


def _dcg(grades):
    return sum((2 ** grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, 1))


def _ranking_metrics(grades, ranked):
    relevant = {key for key, grade in (grades or {}).items() if grade > 0}
    if not relevant:
        return 0, None, None
    found = len(relevant.intersection(ranked[:20]))
    observed = _dcg([grades.get(key, 0) for key in ranked[:5]])
    ideal = _dcg(sorted(grades.values(), reverse=True)[:5])
    return len(relevant), found / len(relevant), observed / ideal


def _counter_audits(run, counter_ranked, exact_aliases):
    raw_audits = run.get("counter_audit", {})
    if not isinstance(raw_audits, Mapping) or set(raw_audits) - set(counter_ranked):
        raise ValueError("Counter audit must be keyed by ranked query IDs")
    audits = dict.fromkeys(counter_ranked, (None, None))
    if not raw_audits:
        return audits
    audit_rows = []
    for query_id, audit in raw_audits.items():
        if (not isinstance(audit, Mapping)
                or audit.get("counter_search_status") not in ("not_run", "complete", "degraded")
                or counter_ranked[query_id] is None):
            raise ValueError(f"Incomplete counter-evidence audit: {query_id}")
        audit_rows.append({"query_id": query_id, "assessed_counter_ids": audit.get("assessed_counter_ids")})
    ranked = candidate_ranks(run, field="counter_candidates", optional=True)
    assessed = candidate_ranks({"results": audit_rows}, field="assessed_counter_ids")
    aliases = exact_aliases or {}
    for query_id, identifiers in assessed.items():
        status = raw_audits[query_id]["counter_search_status"]
        if status == "not_run" and ranked[query_id]:
            raise ValueError(f"Counter candidates require a search: {query_id}")
        if not set(identifiers).issubset(ranked[query_id]):
            raise ValueError(f"Assessed counter-evidence must come from the counter ranking: {query_id}")
        audits[query_id] = (status, [aliases.get(identifier, identifier) for identifier in identifiers])
    return audits


def _evaluate(row, ranked, exact_ranked, counter_ranked, counter_audit):
    relevant_count, recall, ndcg = _ranking_metrics(row.relevance, ranked)
    exact_count, exact_recall, exact_ndcg = _ranking_metrics(row.exact_relevance, exact_ranked)
    actionable = row.actionable_ids
    groups = row.required_evidence_groups or []
    counter = set(row.mandatory_counter_evidence or [])
    exact_top = set(exact_ranked[:20])
    found_ids = counter.intersection(counter_ranked[:20]) if counter_ranked is not None else None
    counter_found = len(found_ids) if found_ids is not None else None
    counter_scorable = bool(counter) and counter_found is not None
    counter_status, assessed_counter = counter_audit
    assessed_found = len(found_ids.intersection(assessed_counter)) if counter and assessed_counter is not None else None
    return {
        "query_id": row.query_id,
        "relevant_count": relevant_count,
        "recall_at_20": recall,
        "ndcg_at_5": ndcg,
        "exact_relevant_count": exact_count,
        "exact_recall_at_20": exact_recall,
        "exact_ndcg_at_5": exact_ndcg,
        "actionable_count": len(actionable),
        "actionable_recall_at_20": len(actionable & exact_top) / len(actionable) if actionable else None,
        "required_evidence_group_count": len(groups),
        "required_evidence_group_complete_at_20": any(exact_top.issuperset(group) for group in groups) if groups else None,
        "mandatory_counter_evidence_count": len(counter),
        "mandatory_counter_evidence_found_at_20": counter_found,
        "mandatory_counter_evidence_recall_at_20": counter_found / len(counter) if counter_scorable else None,
        "mandatory_counter_evidence_complete_at_20": counter_found == len(counter) if counter_scorable else None,
        "counter_search_status": counter_status,
        "mandatory_counter_assessed_at_20": assessed_found,
        "mandatory_counter_unassessed_at_20": counter_found - assessed_found if assessed_found is not None else None,
    }


def evaluate_ablation(gold, runs, *, split="blind", alignments=None, exact_alignments=None):
    """Score legacy relevance and evidence coverage on independent ID alignments.

    Exact alignments only rename the same physical evidence location. Broad
    alignments can project different locations, such as mapping rows to pages.
    Mandatory counter coverage requires an explicit counter_candidates ranking.
    Assessment coverage also requires a recorded counter audit.
    """
    gold_rows = validate_gold(gold)
    target = [row for row in gold_rows if row.split == split]
    if not target:
        raise ValueError(f"No gold queries in requested split: {split}")
    if not runs:
        raise ValueError("At least one retrieval run is required")
    alignments = alignments or {}
    exact_alignments = exact_alignments or {}
    if set(alignments) - set(runs):
        raise ValueError("An alignment was supplied for an unknown run")
    if set(exact_alignments) - set(runs):
        raise ValueError("An exact alignment was supplied for an unknown run")
    counter_query_count = sum(bool(row.mandatory_counter_evidence) for row in target)
    results = {}
    baseline = None
    for label, run in runs.items():
        aliases = alignments.get(label)
        exact_aliases = exact_alignments.get(label)
        ranked = candidate_ranks(run, aliases=aliases)
        exact_ranked = candidate_ranks(run, aliases=exact_aliases, exact=True)
        counter_ranked = candidate_ranks(
            run, aliases=exact_aliases, exact=True, field="counter_candidates", optional=True,
        )
        counter_audits = _counter_audits(run, counter_ranked, exact_aliases)
        if any(row.query_id not in ranked for row in target):
            raise ValueError(f"Run {label} did not return every query for split {split}")
        details = [
            _evaluate(row, ranked[row.query_id], exact_ranked[row.query_id], counter_ranked[row.query_id],
                      counter_audits[row.query_id])
            for row in target
        ]
        scores = {}
        for key in ("recall_at_20", "ndcg_at_5", "exact_recall_at_20", "exact_ndcg_at_5"):
            values = [row[key] for row in details if row[key] is not None]
            scores[key] = mean(values) if values else None
        if baseline is None:
            baseline = scores
        delta = {
            key: value - baseline[key] if value is not None and baseline[key] is not None else None
            for key, value in scores.items()
        }
        coverage = {}
        counter_observed = sum(
            row["mandatory_counter_evidence_complete_at_20"] is not None for row in details
        )
        for key in ("actionable_recall_at_20", "required_evidence_group_complete_at_20"):
            evaluated = [row[key] for row in details if row[key] is not None]
            coverage[key] = mean(evaluated) if evaluated else None
        for key in ("mandatory_counter_evidence_recall_at_20", "mandatory_counter_evidence_complete_at_20"):
            coverage[key] = (
                mean(row[key] for row in details if row[key] is not None)
                if counter_observed and counter_observed == counter_query_count else None
            )
        audited = [row for row in details if row["mandatory_counter_assessed_at_20"] is not None]
        assessed = sum(row["mandatory_counter_assessed_at_20"] for row in audited)
        found = sum(row["mandatory_counter_evidence_found_at_20"] for row in audited)
        all_audited = bool(audited) and len(audited) == counter_query_count
        results[label] = {
            **scores, **coverage, "counter_queries_with_explicit_ranking": counter_observed,
            "counter_queries_with_assessment_audit": len(audited),
            "mandatory_counter_search_status_counts": dict(Counter(row["counter_search_status"] for row in audited)),
            "mandatory_counter_unassessed_at_20": found - assessed if all_audited else None,
            "mandatory_counter_assessment_coverage_of_retrieved_at_20": assessed / found if all_audited and found else None,
            "delta_vs_first_run": delta, "aligned_ids": len(aliases or {}), "queries": details,
        }
    return {
        "split": split, "queries": len(target), "queries_with_gold": sum(any(row.relevance.values()) for row in target),
        "queries_with_exact_gold": sum(any((row.exact_relevance or {}).values()) for row in target),
        "queries_with_actionable_gold": sum(bool(row.actionable_ids) for row in target),
        "queries_with_required_evidence_groups": sum(bool(row.required_evidence_groups) for row in target),
        "queries_with_mandatory_counter_evidence": counter_query_count,
        "reports": len({_text_key(row.report_id) for row in target}),
        "issuers": len({_text_key(row.issuer_id) for row in target}),
        "baseline_run": next(iter(runs)), "runs": results,
    }


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _named_files(specifications):
    payloads = {}
    for spec in specifications:
        name, separator, path = spec.partition("=")
        if not separator or not name.strip() or not path or name in payloads:
            raise ValueError("Use a unique NAME=PATH for each input")
        payloads[name] = _load(path)
    return payloads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gold", type=Path)
    parser.add_argument("--run", action="append", required=True, help="Name and candidate file: NAME=PATH")
    parser.add_argument("--alignment", action="append", default=[], help="Broad run-ID projection file: NAME=PATH")
    parser.add_argument("--exact-alignment", action="append", default=[],
                        help="One-to-one ID mapping for identical evidence locations: NAME=PATH")
    parser.add_argument("--split", default="blind", choices=("development", "calibration", "blind"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        payload = evaluate_ablation(
            _load(args.gold), _named_files(args.run), split=args.split, alignments=_named_files(args.alignment),
            exact_alignments=_named_files(args.exact_alignment),
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
