"""Persist favorite tenders per owner email.

Revision ID: y5z6a7b8c9d0
Revises: x4y5z6a7b8c9
Create Date: 2026-12-13 18:30:00.000000
"""
from typing import Sequence, Union

from alembic import op


revision: str = "y5z6a7b8c9d0"
down_revision: Union[str, None] = "x4y5z6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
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
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_tender_favorites_owner_email
        ON tender_favorites (owner_email)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tender_favorites")