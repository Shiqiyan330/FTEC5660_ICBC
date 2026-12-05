import unittest
from dataclasses import replace
from unittest.mock import patch

import numpy as np

from provenance_search.hybrid import LayoutEvidenceSearcher
from provenance_search.models import Evidence


QUESTION = "What type of opinion did the Independent Auditor give on the 2024 consolidated financial statements?"
CRITIC_SUFFIX = "restatement reclassification audit qualification note consolidated 重列 重分類 保留意見"
TITLE = "INDEPENDENT AUDITOR’S REPORT"
BODY = "In our opinion, the consolidated financial statements give a true and fair view of the Group."
DOC_HASH = "a" * 64


def _block(identifier, text, box, *, page=139, document=DOC_HASH, source="annual.pdf"):
    return Evidence(identifier, text, source, "pdf", {
        "page": page, "bbox": box, "document_id": document, "layout_type": "text_block",
    })


def _fixture(heading="Our opinion", body=BODY, title=TITLE):
    return [
        _block("title", title, [48, 48, 282, 68]),
        _block("outer-opinion", "Opinion", [48, 228, 88, 243]),
        _block("heading", heading, [48, 403, 111, 415]),
        _block("body", body, [48, 423, 541, 471]),
        _block("basis", "Basis for Opinion", [48, 483, 122, 496]),
        _block("responsibility", "Auditor’s Responsibilities", [48, 580, 233, 596]),
        _block("matters", "Key Audit Matters", [48, 630, 202, 646]),
    ]


def _search(items, query=QUESTION, *, top_k=20, query_type="supporting", scores=None):
    searcher = LayoutEvidenceSearcher()
    searcher.add(items)
    # Reproduce the four preliminary page blocks that outranked the opinion body.
    if scores is None:
        scores = {"title": 3, "heading": 8, "body": 1, "basis": 5, "responsibility": 4, "matters": 2}
    lexical = np.array([float(scores.get(item.evidence_id, 0)) for item in items])
    with patch.object(searcher, "_lexical", return_value=lexical):
        return searcher.search(query, top_k, query_type=query_type)["supporting"]


def _ids(hits):
    return [hit["evidence_id"] for hit in hits]


class AuditOpinionRetrievalTests(unittest.TestCase):
    def test_recovers_original_block_for_supporting_and_counter_queries(self):
        items = _fixture()
        for kind, query in (
            ("supporting", QUESTION),
            ("supporting", "Does the 2024 independent auditor’s report express an unmodified opinion?"),
            ("supporting", "Was a qualified opinion issued by the auditor on the 2024 financial statements?"),
            ("refuting", f"Example Group 2024 {QUESTION} {CRITIC_SUFFIX}"),
        ):
            with self.subTest(kind=kind):
                hits = _search(items, query, query_type=kind)
                self.assertEqual(_ids(hits)[:2], ["heading", "body"])
                self.assertEqual(hits[1]["rank"], 2)
                self.assertEqual(
                    {key: value for key, value in hits[1].items() if key in ("evidence_id", "content", "source_file")},
                    {"evidence_id": "body", "content": BODY, "source_file": "annual.pdf"},
                )
                location = hits[1]["location"]
                self.assertEqual({key: location[key] for key in items[3].location}, items[3].location)
                self.assertEqual(location["retrieval"]["opinion_heading_id"], "heading")

    def test_recognises_each_opinion_form_with_matching_body(self):
        for heading, body in (
            ("Qualified Opinion", "In our opinion, except for the effects of the matter, the financial "
             "statements give a true and fair view of the Group."),
            ("Adverse Opinion", "In our opinion, because of the significance of the matter, the financial "
             "statements do not give a true and fair view of the Group."),
            ("Adverse Opinion", "In our opinion, because of the significance of the matter, the financial "
             "statements have not been prepared in accordance with the reporting framework."),
            ("Disclaimer of Opinion", "We do not express an opinion on the consolidated financial statements."),
        ):
            with self.subTest(heading=heading):
                self.assertEqual(_ids(_search(_fixture(heading, body)))[:2], ["heading", "body"])
                self.assertNotIn("body", _ids(_search(_fixture(heading, BODY))))

    def test_outer_opinion_heading_recovers_body_via_adjacent_subtitle(self):
        items = _fixture()
        scores = {"outer-opinion": 9, "title": 7, "basis": 5, "responsibility": 4, "heading": 2, "body": 1}
        hits = _search(items, scores=scores)
        self.assertEqual(_ids(hits)[:2], ["outer-opinion", "body"])
        retrieval = hits[1]["location"]["retrieval"]
        self.assertEqual(retrieval["opinion_heading_id"], "heading")
        self.assertEqual(retrieval["opinion_trigger_id"], "outer-opinion")
        scores["heading"] = 8
        self.assertEqual(_ids(_search(items, scores=scores))[:3], ["outer-opinion", "body", "heading"])

    def test_traditional_and_simplified_chinese_requests_and_source_text(self):
        for title, question, heading, body in (
            ("獨立核數師報告", "2024 年綜合財務報表的獨立核數師意見是無保留意見還是保留意見？", "意見",
             "我們認為，該等綜合財務報表真實而中肯地反映貴集團的財務狀況。"),
            ("独立审计师报告", "独立审计师对2024年合并财务报表出具了哪种审计意见？", "保留意见",
             "我们认为，除相关事项的影响外，上述财务报表公允反映了该集团财务状况。"),
        ):
            with self.subTest(title=title):
                self.assertEqual(_ids(_search(_fixture(heading, body, title), question))[:2], ["heading", "body"])

    def test_only_explicit_audit_opinion_requests_trigger(self):
        items = _fixture()
        baseline = ["heading", "basis", "responsibility", "title"]
        for query in (
            "What were the auditor’s responsibilities for the audit of the consolidated financial statements?",
            "Which accounting estimates were significant to the auditor’s opinion?",
            "What were the key audit matters in the 2024 independent auditor’s report?",
            "What type of opinion did the board give on financing?",
            "What is the auditor’s opinion on management's financing strategy?",
            f"What were consolidated total assets in 2024? {CRITIC_SUFFIX}",
            CRITIC_SUFFIX,
            "獨立核數師報告中列載了哪些關鍵審計事項？",
            "哪些估計對審計意見有重大影響？",
        ):
            with self.subTest(query=query):
                self.assertEqual(_ids(_search(items, query)), baseline)

    def test_requires_unambiguous_locatable_sections_in_same_document_page_and_column(self):
        items = _fixture()
        alternate_heading = _block("duplicate-heading", "Opinion", [48, 400, 100, 413])
        alternate_body = _block("duplicate-body", BODY, [48, 424, 539, 475])
        disjoint_column = _block("body", BODY, [150, 423, 541, 471])
        malformed_box = _block("body", BODY, [48, 423, 44, 471])
        missing_fingerprint = _block("body", BODY, items[3].location["bbox"], document=None)
        for label, corpus in {
            "missing title": items[1:],
            "title only in metadata": [replace(items[0], content="Annual Report",
                location={**items[0].location, "heading": TITLE}), *items[1:]],
            "missing heading": items[:2] + items[3:],
            "missing body": items[:3] + items[4:],
            "ambiguous heading": [*items, alternate_heading],
            "ambiguous body": [*items, alternate_body],
            "other column": [*items[:3], disjoint_column, *items[4:]],
            "invalid geometry": [*items[:3], malformed_box, *items[4:]],
            "missing fingerprint": [*items[:3], missing_fingerprint, *items[4:]],
            "different fingerprint": [replace(items[0], location={**items[0].location, "document_id": "b" * 64}),
                                      *items[1:]],
            "different filename": [replace(items[0], source_file="other.pdf"), *items[1:]],
            "different page": [replace(items[0], location={**items[0].location, "page": 138}), *items[1:]],
            "body in another document": [*items[:3], replace(items[3], location={
                **items[3].location, "document_id": "b" * 64,
            }), *items[4:]],
            "body on another page": [*items[:3], replace(items[3], location={
                **items[3].location, "page": 140,
            }), *items[4:]],
        }.items():
            with self.subTest(label=label):
                scores = {item.evidence_id: 8 - index for index, item in enumerate(items) if item.evidence_id != "body"}
                self.assertNotIn("body", _ids(_search(corpus, scores=scores)))

    def test_preserves_quota_top_k_and_existing_body(self):
        items = _fixture()
        row = Evidence("row", "Consolidated financial statements", "annual.xlsx", "table", {"sheet": "2024", "row": 2})
        scores = {"heading": 8, "basis": 5, "responsibility": 4, "row": 3, "title": 2, "matters": 1}
        self.assertEqual(_ids(_search([*items, row], top_k=4, scores=scores)), ["heading", "body", "row", "basis"])
        self.assertEqual(_ids(_search([*items, row], top_k=2, scores=scores)), ["heading", "row"])
        self.assertEqual(len(_search([*items, row], top_k=1, scores=scores)), 1)
        scores["body"] = 9
        hits = _search(items, scores=scores)
        self.assertEqual(_ids(hits).count("body"), 1)
        self.assertNotIn("opinion_heading_id", hits[0]["location"]["retrieval"])
