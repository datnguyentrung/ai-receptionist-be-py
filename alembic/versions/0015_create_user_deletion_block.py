"""Create chat.user_deletion_block table for Apple 5.1.1(v) account deletion blocking.

Revision ID: 0015_create_user_deletion_block
Revises: 0014_create_chat_persistence
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_create_user_deletion_block"
down_revision = "0014_create_chat_persistence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS chat;")

    op.create_table(
        "user_deletion_block",
        sa.Column("user_id", sa.String(length=128), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column(
            "blocked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema="chat",
    )

    op.execute(
        "CREATE INDEX ix_user_deletion_block_request_id "
        "ON chat.user_deletion_block (request_id);"
    )


def downgrade() -> None:
    op.drop_table("user_deletion_block", schema="chat")
