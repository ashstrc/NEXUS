"""Establish the M0 schema revision.

Alembic creates its version table. Domain tables will have independent revisions.
"""

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
