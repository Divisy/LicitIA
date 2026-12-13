"""Favorite tenders API."""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.schemas.favorites import (
    FavoriteListResponse,
    FavoriteMergeRequest,
    FavoriteTenderRef,
    FavoriteTenderRefResponse,
)
from app.services.favorite_store import (
    add_favorite,
    list_favorites,
    merge_favorites,
    remove_favorite,
)
from app.services.rup_import import normalize_owner_email
from app.services.tender_lifecycle import filter_active_dashboard_tenders
from app.models.tender import Tender

router = APIRouter()


def _require_email(owner_email: Optional[str]) -> str:
    email = normalize_owner_email(owner_email)
    if not email:
        raise HTTPException(status_code=400, detail="owner_email is required")
    return email


@router.get("/favorites", response_model=FavoriteListResponse)
def get_favorites(
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    email = _require_email(owner_email)
    rows = list_favorites(db, owner_email=email)
    return FavoriteListResponse(
        items=[FavoriteTenderRefResponse.model_validate(row) for row in rows]
    )


@router.post("/favorites/merge", response_model=FavoriteListResponse)
def merge_local_favorites(
    payload: FavoriteMergeRequest,
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    email = _require_email(owner_email)
    items = [item.model_dump() for item in payload.items]
    rows = merge_favorites(db, owner_email=email, items=items)
    return FavoriteListResponse(
        items=[FavoriteTenderRefResponse.model_validate(row) for row in rows]
    )


@router.post("/favorites", response_model=FavoriteTenderRefResponse)
def create_favorite(
    payload: FavoriteTenderRef,
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    email = _require_email(owner_email)
    tender = filter_active_dashboard_tenders(
        db.query(Tender).filter(Tender.id == payload.tender_id)
    ).first()
    if tender is None:
        raise HTTPException(status_code=404, detail="Tender not found")
    row = add_favorite(
        db,
        owner_email=email,
        tender_id=payload.tender_id,
        external_id=payload.external_id or tender.external_id,
        reference=payload.reference or tender.reference,
    )
    return FavoriteTenderRefResponse.model_validate(row)


@router.delete("/favorites/{tender_id}")
def delete_favorite(
    tender_id: UUID,
    owner_email: Optional[str] = Query(None, description="Registered user email"),
    db: Session = Depends(get_db),
):
    email = _require_email(owner_email)
    removed = remove_favorite(db, owner_email=email, tender_id=tender_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Favorite not found")
    return {"tender_id": str(tender_id), "removed": True}