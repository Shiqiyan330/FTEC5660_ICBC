"""Local multilingual E5 encoding for the text retrieval baseline."""

from hashlib import file_digest
from pathlib import Path

import numpy as np


class LocalE5Embedder:
    """Encode passages and queries with a local E5 tokenizer and ONNX graph."""

    def __init__(self, model_path, *, max_length=384, batch_size=24, threads=4):
        if not 1 <= max_length <= 512 or batch_size < 1 or threads < 1:
            raise ValueError("Invalid E5 token, batch, or thread limit")
        import onnxruntime as ort
        import tokenizers

        root = Path(model_path).resolve()
        graph_path = root / "model_quantized.onnx"
        tokenizer_path = root / "tokenizer.json"
        asset_digests = {}
        for asset in (graph_path, tokenizer_path):
            with asset.open("rb") as stream:
                asset_digests[asset.name] = file_digest(stream, "sha256").hexdigest()
        self.identity = {
            "family": "multilingual-e5", "format": "onnx-dynamic-int8", "assets": asset_digests,
            "max_length": max_length, "onnxruntime": ort.__version__, "tokenizers": tokenizers.__version__,
        }

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(graph_path), sess_options=options, providers=["CPUExecutionProvider"])
        self.inputs = {value.name for value in self.session.get_inputs()}
        if not {"input_ids", "attention_mask"} <= self.inputs <= {"input_ids", "attention_mask", "token_type_ids"}:
            raise ValueError("Unsupported E5 graph inputs")
        if "last_hidden_state" not in {value.name for value in self.session.get_outputs()}:
            raise ValueError("Expected an E5 graph with last_hidden_state output")
        self.tokenizer = tokenizers.Tokenizer.from_file(str(tokenizer_path))
        pad_id = self.tokenizer.token_to_id("<pad>")
        if pad_id is None:
            raise ValueError("The E5 tokenizer must define its padding token")
        self.tokenizer.enable_truncation(max_length)
        self.tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")
        self.batch_size = batch_size

    def embed_documents(self, texts):
        return [
            vector
            for start in range(0, len(texts), self.batch_size)
            for vector in self._encode(texts[start:start + self.batch_size], "passage")
        ]

    def embed_query(self, text):
        return self._encode([text], "query")[0]

    def _encode(self, texts, prefix):
        encoded = self.tokenizer.encode_batch([f"{prefix}: {text}" for text in texts])
        mask = np.asarray([item.attention_mask for item in encoded], dtype=np.int64)
        feed = {
            "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
            "attention_mask": mask,
        }
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.asarray([item.type_ids for item in encoded], dtype=np.int64)
        hidden, = self.session.run(["last_hidden_state"], feed)
        weights = mask[..., None]
        pooled = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.isfinite(pooled).all() or np.any(norms == 0):
            raise ValueError("E5 produced invalid embeddings")
        return (pooled / norms).astype(np.float32)
