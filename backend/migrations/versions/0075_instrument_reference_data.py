"""Saved T-Invest instrument reference facts and provider events."""

import sqlalchemy as sa
from alembic import op

revision = "0075_instrument_reference_data"
down_revision = "0074_deposit_return_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "instrument_reference_data",
        sa.Column(
            "instrument_id",
            sa.Integer(),
            sa.ForeignKey("instruments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_uid", sa.String(128), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="unavailable"),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("source_as_of", sa.String(64)),
        sa.Column("data_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("previous_data_json", sa.Text()),
        sa.Column("groups_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("field_freshness_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("coverage_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("reason_codes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("last_changed_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "instrument_reference_events",
        sa.Column(
            "instrument_id",
            sa.Integer(),
            sa.ForeignKey("instruments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("provider", sa.String(32), primary_key=True),
        sa.Column("event_kind", sa.String(8), primary_key=True),
        sa.Column("event_key", sa.String(160), primary_key=True),
        sa.Column("data_json", sa.Text(), nullable=False),
        sa.Column("field_freshness_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("previous_data_json", sa.Text()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_kind IN ('CPN', 'CALL', 'MTY', 'CONV')",
            name="ck_instrument_reference_events_kind",
        ),
    )
    op.create_index(
        "ix_instrument_reference_events_confirmed",
        "instrument_reference_events",
        ["instrument_id", "last_confirmed_at"],
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM instrument_reference_data LIMIT 1")).first():
        raise RuntimeError("Saved instrument reference data requires forward recovery")
    if op.get_bind().execute(sa.text("SELECT 1 FROM instrument_reference_events LIMIT 1")).first():
        raise RuntimeError("Saved instrument reference events require forward recovery")
    op.drop_index(
        "ix_instrument_reference_events_confirmed", table_name="instrument_reference_events"
    )
    op.drop_table("instrument_reference_events")
    op.drop_table("instrument_reference_data")
