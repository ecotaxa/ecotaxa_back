"""drop_job_step

Revision ID: 5da4fcb70f3b
Revises: 6a457fe960c1
Create Date: 2026-12-09 17:46:36.340472

"""

# revision identifiers, used by Alembic.
revision = "5da4fcb70f3b"
down_revision = "6a457fe960c1"

import sqlalchemy as sa
from alembic import op


def upgrade():
    op.drop_column("job", "step")


def downgrade():
    op.add_column("job", sa.Column("step", sa.INTEGER(), nullable=True))
