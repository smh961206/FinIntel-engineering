from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

MODEL_REPO = "BAAI/bge-small-zh-v1.5"
MODEL_REVISION = "7999e1d3359715c523056ef9478215996d62a620"
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
MODEL_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "model.safetensors",
    "sentence_bert_config.json",
    "modules.json",
    "1_Pooling/config.json",
)


@dataclass(frozen=True, slots=True)
class ModelIdentity:
    model_key: str
    repo_id: str
    revision: str
    dimensions: int
    query_instruction: str
    normalize_embeddings: bool
    pooling: str
    license: str
    model_dir: str
    file_sha256: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "model_key": self.model_key,
            "repo_id": self.repo_id,
            "revision": self.revision,
            "dimensions": self.dimensions,
            "query_instruction": self.query_instruction,
            "normalize_embeddings": self.normalize_embeddings,
            "pooling": self.pooling,
            "license": self.license,
            "license_source": f"https://huggingface.co/{self.repo_id}/blob/{self.revision}/README.md",
            "model_dir": self.model_dir,
            "file_sha256": dict(self.file_sha256),
            "retrieved_on": "2026-12-14",
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def download_model(target: Path, revision: str = MODEL_REVISION) -> Path:
    from huggingface_hub import snapshot_download

    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=MODEL_REPO,
        revision=revision,
        local_dir=target,
        allow_patterns=list(MODEL_FILES),
    )
    configure_model_identity(target, revision=revision)
    return target


def configure_model_identity(model_dir: Path, *, revision: str) -> ModelIdentity:
    config_path = model_dir / "config.json"
    pooling_path = model_dir / "1_Pooling" / "config.json"
    model_path = model_dir / "model.safetensors"
    if not config_path.is_file() or not pooling_path.is_file() or not model_path.is_file():
        raise FileNotFoundError(
            f"incomplete model snapshot at {model_dir}; expected config, pooling and safetensors"
        )
    config: dict[str, Any] = json.loads(config_path.read_text())
    pooling: dict[str, Any] = json.loads(pooling_path.read_text())
    dimensions = int(config["hidden_size"])
    if dimensions != 512:
        raise ValueError(f"expected BGE-small-zh-v1.5 dimensions=512, got {dimensions}")
    if not pooling.get("pooling_mode_cls_token", False):
        raise ValueError("expected official CLS pooling configuration")
    hashes = tuple(
        (relative, sha256_file(model_dir / relative))
        for relative in MODEL_FILES
        if (model_dir / relative).is_file()
    )
    if "model.safetensors" not in {name for name, _ in hashes}:
        raise FileNotFoundError("model.safetensors is required for deterministic hashing")
    weight_hash = dict(hashes)["model.safetensors"]
    return ModelIdentity(
        model_key=f"{MODEL_REPO}@{weight_hash[:16]}",
        repo_id=MODEL_REPO,
        revision=revision,
        dimensions=dimensions,
        query_instruction=QUERY_INSTRUCTION,
        normalize_embeddings=True,
        pooling="cls",
        license="MIT",
        model_dir=str(model_dir),
        file_sha256=hashes,
    )


class BgeSmallZhEmbedder:
    """CPU-only inference using the official BGE weights and documented settings."""

    def __init__(self, model_dir: Path, *, threads: int = 4) -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.identity = configure_model_identity(model_dir, revision=MODEL_REVISION)
        self._torch = torch
        self._device = torch.device("cpu")
        self._tokenizer = AutoTokenizer.from_pretrained(
            str(model_dir), local_files_only=True, use_fast=True
        )
        self._model = AutoModel.from_pretrained(
            str(model_dir), local_files_only=True, use_safetensors=True
        )
        self._model.to(self._device)
        self._model.eval()
        torch.set_num_threads(threads)
        self.threads = threads

    def encode_passages(
        self, texts: list[str], *, batch_size: int = 64, max_length: int = 512
    ) -> NDArray[np.float32]:
        return self._encode(texts, batch_size=batch_size, max_length=max_length)

    def encode_queries(
        self, queries: list[str], *, batch_size: int = 64, max_length: int = 512
    ) -> NDArray[np.float32]:
        prefixed = [f"{QUERY_INSTRUCTION}{query}" for query in queries]
        return self._encode(prefixed, batch_size=batch_size, max_length=max_length)

    def _encode(self, texts: list[str], *, batch_size: int, max_length: int) -> NDArray[np.float32]:
        torch = self._torch
        batches: list[NDArray[np.float32]] = []
        with torch.inference_mode():
            for offset in range(0, len(texts), batch_size):
                batch = texts[offset : offset + batch_size]
                encoded = self._tokenizer(
                    batch,
                    padding=True,
                    truncation=True,
                    max_length=max_length,
                    return_tensors="pt",
                )
                encoded = {key: value.to(self._device) for key, value in encoded.items()}
                output = self._model(**encoded)
                cls_vector = output.last_hidden_state[:, 0, :]
                normalized = torch.nn.functional.normalize(cls_vector, p=2, dim=1)
                array = normalized.detach().cpu().numpy().astype(np.float32, copy=False)
                if array.ndim != 2 or array.shape[1] != self.identity.dimensions:
                    raise AssertionError(f"unexpected embedding shape: {array.shape}")
                if not np.isfinite(array).all():
                    raise AssertionError("non-finite embedding produced")
                norms = np.linalg.norm(array, axis=1)
                if not np.allclose(norms, 1.0, atol=1e-5, rtol=0):
                    raise AssertionError(f"embedding not normalized: {norms[:3]}")
                batches.append(array)
        if not batches:
            return np.empty((0, self.identity.dimensions), dtype=np.float32)
        return np.concatenate(batches, axis=0)
