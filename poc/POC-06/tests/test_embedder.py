from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
from finintel_poc06.embedder import QUERY_INSTRUCTION, BgeSmallZhEmbedder


@pytest.mark.model
def test_real_bge_model_contract() -> None:
    value = os.environ.get("POC06_MODEL_DIR")
    if not value:
        pytest.skip("POC06_MODEL_DIR is not set")
    embedder = BgeSmallZhEmbedder(Path(value), threads=2)
    assert embedder.identity.repo_id == "BAAI/bge-small-zh-v1.5"
    assert embedder.identity.dimensions == 512
    assert embedder.identity.pooling == "cls"
    assert embedder.identity.query_instruction == QUERY_INSTRUCTION
    passages = embedder.encode_passages(["分红率提高至75%", "银行净息差下降"], batch_size=2)
    queries = embedder.encode_queries(["高股息公司如何回报股东"], batch_size=1)
    assert passages.shape == (2, 512)
    assert queries.shape == (1, 512)
    assert np.isfinite(passages).all()
    assert np.isfinite(queries).all()
    assert np.allclose(np.linalg.norm(passages, axis=1), 1.0, atol=1e-5)
    assert np.allclose(np.linalg.norm(queries, axis=1), 1.0, atol=1e-5)
    repeated = embedder.encode_queries(["高股息公司如何回报股东"], batch_size=1)
    assert np.allclose(queries, repeated, atol=1e-6)
