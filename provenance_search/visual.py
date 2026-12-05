import json
from collections import Counter
from pathlib import Path
from threading import Lock
from uuid import uuid4

import numpy as np

from .layout import document_fingerprint


def _weight_files(path):
    return sorted(
        entry for entry in path.iterdir()
        if entry.is_file() and (entry.suffix == ".safetensors" or entry.name.endswith(".bin"))
    )


def _tokens(matrix):
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim != 2 or not matrix.size or not np.isfinite(matrix).all():
        raise ValueError("Visual embeddings must contain finite token vectors")
    lengths = np.linalg.norm(matrix, axis=1)
    return matrix[lengths > 1e-8] / lengths[lengths > 1e-8, None]


def maxsim(query, page) -> float:
    query, page = _tokens(query), _tokens(page)
    if not len(query) or not len(page) or query.shape[1] != page.shape[1]:
        raise ValueError("MaxSim requires compatible query and page token vectors")
    return float((query @ page.T).max(axis=1).sum())


class ColQwenEncoder:
    """Load pre-staged weights for local multi-vector retrieval on first use."""

    def __init__(self, model_path, *, device="cuda", max_visual_tokens=384, revision=None,
                 base_model_path=None, query_prefix=None):
        path = Path(model_path)
        if not path.is_dir():
            raise ValueError("A pre-staged local visual-model directory is required")
        if max_visual_tokens < 1:
            raise ValueError("max_visual_tokens must be positive")
        self.path = path.resolve()
        self.device = device
        self.max_visual_tokens = max_visual_tokens
        self.revision = revision
        self.base_path = Path(base_model_path).resolve() if base_model_path is not None else None
        self.query_prefix = query_prefix
        if self.base_path is not None and not self.base_path.is_dir():
            raise ValueError("A pre-staged local base model directory is required for an adapter")
        if self.base_path is None and (path / "adapter_config.json").is_file():
            raise ValueError("Provide base_model_path for an adapter or use a merged local checkpoint")
        weights = _weight_files(path)
        if not weights or (self.base_path is not None and not _weight_files(self.base_path)):
            raise ValueError("The local checkpoint does not contain model weights")
        preprocessor = path / "preprocessor_config.json"
        image_processor = None
        if self.base_path is None and preprocessor.is_file():
            image_processor = json.loads(preprocessor.read_text(encoding="utf-8")).get("image_processor_type")
        if self.base_path is not None:
            processor_limit = "max_num_visual_tokens"
        elif image_processor in {"Idefics3ImageProcessor", "Idefics3ImageProcessorFast"}:
            processor_limit = "native_image_grid"
        else:
            processor_limit = "max_pixels"
        self.token_configuration = {
            "requested_visual_tokens": max_visual_tokens,
            "image_processor": image_processor,
            "processor_limit": processor_limit,
        }
        self._model = None
        self._processor = None
        self._lock = Lock()
        configuration = {}
        for root in [path] if self.base_path is None else [path, self.base_path]:
            configuration[str(root.resolve())] = {
                "config": {entry.name: document_fingerprint(entry) for entry in root.glob("*.json")},
                "weights": [(entry.name, entry.stat().st_size, entry.stat().st_mtime_ns) for entry in _weight_files(root)],
            }
        identity = {
            "model_path": str(self.path), "revision": revision, "max_visual_tokens": max_visual_tokens,
            "configuration": configuration, "base_model_path": str(self.base_path), "device": device,
            "query_prefix": query_prefix,
        }
        self.cache_identity = json.dumps(identity, sort_keys=True)

    def _encoder(self):
        if self._model is None:
            if self.base_path is None:
                from sentence_transformers import MultiVectorEncoder

                processor_kwargs = {}
                if self.token_configuration["processor_limit"] == "max_pixels":
                    processor_kwargs["max_pixels"] = self.max_visual_tokens * 28 * 28
                self._model = MultiVectorEncoder(
                    str(self.path), device=self.device, local_files_only=True, trust_remote_code=False,
                    revision=self.revision, processor_kwargs=processor_kwargs,
                    model_kwargs={"dtype": "bfloat16" if str(self.device).startswith("cuda") else "float32"},
                )
            else:
                import torch
                from colpali_engine.models import ColQwen2_5, ColQwen2_5_Processor
                from peft import PeftModel

                dtype = torch.bfloat16 if str(self.device).startswith("cuda") else torch.float32
                base = ColQwen2_5.from_pretrained(
                    str(self.base_path), local_files_only=True, torch_dtype=dtype,
                )
                self._processor = ColQwen2_5_Processor.from_pretrained(
                    str(self.path), local_files_only=True, max_num_visual_tokens=self.max_visual_tokens,
                )
                if self.query_prefix is not None:
                    self._processor.query_prefix = self.query_prefix
                self._model = PeftModel.from_pretrained(base, str(self.path), local_files_only=True).to(self.device).eval()
        return self._model

    def _encode_adapter(self, inputs):
        import torch

        with torch.inference_mode():
            output = self._model(**inputs.to(self.device))
        return [item.float().cpu().numpy() for item in output]

    def encode_images(self, images):
        with self._lock:
            encoder = self._encoder()
            if self._processor is not None:
                return self._encode_adapter(self._processor.process_images(images))
            return encoder.encode_document(images, batch_size=len(images), convert_to_numpy=True)

    def encode_query(self, query):
        with self._lock:
            encoder = self._encoder()
            if self._processor is not None:
                return self._encode_adapter(self._processor.process_queries([query]))[0]
            options = {} if self.query_prefix is None else {"prompt": self.query_prefix}
            return encoder.encode_query([query], convert_to_numpy=True, **options)[0]


class VisualPageIndex:
    def __init__(self, encoder, *, cache_dir=None, scope_key=None):
        if cache_dir is not None and not scope_key:
            raise ValueError("A case scope is required for persistent visual embeddings")
        self.encoder = encoder
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.scope_key = scope_key
        self.pages = {}

    def metadata(self):
        shapes = Counter(page.shape for page in self.pages.values())
        return {
            "token_configuration": getattr(self.encoder, "token_configuration", None),
            "indexed_pages": len(self.pages),
            "page_embedding_shapes": [
                {"shape": list(shape), "pages": count} for shape, count in sorted(shapes.items())
            ],
        }

    def add(self, paths, *, approved_pdfs=None, batch_size=4, dpi=120):
        import hashlib

        paths = tuple(paths)
        if paths and approved_pdfs is not None:
            raise ValueError("Choose either authorized PDF bytes or direct PDF paths")
        sources = approved_pdfs.items() if approved_pdfs is not None else ((path, None) for path in paths)
        sources = [(Path(path), content) for path, content in sources]
        if approved_pdfs is not None and any(not isinstance(content, bytes) for _, content in sources):
            raise ValueError("Authorized PDF input must contain bytes")
        if not sources:
            return

        import pymupdf
        from PIL import Image

        pages = {}
        for path, content in sources:
            fingerprint = hashlib.sha256(content).hexdigest() if content is not None else document_fingerprint(path)
            identity = getattr(self.encoder, "cache_identity", None)
            cache_key = hashlib.sha256(
                f"{self.scope_key}|{fingerprint}|{identity}|{pymupdf.__version__}|{dpi}".encode(),
            ).hexdigest()
            cache_path = self.cache_dir / cache_key if self.cache_dir is not None and identity else None
            source = pymupdf.open(stream=content, filetype="pdf") if content is not None else pymupdf.open(path)
            with source as document:
                for start in range(0, len(document), batch_size):
                    batch = []
                    for index in range(start, min(start + batch_size, len(document))):
                        number = index + 1
                        cached = cache_path / f"{number}.npy" if cache_path else None
                        if cached is not None and cached.is_file():
                            cached_vectors = self._load_cached(cached)
                            if cached_vectors is not None:
                                pages[(fingerprint, number)] = cached_vectors
                                continue
                        pixmap = document[index].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
                        batch.append((number, cached, Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)))
                    if not batch:
                        continue
                    vectors = self.encoder.encode_images([image for _, _, image in batch])
                    for (number, cached, _), vector in zip(batch, vectors, strict=True):
                        page_vectors = _tokens(vector).astype(np.float16)
                        if not len(page_vectors):
                            raise ValueError("Vision encoder returned an empty page")
                        pages[(fingerprint, number)] = page_vectors
                        if cached is not None:
                            cached.parent.mkdir(parents=True, exist_ok=True)
                            temporary = cached.with_name(f".{cached.name}.{uuid4().hex}")
                            try:
                                with temporary.open("wb") as stream:
                                    np.save(stream, page_vectors, allow_pickle=False)
                                temporary.replace(cached)
                            finally:
                                temporary.unlink(missing_ok=True)
        self.pages.update(pages)

    @staticmethod
    def _load_cached(cached):
        try:
            tokens = _tokens(np.load(cached, allow_pickle=False)).astype(np.float16)
            return tokens if len(tokens) else None
        except (OSError, ValueError):
            return None

    def scores(self, query):
        if not self.pages:
            return {}
        query = _tokens(self.encoder.encode_query(query))
        if not len(query):
            raise ValueError("Vision encoder returned an empty query")
        return {
            key: float((query @ page.astype(np.float32).T).max(axis=1).sum())
            for key, page in self.pages.items()
        }
