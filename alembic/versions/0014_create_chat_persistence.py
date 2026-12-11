"""Create chat schema, chat.conversation, and chat.message tables.

Revision ID: 0014_create_chat_persistence
Revises: 0013_publish_job_target_version
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_create_chat_persistence"
down_revision = "0013_publish_job_target_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS chat;")

    op.create_table(
        "conversation",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=True),
        sa.Column("guest_id", sa.String(length=128), nullable=True),
        sa.Column(
            "title",
            sa.String(length=255),
            nullable=False,
            server_default="Cuộc trò chuyện mới",
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "(user_id IS NOT NULL AND guest_id IS NULL) OR (user_id IS NULL AND guest_id IS NOT NULL)",
            name="ck_chat_conv_single_owner",
        ),
        schema="chat",
    )

    op.execute(
        "CREATE INDEX ix_chat_conv_tenant_user_updated "
        "ON chat.conversation (tenant_id, user_id, updated_at DESC) "
        "WHERE user_id IS NOT NULL;"
    )
    op.execute(
        "CREATE INDEX ix_chat_conv_tenant_guest_updated "
        "ON chat.conversation (tenant_id, guest_id, updated_at DESC) "
        "WHERE guest_id IS NOT NULL;"
    )
    op.execute(
        "CREATE INDEX ix_chat_conv_expires_at "
        "ON chat.conversation (expires_at) "
        "WHERE expires_at IS NOT NULL;"
    )

    op.create_table(
        "message",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat.conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("ui_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="COMPLETED",
        ),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("client_message_id", sa.String(length=128), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("role IN ('USER', 'ASSISTANT')", name="ck_chat_msg_role"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_chat_msg_status",
        ),
        sa.UniqueConstraint(
            "conversation_id", "sequence_no", name="uq_chat_msg_conv_seq"
        ),
        schema="chat",
    )

    op.execute(
        "CREATE UNIQUE INDEX uq_chat_msg_conv_client_id "
        "ON chat.message (conversation_id, role, client_message_id) "
        "WHERE client_message_id IS NOT NULL;"
    )
    op.execute(
        "CREATE INDEX ix_chat_msg_conv_seq "
        "ON chat.message (conversation_id, sequence_no ASC);"
    )


def downgrade() -> None:
    op.drop_table("message", schema="chat")
    op.drop_table("conversation", schema="chat")
