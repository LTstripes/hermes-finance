"""Remember owner-retained investment PDF basenames for the month file list."""

import sqlalchemy as sa
from alembic import op

revision = "0078_investment_proof_display_names"
down_revision = "0077_broker_source_display_names"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("source_return_proofs", sa.Column("display_filename", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("source_return_proofs", "display_filename")
