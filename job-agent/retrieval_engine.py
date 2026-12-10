"""Local MiniLM retrieval. Lexical retrieval remains available without model weights."""
import math
import os
import re
from functools import lru_cache

MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def normalize(text):
    return " ".join(text.casefold().split())


@lru_cache(maxsize=1)
def model():
    try:
        # The runtime only uses cached weights. Avoid importing PyTorch in every
        # Chromium worker when this host has no local model to load.
        from huggingface_hub import try_to_load_from_cache
        if not isinstance(try_to_load_from_cache(MODEL, "modules.json"), str):
            return None
        from sentence_transformers import SentenceTransformer
        return SentenceTransformer(MODEL, local_files_only=True, device="cpu", trust_remote_code=False)
    except Exception:
        return None


def embeddings(texts):
    encoder = model()
    if not texts or encoder is None:
        return []
    try:
        return encoder.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()
    except Exception:
        return []


def retrieve(query, records, limit=6):
    if not records:
        return []
    texts = [f"{r['source']} {r['text']}" for r in records]
    vectors = embeddings([query])
    rank = []
    if vectors:
        missing = [i for i,r in enumerate(records) if not r.get("embedding")]
        cached = {i: r["embedding"] for i,r in enumerate(records) if r.get("embedding")}
        cached.update(zip(missing, embeddings([texts[i] for i in missing])))
        rank = [sum(a*b for a,b in zip(vectors[0], cached.get(i, []))) for i in range(len(records))]
    else:
        words = set(re.findall(r"\w+", normalize(query)))
        for text in texts:
            tokens = set(re.findall(r"\w+", normalize(text)))
            rank.append(len(tokens & words) / math.sqrt(max(1, len(tokens) * len(words))))
    try:
        threshold = float(os.getenv("RETRIEVAL_THRESHOLD", "0.22"))
    except ValueError:
        threshold = 0.22
    indices = sorted(range(len(records)), key=rank.__getitem__, reverse=True)
    return [{k: v for k,v in records[i].items() if k != "embedding"} for i in indices[:limit] if rank[i] >= threshold]

