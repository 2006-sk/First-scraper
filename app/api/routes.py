"""HTTP routes for candidate search and ranking."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from selenium.common.exceptions import TimeoutException, WebDriverException
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.db.database import (
    fetch_candidates,
    get_session,
    insert_candidates,
    update_candidate_scores,
)
from app.ranking.ollama_ranker import rank_top_candidates
from app.scraper.linkedin_scraper import dump_people_search_raw_html, scrape_people_search

logger = logging.getLogger(__name__)

router = APIRouter(tags=["search"])


class SearchRequest(BaseModel):
    company: str = Field(..., min_length=1, max_length=256, examples=["Google"])
    role: str = Field(..., min_length=1, max_length=256, examples=["Software Engineer Intern"])
    geo_urns: list[str] | None = Field(
        default=None,
        description="LinkedIn geography facet IDs for the people search URL (geoUrn). "
        "Example: ['103644278'] filters to United States. Omit to use LINKEDIN_GEO_URNS from .env; "
        "send [] to disable location filtering for this request.",
    )


class RankedCandidate(BaseModel):
    name: str
    score: float
    reason: str
    profile_url: str
    outreach: str = ""


def build_feature_string(company: str, role: str, candidate: dict) -> str:
    """
    Compact feature line for the ranker, e.g.
    "Google Software Engineer Intern, 2nd connection, recent grad, backend".
    """
    role_short = role.strip()
    conn = candidate.get("connection_degree") or "connection unknown"
    headline = (candidate.get("headline") or "").strip()
    parts: list[str] = [f"{company} {role_short}", conn]
    if headline:
        parts.append(headline)

    hl = headline.lower()
    tags: list[str] = []
    if any(k in hl for k in ("intern", "internship", "co-op", "coop", "student")):
        tags.append("internship signal")
    if any(k in hl for k in ("new grad", "graduate", "recent grad", "entry level", "junior")):
        tags.append("recent grad")
    if any(k in hl for k in ("backend", "server-side", "api", "distributed systems")):
        tags.append("backend")
    if any(k in hl for k in ("frontend", "react", "vue", "angular", "ui ", "ux")):
        tags.append("frontend")
    if any(
        k in hl
        for k in (
            "senior",
            " sr ",
            "sr.",
            "staff",
            "principal",
            "director",
            "vice president",
            " vp",
            "head of",
        )
    ):
        tags.append("possible senior role")

    parts.extend(tags)
    return ", ".join(parts)


def _dedupe_by_profile_url(rows: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for r in rows:
        url = r.get("profile_url") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(r)
    return out


@router.post("/search/raw")
def search_raw_dump_only(payload: SearchRequest) -> dict[str, Any]:
    """
    Manual login → open people search → save full ``page_source`` + small JSON metadata.
    Does **not** parse profiles, write the DB, or call Ollama. Use the saved HTML to fix selectors.
    """
    try:
        return dump_people_search_raw_html(payload.company, payload.role, geo_urns=payload.geo_urns)
    except WebDriverException as e:
        logger.exception("WebDriver error during raw capture")
        raise HTTPException(status_code=502, detail=f"Browser automation failed: {e!s}") from e


@router.post("/search", response_model=list[RankedCandidate])
def search_candidates(payload: SearchRequest) -> list[RankedCandidate]:
    """
    Scrape a small LinkedIn people search, persist rows, rank with Ollama, return top 5.
    """
    session = get_session()
    try:
        try:
            scraped = scrape_people_search(payload.company, payload.role, geo_urns=payload.geo_urns)
        except TimeoutException as e:
            logger.exception("LinkedIn results wait timed out")
            raise HTTPException(
                status_code=504,
                detail="LinkedIn search results did not load in time. Try again after login.",
            ) from e
        except WebDriverException as e:
            logger.exception("WebDriver error during scrape")
            msg = str(e)
            detail = f"Browser automation failed: {msg}"
            if "remote automation" in msg.lower():
                detail += (
                    " Safari requires BOTH: (1) Safari → Settings → Developer → turn ON “Allow remote automation”, "
                    "and (2) once in Terminal: sudo safaridriver --enable. "
                    "Quit Safari (⌘Q) after changing the checkbox. "
                    "Easiest fix: set SELENIUM_BROWSER=chrome in .env and use Google Chrome."
                )
            raise HTTPException(status_code=502, detail=detail) from e

        scraped = _dedupe_by_profile_url(scraped)
        if not scraped:
            raise HTTPException(
                status_code=422,
                detail="No profiles parsed from the results page. Selectors may need an update, "
                "or the page did not render any cards.",
            )

        rows: list[dict[str, Any]] = []
        for c in scraped:
            feats = build_feature_string(payload.company, payload.role, c)
            rows.append(
                {
                    "name": c["name"],
                    "headline": c.get("headline", ""),
                    "profile_url": c["profile_url"],
                    "connection_degree": c.get("connection_degree", ""),
                    "features": feats,
                    "score": None,
                }
            )

        try:
            ids = insert_candidates(session, rows)
            db_rows = fetch_candidates(session, ids)
            for_llm = [
                {
                    "name": r.name,
                    "headline": r.headline,
                    "profile_url": r.profile_url,
                    "connection_degree": r.connection_degree,
                    "features": r.features,
                }
                for r in db_rows
            ]
        except SQLAlchemyError as e:
            logger.exception("Database error")
            raise HTTPException(
                status_code=503,
                detail=f"Database unavailable or misconfigured: {e!s}",
            ) from e

        try:
            ranked = rank_top_candidates(payload.company, payload.role, for_llm)
        except httpx.HTTPError as e:
            logger.exception("Ollama HTTP error")
            raise HTTPException(
                status_code=503,
                detail=f"Ollama request failed. Is it running at {get_settings().ollama_base_url}? {e!s}",
            ) from e
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            logger.exception("Failed to parse Ollama response")
            raise HTTPException(status_code=502, detail=f"Invalid ranking response: {e!s}") from e

        if ranked:
            try:
                update_candidate_scores(session, [(r["profile_url"], r["score"]) for r in ranked])
            except SQLAlchemyError as e:
                logger.warning("Could not persist scores: %s", e)

        return [RankedCandidate(**r) for r in ranked]

    finally:
        session.close()
