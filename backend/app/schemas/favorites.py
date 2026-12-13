"""Favorite tender schemas."""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field
from uuid import UUID


class FavoriteTenderRef(BaseModel):
    tender_id: UUID
    external_id: str
    reference: Optional[str] = None
    marked_at: Optional[datetime] = None


class FavoriteTenderRefResponse(BaseModel):
    tender_id: str
    external_id: str
    reference: Optional[str] = None
    marked_at: str


class FavoriteListResponse(BaseModel):
    items: List[FavoriteTenderRefResponse] = Field(default_factory=list)


class FavoriteMergeRequest(BaseModel):
    items: List[FavoriteTenderRef] = Field(default_factory=list)