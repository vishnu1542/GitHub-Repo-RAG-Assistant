"""Local CPU inference for both repository and query vectors."""

from threading import Lock

import numpy as np

from app.embeddings.paths import model_directory

MODEL = "BAAI/bge-small-en-v1.5"
_load_lock = Lock()
_runtime = None


def local_runtime():
    global _runtime
    with _load_lock:
        if _runtime is None:
            import onnxruntime as ort
            from huggingface_hub import hf_hub_download
            from tokenizers import Padding, Tokenizer, Truncation

            directory = model_directory()
            directory.mkdir(parents=True, exist_ok=True)
            for name in ("tokenizer.json", "onnx/model.onnx"):
                if not (directory / name).is_file():
                    hf_hub_download(MODEL, name, local_dir=directory, token=False)
            tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
            tokenizer.truncation = Truncation(max_length=512)
            tokenizer.padding = Padding()
            tokenizer = tokenizer.compile()
            session = ort.InferenceSession(
                str(directory / "onnx/model.onnx"), providers=["CPUExecutionProvider"]
            )
            _runtime = tokenizer, session
        return _runtime


class LocalEmbedder:
    def _vectors(self, texts):
        tokenizer, session = local_runtime()
        encoded = tokenizer.encode_batch(texts)
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        inputs = {
            item.name: np.asarray(
                [getattr(t, fields[item.name]) for t in encoded], dtype=np.int64
            )
            for item in session.get_inputs()
        }
        # BGE uses the first token of the final hidden state, then L2 normalization.
        vectors = session.run([session.get_outputs()[0].name], inputs)[0][:, 0, :]
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if (
            vectors.shape != (len(texts), 384)
            or not np.isfinite(vectors).all()
            or np.any(norms == 0)
        ):
            raise RuntimeError("Invalid local BGE embeddings")
        return (vectors / norms).tolist()

    def embed_query(self, query):
        return self._vectors([query])[0]

    def embed_documents(self, documents):
        texts = []
        for doc in documents:
            meta = doc.metadata
            prefix = meta["file_path"][:100] + " " + " ".join(meta["symbols"])[:100]
            if meta.get("heading_path"):
                prefix = (
                    meta["file_path"][:80]
                    + " "
                    + " > ".join(meta["heading_path"])[-100:]
                )
            if meta.get("block_context"):
                prefix += " " + meta["block_context"][:60]
            body = doc.page_content
            if meta["language"] == "markdown":
                body = body.replace("|", " ").replace("_", " ").replace("`", "")
            texts.append(prefix + "\n" + body)
        return self._vectors(texts)
