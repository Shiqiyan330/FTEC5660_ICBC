import logging
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait

import numpy as np
from rank_bm25 import BM25Okapi

from .guarantee_evidence import guarantee_page_key, supplement_guarantee_evidence
from .note_evidence import supplement_note_evidence
from .planner import QueryPlanner
from .searcher import _tokens
from .visual import VisualPageIndex


_LOG = logging.getLogger(__name__)
_ALIASES = {
    "流動資產": "current assets", "流动资产": "current assets",
    "流動負債": "current liabilities", "流动负债": "current liabilities",
    "流動比率": "current ratio", "流动比率": "current ratio",
    "押記": "registered charge", "押记": "registered charge",
    "或有負債": "contingent liabilities", "或有负债": "contingent liabilities",
    "關聯方": "related party", "关联方": "related party",
    "持續經營": "going concern", "持续经营": "going concern",
}
_METRIC_WORDS = {
    "current ratio": ("current assets", "current liabilities"),
    "registered charge": ("registered", "charge", "discharged"),
    "quick ratio": ("current assets", "current liabilities", "inventories"),
}
_AUDITOR = r"(?:the )?(?:(?:fy\s*)?(?:19|20)\d{2} )?(?:independent )?auditors?(?:[’'] report|[’']s report)?"
_AUDIT_OPINION = r"(?:audit opinion|(?:independent )?auditors?[’']s? opinion)"
_OPINION_TYPE = r"(?:unmodified|unqualified|qualified|adverse|clean|disclaimer of)"
_OPINION_VERB = r"(?:give|given|issue|issued|express|expressed|provide|provided)"
_OPINION_SCOPE = (
    r"(?=$|[?!。？]| (?:on|for|in|about|regarding) (?:[^.!?]{0,100}\bfinancial statements\b|"
    r"(?:the )?(?:fiscal year |year |fy\s*)?(?:19|20)\d{2}\b))"
)
_AUDIT_OPINION_QUESTION = re.compile(
    rf"\b(?:what|which) (?:(?:type|kind|form) of )?(?:audit )?opinion "
    rf"(?:did|does|has) {_AUDITOR} {_OPINION_VERB}\b{_OPINION_SCOPE}|"
    rf"\b(?:what|which) (?:type|kind|form) of {_AUDIT_OPINION}\b{_OPINION_SCOPE}|"
    rf"\b(?:what|which) (?:was|is) (?:the )?{_AUDIT_OPINION}\b{_OPINION_SCOPE}|"
    rf"\b(?:was|is) (?:the )?{_AUDIT_OPINION} {_OPINION_TYPE}\b|"
    rf"\b(?:was|is) (?:an? |the )?{_OPINION_TYPE} (?:audit )?opinion "
    rf"(?:given|issued|expressed|provided) by {_AUDITOR}\b{_OPINION_SCOPE}|"
    rf"\b(?:did|does|has) {_AUDITOR} (?:"
    rf"{_OPINION_VERB} (?:an? |the )?(?:{_OPINION_TYPE} )?(?:audit )?opinion\b|"
    rf"(?:disclaim|decline to express) (?:an? |the )?opinion\b){_OPINION_SCOPE}",
    re.I,
)
_ZH_AUDITOR_ROLE = r"(?:核[數数][師师]|[審审][計计][師师])"
_ZH_AUDITOR = rf"(?:獨立|独立)?{_ZH_AUDITOR_ROLE}"
_ZH_OPINION_TYPE = r"(?:[無无]保留|保留|否定|[無无]法(?:表示|[發发]表)|不[發发]表)"
_ZH_AUDIT_OPINION_QUESTION = re.compile(
    rf"(?:{_ZH_AUDITOR}(?:[報报]告)?的?|[審审][計计])\s*意[見见]\s*"
    rf"(?:是(?:什[麼么]|哪|{_ZH_OPINION_TYPE})|的?[類类]型|[為为]何|[屬属][於于]哪|"
    rf"是否(?:[為为]|[屬属][於于])?\s*{_ZH_OPINION_TYPE}|"
    rf"(?:[為为]|[屬属][於于])\s*{_ZH_OPINION_TYPE})|"
    rf"{_ZH_AUDITOR}(?:[報报]告)?[^。！？?!]{{0,40}}?"
    rf"(?:[發发]表|出具|[給给]出|[發发]出)(?:了|的是|的)?\s*"
    rf"(?:何[種种類类]|哪一?[種种類类]|什[麼么]|{_ZH_OPINION_TYPE})(?:[審审][計计])?意[見见]",
)
_AUDITOR_REPORT = re.compile(
    rf"(?:independent auditors?[’']s? report(?: to (?:the )?(?:shareholders|members)\b.{{0,160}})?|"
    rf"(?:獨立|独立){_ZH_AUDITOR_ROLE}[報报]告[書书]?)",
    re.I,
)
_OPINION_HEADINGS = {
    "opinion": "unmodified", "our opinion": "unmodified",
    "unmodified opinion": "unmodified", "unqualified opinion": "unmodified",
    "意見": "unmodified", "意见": "unmodified",
    "無保留意見": "unmodified", "无保留意见": "unmodified",
    "qualified opinion": "qualified", "保留意見": "qualified", "保留意见": "qualified",
    "adverse opinion": "adverse", "否定意見": "adverse", "否定意见": "adverse",
    "disclaimer of opinion": "disclaimer", "無法表示意見": "disclaimer",
    "无法表示意见": "disclaimer", "不發表意見": "disclaimer", "不发表意见": "disclaimer",
}
_OPINION_BODIES = {
    "unmodified": re.compile(
        r"^in our opinion\b(?![^.!?]*\b(?:except for|because of the significance|do(?:es)? not)\b)"
        r"[^.!?]*\b(?:give(?:s)? a true and fair view|present(?:s)? fairly|"
        r"(?:is|are|has been|have been) prepared,? in all material respects)\b|"
        r"^(?:我們|我们|吾等)(?:認為|认为)[，, ]*(?!除|由於|由于)[^。]*(?:真實而中肯|真实而中肯|"
        r"真實及公平|真实及公平|在所有重大方面)", re.I,
    ),
    "qualified": re.compile(
        r"^in our opinion,? except for\b|^(?:我們|我们|吾等)(?:認為|认为)[，, ]*除[^。]*影[響响]外",
        re.I,
    ),
    "adverse": re.compile(
        r"^(?:in our opinion,? )?because of the significance\b[^.!?]*"
        r"\b(?:(?:do(?:es)? not|fail(?:s)? to) (?:give a true and fair view|present fairly)|"
        r"(?:has|have) not been prepared)\b|"
        r"^(?:由於|由于|因[為为])[^。]*(?:未能|不能|並未|并未|沒有|没有)"
        r"[^。]*(?:反映|[編编]製|[編编]制)", re.I,
    ),
    "disclaimer": re.compile(
        r"^(?:because of the significance\b[^.!?]*, )?"
        r"we (?:do not express|are unable to express) an opinion\b|"
        r"^(?:我們|我们|吾等)(?:不|未能|無法|无法)[^。]*[發发]表(?:[審审][計计])?意[見见]",
        re.I,
    ),
}


def _expanded(text):
    aliases = [
        alias for name, alias in _ALIASES.items() if name in text
    ]
    lookup = f"{text} {' '.join(aliases)}".lower()
    terms = [term for name, terms in _METRIC_WORDS.items() if name in lookup for term in terms]
    return " ".join(dict.fromkeys([text, *aliases, *terms]))


def _search_text(item):
    heading = item.location.get("heading", "")
    return _expanded(f"{heading} {item.content}" if heading and not item.content.startswith(heading) else item.content)


def _ranking(scores, indices, groups, limit):
    selected = {}
    for index in sorted(indices, key=lambda index: (-scores[index], index)):
        if scores[index] <= 0:
            break
        group = groups[index]
        if group not in selected:
            selected[group] = len(selected) + 1
            if len(selected) >= limit:
                break
    return selected


def _lexical_postings(corpus):
    tokens = [_tokens(text) for text in corpus]
    if not any(tokens):
        return {}
    bm25 = BM25Okapi(tokens)
    normalizers = bm25.k1 * (1 - bm25.b + bm25.b * np.asarray(bm25.doc_len) / bm25.avgdl)
    postings = defaultdict(list)
    for index, frequencies in enumerate(bm25.doc_freqs):
        for term, frequency in frequencies.items():
            weight = bm25.idf[term] * frequency * (bm25.k1 + 1) / (frequency + normalizers[index])
            postings[term].append((index, weight))
    result = {}
    for term, entries in postings.items():
        indices, weights = zip(*entries)
        result[term] = np.asarray(indices, dtype=np.intp), np.asarray(weights)
    return result


def _lexical_scores(queries, postings, size):
    scores = np.zeros(size)
    if not postings:
        return scores
    for query in queries:
        raw = np.zeros(size)
        overlap = np.zeros(size)
        seen = set()
        for word in _tokens(query):
            if word not in postings:
                continue
            indices, weights = postings[word]
            raw[indices] += weights
            if word not in seen:
                overlap[indices] += 1
                seen.add(word)
        # Some small or homogeneous corpora have zero/negative BM25 IDF.
        scores = np.maximum(scores, np.where(overlap > 0, np.maximum(raw, 0) + overlap * 1e-4, 0))
    return scores


def _opinion_sections(evidence):
    """Keep unambiguous, locatable audit opinion heading-to-body pairs."""
    pages = defaultdict(list)
    for index, item in enumerate(evidence):
        location = item.location
        if item.source_type != "pdf" or location.get("layout_type") != "text_block":
            continue
        text = " ".join(item.content.split())
        heading = _OPINION_HEADINGS.get(text.casefold().rstrip(":："))
        body = next((kind for kind, pattern in _OPINION_BODIES.items() if pattern.match(text)), None)
        is_title = _AUDITOR_REPORT.fullmatch(text) is not None
        if not (heading or body or is_title):
            continue
        document = location.get("document_id")
        page, box = location.get("page"), location.get("bbox")
        if (not isinstance(document, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", document)
                or type(page) is not int or page < 1 or not isinstance(box, (list, tuple)) or len(box) != 4
                or not all(isinstance(value, (float, int)) and math.isfinite(value) for value in box)
                or not (box[0] < box[2] and box[1] < box[3])):
            continue
        pages[item.source_file, document, page].append((index, box, heading, body, is_title))

    sections = {}
    for page in pages.values():
        title_bottom = min((box[3] for _, box, _, _, is_title in page if is_title), default=math.inf)
        headings = [(index, box, kind) for index, box, kind, _, _ in page if kind and box[1] >= title_bottom]
        pairs = []
        for heading_index, heading_box, heading_kind in headings:
            pairs.extend(
                (heading_index, heading_box, heading_kind, index)
                for index, box, _, kind, _ in page if kind == heading_kind
                and 0 <= box[1] - heading_box[3] <= 32 and _same_column(heading_box, box)
            )
        if len(pairs) == 1:
            heading_index, local_box, local_kind, body_index = pairs[0]
            # Reports can have an earlier "Opinion" heading above a local "Our opinion" subtitle.
            for index, box, kind in headings:
                if kind == local_kind and box[1] <= local_box[1] and _same_column(box, local_box):
                    sections[evidence[index].evidence_id] = body_index, heading_index
    return sections


def _same_column(first, second):
    overlap = min(first[2], second[2]) - max(first[0], second[0])
    return abs(first[0] - second[0]) <= 45 and overlap >= 0.6 * min(first[2] - first[0], second[2] - second[0])


def _workbook_row(candidate):
    return (candidate["source_type"] == "table"
            and candidate["source_file"].lower().endswith((".xlsx", ".xls")))


def _preserve_workbook_ranks(baseline, selected, top_k):
    slots = {index: item for index, item in enumerate(baseline) if _workbook_row(item)}
    if not slots:
        return selected
    used = {item["evidence_id"] for item in slots.values()}
    ordered = []
    for item in (*selected, *baseline):
        if not _workbook_row(item) and item["evidence_id"] not in used:
            ordered.append(item)
            used.add(item["evidence_id"])
    remaining = iter(ordered)
    count = min(top_k, len(slots) + len(ordered))
    return [slots[rank] if rank in slots else next(remaining) for rank in range(count)]


class LayoutEvidenceSearcher:
    """Fuse page ranks for PDFs and maintain a separate quota for spreadsheet rows."""

    def __init__(self, embedder=None, *, visual_encoder=None, utility_reranker=None,
                 planner=None, rrf_k=60, visual_cache=None, scope_key=None, channel_timeout=20,
                 pdf_page_bm25=False, primary_statement=None, preserve_workbook_ranks=False):
        if rrf_k < 1 or channel_timeout <= 0:
            raise ValueError("rrf_k and channel_timeout must be positive")
        if primary_statement is not None and primary_statement.case_id != scope_key:
            raise ValueError("statement_scope_case_mismatch")
        self.embedder = embedder
        self.utility_reranker = utility_reranker
        self.planner = planner or QueryPlanner()
        self.rrf_k = rrf_k
        self.channel_timeout = channel_timeout
        self.pdf_page_bm25 = pdf_page_bm25
        self.primary_statement = primary_statement
        self.preserve_workbook_ranks = preserve_workbook_ranks
        self.visual = (
            VisualPageIndex(visual_encoder, cache_dir=visual_cache, scope_key=scope_key)
            if visual_encoder is not None else None
        )
        self.evidence = []
        self._postings = {}
        self._page_postings = {}
        self._page_keys = []
        self._groups = []
        self._opinion_bodies = {}
        self._index_faults = {}
        self._vectors = None

    def add(self, evidence, *, pdf_paths=(), approved_pdfs=None):
        combined = [*self.evidence, *evidence]
        if len({item.evidence_id for item in combined}) != len(combined):
            raise ValueError("Evidence IDs must be unique within a search index")
        texts = [_search_text(item) for item in combined]
        text_indices = [index for index, text in enumerate(texts) if text.strip()]
        if self.embedder is not None and text_indices:
            try:
                vectors = np.asarray(
                    self.embedder.embed_documents([texts[index] for index in text_indices]), dtype=np.float32,
                )
                if vectors.ndim != 2 or len(vectors) != len(text_indices) or not np.isfinite(vectors).all():
                    raise ValueError("The text embedding index has an invalid shape")
                norms = np.linalg.norm(vectors, axis=1, keepdims=True)
                self._vectors = np.zeros((len(texts), vectors.shape[1]), dtype=np.float32)
                self._vectors[text_indices] = vectors / np.maximum(norms, 1e-12)
                self._index_faults.pop("dense", None)
            except Exception as exc:
                self._vectors = None
                self._index_faults["dense"] = type(exc).__name__
        if self.visual is not None:
            try:
                self.visual.add(pdf_paths, approved_pdfs=approved_pdfs)
                self._index_faults.pop("visual", None)
            except Exception as exc:
                self._index_faults["visual"] = type(exc).__name__
        self._groups = [
            (item.location.get("document_id", item.source_file), item.location["page"])
            if item.source_type == "pdf" and item.location.get("page") else item.evidence_id
            for item in combined
        ]
        self._postings = _lexical_postings(texts)
        if self.pdf_page_bm25:
            pages = defaultdict(list)
            for item, key in zip(combined, self._groups, strict=True):
                if (isinstance(key, tuple) and item.content.strip()
                        and item.location.get("layout_type") in {"text_block", "footnote"}):
                    pages[key].append(item.content)
            self._page_keys = list(pages)
            self._page_postings = _lexical_postings(_expanded("\n".join(parts)) for parts in pages.values())
        self.evidence = combined
        self._opinion_bodies = _opinion_sections(combined)

    def search(self, query, top_k=20, *, query_type="supporting"):
        if not query.strip() or top_k < 1:
            raise ValueError("Search requires a non-empty query and a positive top_k")
        if not self.evidence:
            return {"query": query, "query_type": query_type, "supporting": []}

        expanded = _expanded(query)
        planned = self.planner.plan(expanded, query_type=query_type)
        lexical = self._lexical(planned)
        dense = np.zeros(len(lexical))
        visual = {}
        faults = dict(self._index_faults)
        operations = {}
        if self._vectors is not None:
            operations["dense"] = (self._dense, planned)
        if self.visual is not None and self.visual.pages:
            operations["visual"] = (self.visual.scores, expanded)
        if operations:
            executor = ThreadPoolExecutor(max_workers=len(operations))
            jobs = {executor.submit(method, value): channel for channel, (method, value) in operations.items()}
            done, pending = wait(jobs, timeout=self.channel_timeout)
            for job in done:
                channel = jobs[job]
                try:
                    if channel == "dense":
                        dense = job.result()
                    else:
                        visual = job.result()
                except Exception as exc:
                    faults[channel] = type(exc).__name__
            for job in pending:
                faults[jobs[job]] = "timeout"
                job.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
        for channel, fault in faults.items():
            _LOG.warning("Retrieval channel %s degraded: %s", channel, fault)

        pdf = [index for index, key in enumerate(self._groups) if isinstance(key, tuple)]
        other = [index for index, key in enumerate(self._groups) if not isinstance(key, tuple)]
        limit = max(top_k * 2, 20)
        visual_order = sorted(visual, key=lambda key: (-visual[key], key))
        if self.pdf_page_bm25 and self._page_postings:
            parent_scores = _lexical_scores(planned, self._page_postings, len(self._page_keys))
            sparse_page_ranks = _ranking(parent_scores, range(len(parent_scores)), self._page_keys, limit)
            parent_count = len(sparse_page_ranks)
            if parent_count < limit:
                # Keep table rows and inherited headings searchable when the native page text misses.
                fallback_indices = (index for index in pdf if self._groups[index] not in sparse_page_ranks)
                fallback_ranks = _ranking(lexical, fallback_indices, self._groups, limit - parent_count)
                sparse_page_ranks.update({key: rank + parent_count for key, rank in fallback_ranks.items()})
        else:
            sparse_page_ranks = _ranking(lexical, pdf, self._groups, limit)
        page_ranks = {
            "bm25": sparse_page_ranks,
            "dense": _ranking(dense, pdf, self._groups, limit),
            "visual": {key: rank for rank, key in enumerate(visual_order[:limit], 1) if visual[key] > 0},
        }
        row_ranks = {
            "bm25": _ranking(lexical, other, self._groups, limit),
            "dense": _ranking(dense, other, self._groups, limit),
        }
        rows = self._results(other, row_ranks, lexical, dense, faults)
        pages = self._results(pdf, page_ranks, lexical, dense, faults)
        selected = self._select(pages, rows, lexical, dense, query, query_type, top_k)
        if self.preserve_workbook_ranks and page_ranks["visual"] and any(map(_workbook_row, rows)):
            text_page_ranks = {**page_ranks, "visual": {}}
            text_pages = self._results(pdf, text_page_ranks, lexical, dense, faults)
            baseline = self._select(text_pages, rows, lexical, dense, query, query_type, top_k)
            selected = _preserve_workbook_ranks(baseline, selected, top_k)
        return {
            "query": query, "query_type": query_type, "planned_queries": planned, "channel_failures": faults,
            "supporting": [{**item, "rank": rank} for rank, item in enumerate(selected, 1)],
        }

    def _select(self, pages, rows, lexical, dense, query, query_type, top_k):
        if self.pdf_page_bm25 and pages and top_k > 1:
            row_quota = min(len(rows), max(1, top_k // 4))
            first = [item for item in pages if item["location"]["retrieval"].get("block_rank", 1) == 1]
            siblings = [item for item in pages if item["location"]["retrieval"].get("block_rank", 1) > 1]
            selected = first[:top_k - row_quota] + rows[:row_quota]
            if len(selected) < top_k:
                unused = sorted(siblings + rows[row_quota:], key=lambda item: -item["score"])
                selected.extend(unused[:top_k - len(selected)])
            selected.sort(key=lambda item: -item["score"])
        elif not pages or not rows:
            selected = (pages or rows)[:top_k]
        elif top_k == 1:
            selected = sorted(pages[:1] + rows[:1], key=lambda item: -item["score"])[:1]
        else:
            row_quota = min(len(rows), max(1, top_k // 4))
            selected = pages[:top_k - row_quota] + rows[:row_quota]
            used = {item["evidence_id"] for item in selected}
            extras = sorted(pages + rows, key=lambda item: -item["score"])
            selected.extend(item for item in extras if item["evidence_id"] not in used)
            selected = sorted(selected[:top_k], key=lambda item: -item["score"])
        if self._opinion_bodies:
            text = " ".join(query.split())
            if _AUDIT_OPINION_QUESTION.search(text) or _ZH_AUDIT_OPINION_QUESTION.search(text):
                selected = self._include_opinion_body(selected, top_k, lexical, dense)
        if self.primary_statement is not None and query_type == "supporting":
            selected = self.primary_statement.supplement(selected, self.evidence, query, top_k)
        return selected

    def _include_opinion_body(self, selected, top_k, lexical, dense):
        matches = {}
        for rank, item in enumerate(selected):
            match = self._opinion_bodies.get(item["evidence_id"])
            if match is not None:
                body_index, local_heading_index = match
                matches.setdefault(body_index, (rank, local_heading_index))
        if len(matches) != 1:
            return selected
        index, (heading_rank, local_heading_index) = next(iter(matches.items()))
        body = self.evidence[index]
        if any(item["evidence_id"] == body.evidence_id for item in selected):
            return selected
        if len(selected) == top_k:
            # A PDF sibling can replace a lower-ranked PDF block without using a row slot.
            discard = next((rank for rank in range(top_k - 1, heading_rank, -1)
                            if selected[rank]["source_type"] == "pdf"), None)
            if discard is None:
                return selected
            selected = selected[:discard] + selected[discard + 1:]
        heading = selected[heading_rank]
        candidate = body.to_dict()
        candidate.update(score=heading["score"], sparse_score=round(float(lexical[index]), 8),
                         dense_score=round(float(dense[index]), 8))
        retrieval = heading["location"]["retrieval"]
        candidate["location"]["retrieval"] = {
            key: retrieval[key] for key in ("channel_ranks", "fallbacks", "page_score")
        }
        local_heading_id = self.evidence[local_heading_index].evidence_id
        candidate["location"]["retrieval"]["opinion_heading_id"] = local_heading_id
        if heading["evidence_id"] != local_heading_id:
            candidate["location"]["retrieval"]["opinion_trigger_id"] = heading["evidence_id"]
        return [*selected[:heading_rank + 1], candidate, *selected[heading_rank + 1:]]

    @property
    def index_failures(self):
        """Return bounded diagnostics for explicitly requested indexing channels."""
        return self._index_faults.copy()

    def _lexical(self, queries):
        return _lexical_scores(queries, self._postings, len(self.evidence))

    def _dense(self, queries):
        scores = np.zeros(len(self.evidence))
        for query in queries:
            vector = np.asarray(self.embedder.embed_query(query), dtype=np.float32)
            if vector.ndim != 1 or not np.isfinite(vector).all():
                raise ValueError("The text query embedding must be a finite vector")
            vector /= max(np.linalg.norm(vector), 1e-12)
            scores = np.maximum(scores, self._vectors @ vector)
        return scores

    def _results(self, indices, ranks, lexical, dense, faults):
        sources_by_key = defaultdict(dict)
        for channel, channel_ranks in ranks.items():
            for key, rank in channel_ranks.items():
                sources_by_key[key][channel] = rank
        grouped = defaultdict(list)
        for index in indices:
            key = self._groups[index]
            if key in sources_by_key:
                grouped[key].append((index, round(float(lexical[index]), 8), round(float(dense[index]), 8)))

        selected = []
        for key, group in grouped.items():
            sources = sources_by_key[key]
            fusion = round(sum(1 / (self.rrf_k + rank) for rank in sources.values()), 8)
            is_page = isinstance(key, tuple)
            # A page receives one vote per channel. Within it, localize to matching original blocks.
            if is_page:
                localized = [entry for entry in group if entry[1] > 0 or entry[2] > 0]
                if not localized:
                    anchors = (entry for entry in group
                               if self.evidence[entry[0]].location.get("requires_visual_review"))
                    group = list(anchors)[:1]
                else:
                    localized.sort(key=lambda entry: (
                        entry[1] <= 0, -(entry[1] + entry[2]),
                        self.evidence[entry[0]].location.get("layout_type") != "table_row",
                        self.evidence[entry[0]].evidence_id,
                    ))
                    group = localized[:4]
            for local_rank, (index, sparse, dense_score) in enumerate(group, 1):
                item = self.evidence[index].to_dict()
                retrieval = {"channel_ranks": sources.copy(), "fallbacks": faults}
                score = fusion
                if is_page and localized:
                    retrieval.update(page_score=fusion, block_rank=local_rank)
                    score = round(fusion / local_rank ** 0.5, 8)
                item.update(score=score, sparse_score=sparse, dense_score=dense_score)
                item["location"]["retrieval"] = retrieval
                selected.append(item)
        return sorted(selected, key=lambda item: (-item["score"], -item["sparse_score"], -item["dense_score"]))

    def rerank(self, claim, question, candidates):
        if self.utility_reranker is None:
            return candidates
        return self.utility_reranker.rerank(claim, question, candidates)

    def recover_note_evidence(self, candidates, *, issuer, issue_date, note_class, top_k=20):
        return supplement_note_evidence(candidates, self.evidence, issuer=issuer, issue_date=issue_date,
                                        note_class=note_class, top_k=top_k)

    def recover_guarantee_evidence(self, candidates, *, role, year, approved_document_ids, top_k=20):
        approved = frozenset(document for document in (approved_document_ids or ())
                             if isinstance(document, str) and re.fullmatch(r"[a-f0-9]{64}", document))
        if not approved or not candidates or self.index_failures:
            return candidates
        keys = [guarantee_page_key(item.source_file, item.location) for item in self.evidence]
        indices = [index for index, item in enumerate(self.evidence)
                   if item.source_type == "pdf" and keys[index][1] in approved
                   and type(keys[index][2]) is int and keys[index][2] > 0]
        ranks = _ranking(self._lexical(["contingencies guarantees"]), indices, keys, 5)
        pages = defaultdict(list)
        for index in indices:
            if keys[index] in ranks:
                pages[keys[index]].append(self.evidence[index])
        return supplement_guarantee_evidence(candidates, pages.values(), role=role, year=year, top_k=top_k)
