"""SQLAlchemy ORM models."""

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Candidate(Base):
    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    headline: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    # 768 keeps a utf8mb4 UNIQUE index under InnoDB’s 3072-byte key limit (2048 would fail on MySQL).
    profile_url: Mapped[str] = mapped_column(String(768), nullable=False, unique=True)
    connection_degree: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    features: Mapped[str] = mapped_column(Text, nullable=False, default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
