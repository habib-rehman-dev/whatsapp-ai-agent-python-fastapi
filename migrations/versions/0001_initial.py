"""Create the messages, appointments and inbound events tables."""

from alembic import op
import sqlalchemy as sa


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wa_id", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
    )
    op.create_index("ix_messages_wa_id_id", "messages", ["wa_id", "id"])
    op.create_table(
        "appointments",
        sa.Column("booking_id", sa.String(), primary_key=True),
        sa.Column("wa_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("time", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
    )
    op.create_index(
        "uq_appointments_active_slot",
        "appointments",
        ["date", "time"],
        unique=True,
        sqlite_where=sa.text("status = 'booked'"),
    )
    op.create_table(
        "inbound_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("wa_message_id", sa.String(), nullable=False, unique=True),
        sa.Column("wa_id", sa.String(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("action_reply", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_inbound_events_wa_id_id", "inbound_events", ["wa_id", "id"])


def downgrade() -> None:
    op.drop_table("inbound_events")
    op.drop_table("appointments")
    op.drop_table("messages")
