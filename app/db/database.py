"""Database engine, session, and candidate persistence."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.models import Base, Candidate

_engine = None
_SessionLocal = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        settings = get_settings()
        url_obj = make_url(settings.database_url)
        kwargs: dict = {"pool_pre_ping": True}
        if url_obj.drivername == "sqlite":
            if url_obj.database:
                db_path = Path(url_obj.database)
                if not db_path.is_absolute():
                    db_path = Path.cwd() / db_path
                db_path.parent.mkdir(parents=True, exist_ok=True)
            kwargs["connect_args"] = {"check_same_thread": False}
        _engine = create_engine(settings.database_url, **kwargs)
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    return _engine


def get_session() -> Session:
    get_engine()
    return _SessionLocal()


def create_tables() -> None:
    Base.metadata.create_all(bind=get_engine())


def insert_candidates(session: Session, rows: Iterable[dict]) -> list[int]:
    """Insert candidates; skips duplicates on profile_url (updates existing row features)."""
    ids: list[int] = []
    for row in rows:
        url = row["profile_url"]
        existing = session.scalar(select(Candidate).where(Candidate.profile_url == url))
        if existing:
            existing.name = row["name"]
            existing.headline = row.get("headline", "")
            existing.connection_degree = row.get("connection_degree", "")
            existing.features = row.get("features", "")
            existing.score = row.get("score")
            ids.append(existing.id)
        else:
            c = Candidate(
                name=row["name"],
                headline=row.get("headline", ""),
                profile_url=url,
                connection_degree=row.get("connection_degree", ""),
                features=row.get("features", ""),
                score=row.get("score"),
            )
            session.add(c)
            session.flush()
            ids.append(c.id)
    session.commit()
    return ids


def fetch_candidates(session: Session, ids: Sequence[int]) -> list[Candidate]:
    if not ids:
        return []
    stmt = select(Candidate).where(Candidate.id.in_(list(ids))).order_by(Candidate.id.asc())
    return list(session.scalars(stmt).all())


def update_candidate_scores(session: Session, updates: Iterable[tuple[str, float]]) -> None:
    """Update score by profile_url."""
    for profile_url, score in updates:
        c = session.scalar(select(Candidate).where(Candidate.profile_url == profile_url))
        if c is not None:
            c.score = float(score)
    session.commit()
