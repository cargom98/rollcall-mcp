"""Optional local embeddings with fastembed. Falls back to lexical matching."""
from __future__ import annotations

import hashlib
import math
import os
import threading
from array import array
from pathlib import Path
from typing import Any

MODEL_NAME = "BAAI/bge-small-en-v1.5"
DEFAULT_MODEL_DIR = Path("/workspace/rollcall-data/models")

_lock = threading.Lock()
_model: Any = None
_failed = False
_memory: dict[str, list[float]] = {}


def model_dir() -> Path:
    configured = os.environ.get("ROLLCALL_MODEL_DIR", "").strip()
    return Path(configured).expanduser() if configured else DEFAULT_MODEL_DIR


def enabled() -> bool:
    return os.environ.get("ROLLCALL_EMBEDDINGS", "auto").strip().lower() not in ("off", "0", "false", "no")


def content_hash(text: str) -> str:
    return hashlib.sha256((MODEL_NAME + "\n" + text).encode("utf-8")).hexdigest()


def _load() -> Any:
    global _model, _failed
    if _model is not None or _failed:
        return _model
    with _lock:
        if _model is not None or _failed:
            return _model
        if not enabled():
            _failed = True
            return None
        try:
            directory = model_dir()
            # Keep every download and lock file inside the configured model directory,
            # never in a hidden cache under the home directory.
            os.environ.setdefault("HF_HOME", str(directory / "hf-home"))
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            from fastembed import TextEmbedding

            cached = any(directory.glob("models--*bge-small-en-v1.5*")) if directory.exists() else False
            kwargs: dict[str, Any] = {"cache_dir": str(directory)}
            if cached and os.environ.get("ROLLCALL_ALLOW_MODEL_DOWNLOAD", "").lower() not in ("1", "true", "yes"):
                kwargs["local_files_only"] = True
            try:
                _model = TextEmbedding(MODEL_NAME, **kwargs)
            except TypeError:
                kwargs.pop("local_files_only", None)
                _model = TextEmbedding(MODEL_NAME, **kwargs)
        except Exception:
            _failed = True
            _model = None
    return _model


def available() -> bool:
    return _load() is not None


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm else vec


def embed(texts: list[str], store: Any = None) -> list[list[float]] | None:
    """Return normalized embeddings, using the SQLite cache when a store is given."""
    model = _load()
    if model is None:
        return None
    hashes = [content_hash(t) for t in texts]
    found: dict[str, list[float]] = {}
    missing: list[str] = []
    cached = store.cached_embeddings(MODEL_NAME, hashes) if store is not None else {}
    persist: dict[str, list[float]] = {}
    for h in hashes:
        if h in cached:
            found[h] = cached[h]
        elif h in _memory:
            found[h] = _memory[h]
            persist[h] = _memory[h]
        elif h not in missing:
            missing.append(h)
    if store is not None and persist:
        try:
            store.save_embeddings(MODEL_NAME, persist)
        except Exception:
            pass
    if missing:
        lookup = {}
        for h, t in zip(hashes, texts):
            lookup.setdefault(h, t)
        try:
            vectors = list(model.embed([lookup[h] for h in missing]))
        except Exception:
            return None
        fresh = {}
        for h, vec in zip(missing, vectors):
            value = _normalize([float(x) for x in vec])
            found[h] = value
            _memory[h] = value
            fresh[h] = value
        if store is not None and fresh:
            try:
                store.save_embeddings(MODEL_NAME, fresh)
            except Exception:
                pass
    return [found[h] for h in hashes]


def cosine(a: list[float], b: list[float]) -> float:
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))


def pack(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def unpack(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return list(values)
