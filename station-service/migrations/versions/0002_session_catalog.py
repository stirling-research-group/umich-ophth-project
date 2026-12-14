"""Add the session catalog that records ownership and status for each recorded session.

Rows are filled in by the station service: at recording start, stop and analysis updates,
and by a startup reconciliation that backfills existing session directories. Legacy
directories without a verified owner get owner_user_id NULL (administrators only).
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_session_catalog"
down_revision = "0001_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "station_sessions",
        sa.Column("id", sa.String(255), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("session_label", sa.String(500), nullable=True),
        sa.Column("station_id", sa.String(255), nullable=True),
        sa.Column("recording_status", sa.String(32), nullable=False),
        sa.Column("analysis_status", sa.String(16), nullable=False),
        sa.Column("side_available", sa.Boolean(), nullable=False),
        sa.Column("rear_available", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "recording_status IN ('recording', 'completed', 'completed_with_errors', 'interrupted', 'unknown')",
            name="ck_station_sessions_recording_status",
        ),
        sa.CheckConstraint(
            "analysis_status IN ('pending', 'processing', 'complete', 'failed', 'unknown')",
            name="ck_station_sessions_analysis_status",
        ),
    )
    op.create_index("ix_station_sessions_owner_user_id", "station_sessions", ["owner_user_id"])
    op.create_index("ix_station_sessions_started_at", "station_sessions", ["started_at"])


def downgrade() -> None:
    op.drop_table("station_sessions")
