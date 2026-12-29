"""Small, dependency-free TF-IDF similarity and inventory scoring."""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

STOPWORDS = set("""
a an and are as at be been by can could do does for from has have how i in into is it
its me my of on or our please should that the their them this to was we what when where
which who will with would you your bot bots agent agents handles handle
""".split())


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)
    return [_stem(w) for w in words if w not in STOPWORDS]


class TfIdf:
    def __init__(self, documents: list[str]):
        self.n = len(documents)
        df: Counter[str] = Counter()
        for doc in documents:
            df.update(set(tokenize(doc)))
        self.df = df

    def vector(self, text: str) -> dict[str, float]:
        vec = {}
        for term, count in Counter(tokenize(text)).items():
            idf = math.log((1 + self.n) / (1 + self.df.get(term, 0))) + 1.0
            vec[term] = (1.0 + math.log(count)) * idf
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm:
            vec = {k: v / norm for k, v in vec.items()}
        return vec


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return max(0.0, min(1.0, sum(v * b.get(k, 0.0) for k, v in a.items())))


def jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def route(agents: list[dict[str, Any]], request: str) -> list[dict[str, Any]]:
    active = [a for a in agents if a["status"] == "active"]
    docs = [f'{a["name"]} {a["purpose"]} {a["section"]}' for a in active]
    model = TfIdf(docs)
    query = model.vector(request)
    matches = []
    for agent, doc in zip(active, docs):
        score = cosine(query, model.vector(doc))
        if score > 0:
            matches.append({
                "agent_id": agent["agent_id"],
                "name": agent["name"],
                "purpose": " ".join(agent["purpose"].split()),
                "score": round(score, 4),
            })
    matches.sort(key=lambda m: (-m["score"], m["name"].casefold(), m["agent_id"]))
    return matches[:3]


def _access(agent: dict[str, Any], kind: str) -> set[str]:
    return {f"{kind}:{v.strip().casefold()}" for v in agent[kind]}


def overlaps(agents: list[dict[str, Any]], threshold: float) -> list[dict[str, Any]]:
    included = [a for a in agents if a["status"] in ("pending", "active")]
    model = TfIdf([a["purpose"] for a in included])
    vectors = [model.vector(a["purpose"]) for a in included]
    access = [_access(a, "connectors") | _access(a, "accounts") for a in included]
    result = []
    for i in range(len(included)):
        for j in range(i + 1, len(included)):
            p = cosine(vectors[i], vectors[j])
            c = jaccard(access[i], access[j])
            score = 0.7 * p + 0.3 * c
            if score > 0 and score >= threshold:
                shared = sorted(access[i] & access[j])
                a, b = included[i], included[j]
                result.append({
                    "agent_a": {"agent_id": a["agent_id"], "name": a["name"], "status": a["status"]},
                    "agent_b": {"agent_id": b["agent_id"], "name": b["name"], "status": b["status"]},
                    "score": round(score, 4),
                    "purpose_similarity": round(p, 4),
                    "access_jaccard": round(c, 4),
                    "shared_connectors": [s.split(":", 1)[1] for s in shared if s.startswith("connectors:")],
                    "shared_accounts": [s.split(":", 1)[1] for s in shared if s.startswith("accounts:")],
                })
    result.sort(key=lambda r: (-r["score"], r["agent_a"]["agent_id"], r["agent_b"]["agent_id"]))
    return result


DATA_WEIGHTS = {
    "public": 0,
    "personal": 10,
    "family": 10,
    "business_confidential": 15,
    "financial": 15,
    "health": 15,
    "credentials_access": 20,
}
MAX_DATA_SCORE = 30
SEND_WEIGHT = 15
SPEND_WEIGHT = 25
CONNECTOR_WEIGHT = 3
MAX_CONNECTOR_SCORE = 30


def blast(agent: dict[str, Any]) -> dict[str, Any]:
    data_raw = {d: DATA_WEIGHTS[d] for d in agent["data_classes"]}
    connectors = {c.strip().casefold() for c in agent["connectors"]}
    breakdown = {
        "data": min(MAX_DATA_SCORE, sum(data_raw.values())),
        "can_send_external": SEND_WEIGHT if agent["can_send_external"] else 0,
        "can_spend": SPEND_WEIGHT if agent["can_spend"] else 0,
        "connectors": min(MAX_CONNECTOR_SCORE, CONNECTOR_WEIGHT * len(connectors)),
    }
    score = sum(breakdown.values())
    level = "high" if score >= 60 else "medium" if score >= 30 else "low"
    return {
        "agent_id": agent["agent_id"],
        "name": agent["name"],
        "status": agent["status"],
        "score": score,
        "level": level,
        "breakdown": breakdown,
        "data_class_weights": data_raw,
    }


def blast_weights() -> dict[str, Any]:
    return {
        "data_classes": dict(DATA_WEIGHTS),
        "data_max": MAX_DATA_SCORE,
        "can_send_external": SEND_WEIGHT,
        "can_spend": SPEND_WEIGHT,
        "per_connector": CONNECTOR_WEIGHT,
        "connectors_max": MAX_CONNECTOR_SCORE,
        "maximum_score": 100,
        "levels": {"low": "0-29", "medium": "30-59", "high": "60-100"},
    }
