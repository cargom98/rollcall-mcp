"""Explained routing: lexical BM25, optional embedding blend, feedback, and health."""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from . import embeddings
from .similarity import STOPWORDS, tokenize

# Calibrated on evals/routing.yaml; see README "Routing scores".
LEXICAL_WEIGHT = 0.20
SEMANTIC_WEIGHT = 0.80
# Semantic similarity = EXAMPLE_SHARE * best example_requests cosine + (1 - EXAMPLE_SHARE) * document cosine.
EXAMPLE_SHARE = 0.5
SEMANTIC_FLOOR = 0.58
SEMANTIC_CEILING = 0.85
STRONG_THRESHOLD = 0.346
WEAK_THRESHOLD = 0.154
LEXICAL_STRONG_THRESHOLD = 0.231
LEXICAL_WEAK_THRESHOLD = 0.092
EXACT_BONUS = 0.30
GENERIC_EXACT_BONUS = 0.05
EXCLUSION_PENALTY = 0.5
FEEDBACK_MINE_BOOST = 0.06
FEEDBACK_PARTIAL_BOOST = 0.02
FEEDBACK_NOT_MINE_PENALTY = 0.12
FEEDBACK_CAP = 0.15
FEEDBACK_SIMILARITY = 0.5
STALE_PENALTY = 0.03
ERROR_PENALTY = 0.03
ERROR_RATIO = 0.5
DEFAULT_STALE_DAYS = 14
HEALTH_DAYS = 7
BM25_K1 = 1.2
BM25_B = 0.75

NO_MATCH_STEP = "No registered bot handles this. Ask Carlos before creating a new bot."

GENERIC_WORDS = set("""
help helps helping assist assists assistance stuff things thing general various tasks task
work works anything everything miscellaneous misc support supports manage manages handle
handles bot agent
""".split())


def stale_days() -> int:
    raw = os.environ.get("ROLLCALL_STALE_DAYS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_STALE_DAYS
    except ValueError:
        return DEFAULT_STALE_DAYS
    return value if 1 <= value <= 3650 else DEFAULT_STALE_DAYS


def _list(agent: dict[str, Any], key: str) -> list[str]:
    value = agent.get(key) or []
    return [str(x) for x in value]


def document(agent: dict[str, Any]) -> str:
    parts = [agent["name"], agent["purpose"], agent["section"]]
    parts += _list(agent, "keywords")
    parts += _list(agent, "example_requests")
    return ". ".join(p for p in parts if p)


def lexical_document_tokens(agent: dict[str, Any]) -> list[str]:
    # Name and keywords are repeated so exact identifiers weigh more than prose.
    tokens = tokenize(agent["name"]) * 3
    for keyword in _list(agent, "keywords"):
        tokens += tokenize(keyword) * 3
    tokens += tokenize(agent["purpose"])
    tokens += tokenize(agent["section"])
    for example in _list(agent, "example_requests"):
        tokens += tokenize(example)
    return tokens


class BM25:
    def __init__(self, docs: list[list[str]]):
        self.docs = docs
        self.n = len(docs)
        self.avgdl = (sum(len(d) for d in docs) / self.n) if self.n else 0.0
        self.df: Counter[str] = Counter()
        for doc in docs:
            self.df.update(set(doc))
        self.tfs = [Counter(d) for d in docs]

    def idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def score(self, index: int, query: list[str]) -> float:
        tf = self.tfs[index]
        dl = len(self.docs[index])
        total = 0.0
        for term in set(query):
            freq = tf.get(term, 0)
            if not freq:
                continue
            denom = freq + BM25_K1 * (1 - BM25_B + BM25_B * dl / (self.avgdl or 1.0))
            total += self.idf(term) * freq * (BM25_K1 + 1) / denom
        return total

    def self_score(self, query: list[str]) -> float:
        """Score of the query against itself, used to normalize to 0..1."""
        total = 0.0
        for term in set(query):
            total += self.idf(term) * (BM25_K1 + 1) / (1 + BM25_K1)
        return total


def _phrase_in(phrase: str, text: str) -> bool:
    phrase_tokens = tokenize(phrase)
    if not phrase_tokens:
        return False
    text_tokens = tokenize(text)
    n = len(phrase_tokens)
    return any(text_tokens[i:i + n] == phrase_tokens for i in range(len(text_tokens) - n + 1))


def distinctive(phrase: str) -> bool:
    """Product, platform, and bot names carry capitals, digits, hyphens, or @. Plain words do not."""
    return bool(re.search(r"[A-Z0-9@\-]", phrase))


def exact_hits(agent: dict[str, Any], request: str) -> list[str]:
    hits = []
    name = agent["name"]
    if _phrase_in(name, request):
        hits.append(name)
    # Names like "GM · LinkedIn" or "mcp-argpin Maintainer": match the distinctive part too.
    for piece in re.split(r"[·|]", name):
        piece = piece.strip()
        if piece and piece != name and len(tokenize(piece)) and _phrase_in(piece, request):
            if piece not in hits and piece.casefold() not in {"gm", "maintainer"}:
                hits.append(piece)
    for keyword in _list(agent, "keywords"):
        if _phrase_in(keyword, request) and keyword not in hits:
            hits.append(keyword)
    return hits


def exclusion_hits(agent: dict[str, Any], request: str) -> list[str]:
    hits = []
    request_tokens = set(tokenize(request))
    for phrase in _list(agent, "does_not_handle"):
        tokens = set(tokenize(phrase))
        if not tokens:
            continue
        if _phrase_in(phrase, request) or tokens <= request_tokens:
            hits.append(phrase)
    return hits


def quality_hints(agent: dict[str, Any]) -> list[str]:
    hints = []
    words = tokenize(agent.get("purpose", ""))
    meaningful = [w for w in words if w not in GENERIC_WORDS]
    if len(meaningful) < 8:
        hints.append(
            f"Purpose has {len(meaningful)} meaningful words; aim for at least 8 that name the job, "
            "the systems involved, and the outcome."
        )
    if words and len(meaningful) <= max(1, len(words) // 3):
        hints.append("Purpose is too generic (for example 'helps with stuff'); say what this bot actually does.")
    if not _list(agent, "example_requests"):
        hints.append("Add 3 to 5 example_requests: real asks this bot handles, written the way Carlos asks.")
    if not _list(agent, "keywords"):
        hints.append("Add keywords: product, platform, or account names people use when asking for this bot.")
    return hints


def _scale_semantic(value: float) -> float:
    return max(0.0, min(1.0, (value - SEMANTIC_FLOOR) / (SEMANTIC_CEILING - SEMANTIC_FLOOR)))


def _similar_requests(a_tokens: set[str], b_tokens: set[str]) -> float:
    if not a_tokens or not b_tokens:
        return 0.0
    return len(a_tokens & b_tokens) / len(a_tokens | b_tokens)


def _stored_ready(active: list[dict[str, Any]], stored: dict[str, dict[str, Any]] | None) -> bool:
    if not stored:
        return False
    for agent in active:
        item = stored.get(agent["agent_id"])
        if not item or item.get("document") is None:
            return False
        examples = _list(agent, "example_requests")
        if len(item.get("examples") or []) != len(examples):
            return False
    return True


def rank(
    agents: list[dict[str, Any]],
    request: str,
    *,
    store: Any = None,
    feedback: list[dict[str, Any]] | None = None,
    health: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
    mode: str = "auto",
    explain: bool = True,
    stored: dict[str, dict[str, Any]] | None = None,
    fts_hits: set[str] | None = None,
) -> dict[str, Any]:
    """Rank active agents. mode: auto (hybrid if embeddings work), lexical, or hybrid."""
    active = [a for a in agents if a["status"] == "active"]
    query_tokens = tokenize(request)
    use_embeddings = mode != "lexical"
    vectors = None
    past = list(feedback or [])
    past_start = 0
    layout: list[tuple[int, int]] = []
    if use_embeddings and active and _stored_ready(active, stored):
        texts = [request, *[f["request"] for f in past]]
        query_and_feedback = embeddings.embed(texts, store)
        if query_and_feedback is not None:
            vectors = [query_and_feedback[0]]
            for agent in active:
                item = stored[agent["agent_id"]]  # type: ignore[index]
                start = len(vectors)
                vectors.append(item["document"])
                examples = item.get("examples") or []
                vectors.extend(examples)
                layout.append((start, len(examples)))
            past_start = len(vectors)
            vectors.extend(query_and_feedback[1:])
    elif use_embeddings and active:
        texts = [request]
        for agent in active:
            start = len(texts)
            texts.append(document(agent))
            examples = _list(agent, "example_requests")
            texts.extend(examples)
            layout.append((start, len(examples)))
        past_start = len(texts)
        texts.extend(f["request"] for f in past)
        vectors = embeddings.embed(texts, store)
    if vectors is not None or (use_embeddings and not active and embeddings.available()):
        matching = "hybrid"
    else:
        matching = "lexical"

    docs = []
    for agent in active:
        item = (stored or {}).get(agent["agent_id"])
        if item and item.get("tokens") is not None:
            docs.append(list(item["tokens"]))
        else:
            docs.append(lexical_document_tokens(agent))
    bm25 = BM25(docs)
    norm = bm25.self_score(query_tokens) if query_tokens else 0.0
    request_set = set(query_tokens)
    cutoff = (now - timedelta(days=stale_days())) if now else None

    scored = []
    for index, agent in enumerate(active):
        raw = bm25.score(index, query_tokens) if query_tokens else 0.0
        if fts_hits is not None and query_tokens and agent["agent_id"] not in fts_hits:
            raw = 0.0
        lexical = min(1.0, raw / norm) if norm > 0 else 0.0
        doc_tokens = set(docs[index])
        matched = sorted(request_set & doc_tokens)
        semantic = 0.0
        semantic_example = None
        if vectors is not None:
            start, count = layout[index]
            doc_similarity = embeddings.cosine(vectors[0], vectors[start])
            best_example = doc_similarity
            for offset in range(count):
                value = embeddings.cosine(vectors[0], vectors[start + 1 + offset])
                if value > best_example:
                    best_example = value
                    semantic_example = _list(agent, "example_requests")[offset]
            semantic = (
                EXAMPLE_SHARE * best_example + (1 - EXAMPLE_SHARE) * doc_similarity
                if count else doc_similarity
            )
            base = LEXICAL_WEIGHT * lexical + SEMANTIC_WEIGHT * _scale_semantic(semantic)
        else:
            base = lexical
        exact = exact_hits(agent, request)
        if any(distinctive(hit) for hit in exact):
            score = base + EXACT_BONUS
        elif exact:
            score = base + GENERIC_EXACT_BONUS
        else:
            score = base

        notes = []
        feedback_adjust = 0.0
        for position, item in enumerate(past):
            if item["agent_id"] != agent["agent_id"]:
                continue
            sim = _similar_requests(request_set, set(tokenize(item["request"])))
            if vectors is not None:
                past_index = past_start + position
                sim = max(sim, _scale_semantic(embeddings.cosine(vectors[0], vectors[past_index])))
            if sim < FEEDBACK_SIMILARITY:
                continue
            if item["outcome"] == "mine":
                feedback_adjust += FEEDBACK_MINE_BOOST
            elif item["outcome"] == "partial":
                feedback_adjust += FEEDBACK_PARTIAL_BOOST
            else:
                feedback_adjust -= FEEDBACK_NOT_MINE_PENALTY
        feedback_adjust = max(-FEEDBACK_CAP, min(FEEDBACK_CAP, feedback_adjust))
        if feedback_adjust > 0:
            notes.append("past routing feedback confirmed this bot handles similar requests")
        elif feedback_adjust < 0:
            notes.append("past routing feedback said similar requests were not this bot's")
        score += feedback_adjust

        excluded = exclusion_hits(agent, request)
        if excluded:
            score *= EXCLUSION_PENALTY

        warnings = []
        if cutoff is not None and datetime.fromisoformat(agent["last_heartbeat"]) < cutoff:
            warnings.append(f"stale: no heartbeat in {stale_days()} days")
            score -= STALE_PENALTY
        info = (health or {}).get(agent["agent_id"])
        if info and info["total"] >= 2 and info["errors"] / info["total"] > ERROR_RATIO:
            warnings.append(
                f"unhealthy: {info['errors']} of {info['total']} recent connector calls reported errors"
            )
            score -= ERROR_PENALTY
        # Map the raw score, which can reach 1 + EXACT_BONUS, into 0..1 so that
        # feedback, exclusion, and health adjustments stay visible for exact hits.
        score = max(0.0, score) / (1 + EXACT_BONUS)
        scored.append({
            "agent": agent,
            "score": score,
            "lexical": lexical,
            "semantic": semantic,
            "semantic_example": semantic_example,
            "matched": matched,
            "exact": exact,
            "excluded": excluded,
            "notes": notes,
            "warnings": warnings,
            "signal": bool(matched or exact) or (vectors is not None and _scale_semantic(semantic) > 0),
        })

    strong = STRONG_THRESHOLD if matching == "hybrid" else LEXICAL_STRONG_THRESHOLD
    weak = WEAK_THRESHOLD if matching == "hybrid" else LEXICAL_WEAK_THRESHOLD
    candidates = [s for s in scored if s["signal"] and s["score"] >= weak and not (
        s["excluded"] and s["score"] < weak
    )]
    # An excluded bot is dropped unless it still clears the strong threshold.
    candidates = [s for s in candidates if not s["excluded"] or s["score"] >= strong]
    candidates.sort(key=lambda s: (-s["score"], s["agent"]["name"].casefold(), s["agent"]["agent_id"]))
    top = candidates[:3]

    matches = []
    for s in top:
        agent = s["agent"]
        confidence = "strong" if s["score"] >= strong else "weak"
        terms = list(s["matched"])
        seen = {t.casefold() for t in terms}
        for hit in s["exact"]:
            if hit.casefold() not in seen:
                terms.append(hit)
                seen.add(hit.casefold())
        reason = _reason(s, matching, confidence)
        matches.append({
            "agent_id": agent["agent_id"],
            "name": agent["name"],
            "purpose": " ".join(agent["purpose"].split()),
            "score": round(min(1.0, s["score"]), 4),
            "confidence": confidence,
            "matched_terms": terms,
            "reason": reason,
            "next_step": f"Send this request to agent {agent['agent_id']} ({agent['name']}).",
            "warnings": s["warnings"],
        })

    if not matches:
        verdict = "no_match"
        next_step = NO_MATCH_STEP
    elif matches[0]["confidence"] == "strong":
        verdict = "match"
        next_step = matches[0]["next_step"]
    else:
        verdict = "weak_match"
        next_step = (
            "Only a weak match. Confirm with Carlos before sending this request to "
            f"agent {matches[0]['agent_id']} ({matches[0]['name']})."
        )
    result = {
        "verdict": verdict,
        "matching": matching,
        "matches": matches,
        "next_step": next_step,
    }
    if matching == "lexical" and mode != "lexical":
        result["matching_note"] = (
            "Local embeddings are unavailable, so matching used words only (BM25)."
        )
    return result


def _reason(s: dict[str, Any], matching: str, confidence: str) -> str:
    parts = []
    if s["exact"]:
        parts.append("the request names " + ", ".join(f"'{h}'" for h in s["exact"]))
    if s["matched"]:
        parts.append("shared words: " + ", ".join(s["matched"]))
    if matching == "hybrid":
        if s["semantic_example"]:
            parts.append(f"similar in meaning to its example '{s['semantic_example']}'")
        elif _scale_semantic(s["semantic"]) > 0:
            parts.append("similar in meaning to its description")
    parts.extend(s["notes"])
    text = f"{confidence.capitalize()} match"
    if parts:
        text += " because " + "; ".join(parts)
    text += "."
    if s["excluded"]:
        text += " Penalized because the bot says it does not handle " + ", ".join(
            f"'{e}'" for e in s["excluded"]
        ) + "."
    if s["warnings"]:
        text += " Check warnings before routing."
    return text
