"""Rank candidates using a local Ollama model over HTTP."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.I)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _coerce_ranking_list(parsed: Any) -> list[Any]:
    """Ollama ``format: json`` often returns an object; normalize to a list of row dicts."""
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, str):
        try:
            inner = json.loads(parsed.strip())
        except json.JSONDecodeError:
            return []
        return _coerce_ranking_list(inner)
    if isinstance(parsed, dict):
        for key in (
            "rankings",
            "results",
            "candidates",
            "ranked",
            "items",
            "matches",
            "data",
            "top",
            "response",
        ):
            v = parsed.get(key)
            if isinstance(v, list):
                return v
        if any(k in parsed for k in ("profile_url", "name", "score")):
            return [parsed]
        for v in parsed.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


def _parse_ranking_json_payload(raw: str) -> list[Any]:
    """Parse model JSON; tolerate prose, fences, object-wrapped arrays."""
    raw = _strip_code_fence(raw)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\[[\s\S]*\]", raw)
        if not m:
            raise
        parsed = json.loads(m.group(0))
    rows = _coerce_ranking_list(parsed)
    if not rows:
        raise ValueError(
            "Ollama JSON must be an array of rank objects, or an object whose value is that array "
            f"(got {type(parsed).__name__}). Snippet: {raw[:240]!r}"
        )
    return rows


def _opaque_hex_suffix(url: str) -> str | None:
    """Hex id from our synthetic URL (``urn:li:scrape:srp:…`` or legacy ``…_srp_obscured_…``)."""
    u = (url or "").strip()
    if not u:
        return None
    low = u.lower()
    if low.startswith("urn:li:scrape:srp:"):
        h = u.split("urn:li:scrape:srp:", 1)[-1].split("/")[0].strip().lower()
        return h or None
    if "_srp_obscured_" in low:
        h = low.split("_srp_obscured_", 1)[1].split("/")[0].split("?")[0].strip()
        return h or None
    return None


def _remap_ranked_profile_urls(ranked: list[dict[str, Any]], candidates: list[dict]) -> list[dict[str, Any]]:
    """
    Replace model-supplied ``profile_url`` with the exact value from ``candidates`` so DB score
    updates match and we never return hallucinated or legacy fake ``/in/`` URLs.
    """
    exact = {(c.get("profile_url") or "").strip() for c in candidates if c.get("profile_url")}
    by_hex: dict[str, str] = {}
    for c in candidates:
        u = (c.get("profile_url") or "").strip()
        if not u:
            continue
        hx = _opaque_hex_suffix(u)
        if hx:
            by_hex[hx] = u
    by_name: dict[str, list[str]] = {}
    for c in candidates:
        u = (c.get("profile_url") or "").strip()
        n = (c.get("name") or "").strip().lower()
        if u and n:
            by_name.setdefault(n, []).append(u)

    def resolve_url(model_url: str, model_name: str) -> str | None:
        mu = model_url.strip()
        if mu in exact:
            return mu
        mh = _opaque_hex_suffix(mu)
        if mh:
            if mh in by_hex:
                return by_hex[mh]
            for ch, cu in by_hex.items():
                if len(mh) >= 8 and len(mh) <= len(ch) and ch.startswith(mh):
                    return cu
        nm = (model_name or "").strip().lower()
        urls = by_name.get(nm) or []
        if len(urls) == 1:
            return urls[0]
        return None

    out: list[dict[str, Any]] = []
    for r in ranked:
        nm = (r.get("name") or "").strip()
        if not nm:
            continue
        u = (r.get("profile_url") or "").strip()
        canon = resolve_url(u, nm)
        if canon:
            out.append({**r, "profile_url": canon})
        else:
            logger.warning("Ranked row dropped: no candidate match for name=%r profile_url=%r", nm, u[:160])
    return out


def _build_messages(company: str, role: str, candidates: list[dict]) -> list[dict[str, str]]:
    cand_lines = []
    for c in candidates:
        cand_lines.append(
            json.dumps(
                {
                    "name": c.get("name"),
                    "headline": c.get("headline"),
                    "profile_url": c.get("profile_url"),
                    "connection_degree": c.get("connection_degree"),
                    "features": c.get("features"),
                },
                ensure_ascii=False,
            )
        )
    user_payload = "\n".join(cand_lines)
    n = len(candidates)
    cap = min(5, n)
    system = (
        "You are a recruiting assistant. Return ONLY valid JSON: an array of at most "
        f"{cap} objects (include up to {cap} ranked rows; there are {n} candidates). "
        "Each object must have keys: "
        'name (string), score (number 0-10), reason (string), profile_url (string), '
        'outreach (string, a short personalized LinkedIn DM). '
        "Copy profile_url exactly from the candidate line it refers to (same string, including urn:… if shown). "
        "Rank by: likelihood to respond, relevance to the role, preference for early-career, "
        "and de-prioritize clearly senior titles. "
        "Scores must be comparable; the best match can be up to 10."
    )
    user = (
        f"Target company context (hiring or search focus): {company}\n"
        f"Target role: {role}\n\n"
        f"Candidates (JSON lines, one per candidate):\n{user_payload}\n\n"
        "Respond with JSON array only, no prose."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def rank_top_candidates(company: str, role: str, candidates: list[dict]) -> list[dict[str, Any]]:
    """
    Call Ollama /api/chat with JSON format and parse ranked top entries.
    """
    if not candidates:
        return []

    settings = get_settings()
    url = f"{settings.ollama_base_url.rstrip('/')}/api/chat"
    body = {
        "model": settings.ollama_model,
        "messages": _build_messages(company, role, candidates),
        "stream": False,
        "format": "json",
    }

    with httpx.Client(timeout=120.0) as client:
        resp = client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()

    content = (data.get("message") or {}).get("content") or ""
    if not content.strip():
        raise ValueError("Empty response from Ollama")

    raw = _strip_code_fence(content)
    parsed_list = _parse_ranking_json_payload(raw)

    cleaned: list[dict[str, Any]] = []
    for item in parsed_list[:5]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        reason = str(item.get("reason", "")).strip()
        profile_url = str(item.get("profile_url", "")).strip()
        outreach = str(item.get("outreach", "")).strip()
        try:
            score = float(item.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0
        if name:
            cleaned.append(
                {
                    "name": name,
                    "score": round(score, 2),
                    "reason": reason,
                    "profile_url": profile_url,
                    "outreach": outreach,
                }
            )

    cleaned = _remap_ranked_profile_urls(cleaned, candidates)

    if not cleaned:
        logger.warning("Ollama returned no usable ranked rows; raw=%s", raw[:500])
    return cleaned
