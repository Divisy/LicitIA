"""Persist favorite tenders per owner email."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

_SCHEMA_READY = False


def _borrow_session(db: Optional[Session]) -> tuple[Session, bool]:
    if db is not None:
        return db, False
    from app.core.db import SessionLocal

    return SessionLocal(), True


def ensure_favorite_store(db: Optional[Session] = None) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    session, owned = _borrow_session(db)
    try:
        session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS tender_favorites (
                    owner_email VARCHAR(255) NOT NULL,
                    tender_id UUID NOT NULL,
                    external_id VARCHAR(100) NOT NULL,
                    reference VARCHAR(255),
                    marked_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (owner_email, tender_id)
                )
                """
            )
        )
        session.execute(
            text(
                """
                CREATE INDEX IF NOT EXISTS ix_tender_favorites_owner_email
                ON tender_favorites (owner_email)
                """
            )
        )
        session.commit()
        _SCHEMA_READY = True
    finally:
        if owned:
            session.close()


def list_favorites(db: Session, *, owner_email: str) -> list[dict]:
    ensure_favorite_store(db)
    email = (owner_email or "").strip().lower()
    if not email:
        return []
    rows = db.execute(
        text(
            """
            SELECT tender_id, external_id, reference, marked_at
            FROM tender_favorites
            WHERE owner_email = :email
            ORDER BY marked_at DESC
            """
        ),
        {"email": email},
    ).fetchall()
    return [
        {
            "tender_id": str(row[0]),
            "external_id": str(row[1]),
            "reference": row[2],
            "marked_at": row[3].isoformat() if row[3] else datetime.utcnow().isoformat(),
        }
        for row in rows
    ]


def add_favorite(
    db: Session,
    *,
    owner_email: str,
    tender_id: UUID | str,
    external_id: str,
    reference: Optional[str] = None,
) -> dict:
    ensure_favorite_store(db)
    email = (owner_email or "").strip().lower()
    now = datetime.utcnow()
    db.execute(
        text(
            """
            INSERT INTO tender_favorites (
                owner_email, tender_id, external_id, reference, marked_at
            ) VALUES (
                :email, :tender_id, :external_id, :reference, :marked_at
            )
            ON CONFLICT (owner_email, tender_id)
            DO UPDATE SET
                external_id = EXCLUDED.external_id,
                reference = EXCLUDED.reference
            """
        ),
        {
            "email": email,
            "tender_id": str(tender_id),
            "external_id": external_id,
            "reference": reference,
            "marked_at": now,
        },
    )
    db.commit()
    return {
        "tender_id": str(tender_id),
        "external_id": external_id,
        "reference": reference,
        "marked_at": now.isoformat(),
    }


def remove_favorite(db: Session, *, owner_email: str, tender_id: UUID | str) -> bool:
    ensure_favorite_store(db)
    email = (owner_email or "").strip().lower()
    result = db.execute(
        text(
            """
            DELETE FROM tender_favorites
            WHERE owner_email = :email AND tender_id = :tender_id
            """
        ),
        {"email": email, "tender_id": str(tender_id)},
    )
    db.commit()
    return bool(result.rowcount)


def merge_favorites(
    db: Session,
    *,
    owner_email: str,
    items: Iterable[dict],
) -> list[dict]:
    """Import local favorites without removing server rows."""
    ensure_favorite_store(db)
    email = (owner_email or "").strip().lower()
    for item in items:
        tender_id = item.get("tender_id")
        external_id = item.get("external_id") or ""
        if not tender_id or not external_id:
            continue
        marked_at = item.get("marked_at")
        if marked_at:
            try:
                marked = datetime.fromisoformat(str(marked_at).replace("Z", "+00:00"))
                if marked.tzinfo:
                    marked = marked.replace(tzinfo=None)
            except ValueError:
                marked = datetime.utcnow()
        else:
            marked = datetime.utcnow()
        db.execute(
            text(
                """
                INSERT INTO tender_favorites (
                    owner_email, tender_id, external_id, reference, marked_at
                ) VALUES (
                    :email, :tender_id, :external_id, :reference, :marked_at
                )
                ON CONFLICT (owner_email, tender_id) DO NOTHING
                """
            ),
            {
                "email": email,
                "tender_id": str(tender_id),
                "external_id": str(external_id),
                "reference": item.get("reference"),
                "marked_at": marked,
            },
        )
    db.commit()
    return list_favorites(db, owner_email=email)