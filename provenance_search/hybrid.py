import logging
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait

import numpy as np
from rank_bm25 import BM25Okapi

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


class LayoutEvidenceSearcher:
    """Fuse page ranks for PDFs and maintain a separate quota for spreadsheet rows."""

    def __init__(self, embedder=None, *, visual_encoder=None, utility_reranker=None,
                 planner=None, rrf_k=60, visual_cache=None, scope_key=None, channel_timeout=20):
        if rrf_k < 1 or channel_timeout <= 0:
            raise ValueError("rrf_k and channel_timeout must be positive")
        self.embedder = embedder
        self.utility_reranker = utility_reranker
        self.planner = planner or QueryPlanner()
        self.rrf_k = rrf_k
        self.channel_timeout = channel_timeout
        self.visual = (
            VisualPageIndex(visual_encoder, cache_dir=visual_cache, scope_key=scope_key)
            if visual_encoder is not None else None
        )
        self.evidence = []
        self._postings = {}
        self._groups = []
        self._index_faults = {}
        self._vectors = None

    def add(self, evidence, *, pdf_paths=(), approved_pdfs=None):
        combined = [*self.evidence, *evidence]
        if len({item.evidence_id for item in combined}) != len(combined):
            raise ValueError("Evidence IDs must be unique within a search index")
        texts = [_search_text(item) for item in combined]
        tokens = [_tokens(text) for text in texts]
        bm25 = BM25Okapi(tokens) if any(tokens) else None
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
        postings = defaultdict(list)
        if bm25 is not None:
            normalizers = bm25.k1 * (1 - bm25.b + bm25.b * np.asarray(bm25.doc_len) / bm25.avgdl)
            for index, frequencies in enumerate(bm25.doc_freqs):
                for term, frequency in frequencies.items():
                    weight = bm25.idf[term] * frequency * (bm25.k1 + 1) / (frequency + normalizers[index])
                    postings[term].append((index, weight))
        self._postings = {}
        for term, entries in postings.items():
            indices, weights = zip(*entries)
            self._postings[term] = np.asarray(indices, dtype=np.intp), np.asarray(weights)
        self.evidence = combined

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
        page_ranks = {
            "bm25": _ranking(lexical, pdf, self._groups, limit),
            "dense": _ranking(dense, pdf, self._groups, limit),
            "visual": {key: rank for rank, key in enumerate(visual_order[:limit], 1) if visual[key] > 0},
        }
        row_ranks = {
            "bm25": _ranking(lexical, other, self._groups, limit),
            "dense": _ranking(dense, other, self._groups, limit),
        }
        rows = self._results(other, row_ranks, lexical, dense, faults)
        pages = self._results(pdf, page_ranks, lexical, dense, faults)
        if not pages or not rows:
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
        return {
            "query": query, "query_type": query_type, "planned_queries": planned, "channel_failures": faults,
            "supporting": [{**item, "rank": rank} for rank, item in enumerate(selected, 1)],
        }

    @property
    def index_failures(self):
        """Return bounded diagnostics for explicitly requested indexing channels."""
        return self._index_faults.copy()

    def _lexical(self, queries):
        scores = np.zeros(len(self.evidence))
        if not self._postings:
            return scores
        for query in queries:
            raw = np.zeros(len(self.evidence))
            overlap = np.zeros(len(self.evidence))
            seen = set()
            for word in _tokens(query):
                if word not in self._postings:
                    continue
                indices, weights = self._postings[word]
                raw[indices] += weights
                if word not in seen:
                    overlap[indices] += 1
                    seen.add(word)
            # Some small or homogeneous corpora have zero/negative BM25 IDF.
            scores = np.maximum(scores, np.where(overlap > 0, np.maximum(raw, 0) + overlap * 1e-4, 0))
        return scores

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
