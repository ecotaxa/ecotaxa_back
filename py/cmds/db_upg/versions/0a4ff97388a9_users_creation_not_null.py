"""users_creation_not_null

Revision ID: 0a4ff97388a9
Revises: 324867bfe911
Create Date: 2026-12-02 09:21:13.624645

"""

# revision identifiers, used by Alembic.
revision = "0a4ff97388a9"
down_revision = "324867bfe911"

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


def upgrade():
    op.execute(
        "UPDATE users SET usercreationreason = '' WHERE usercreationreason IS NULL"
    )
    op.execute(
        "UPDATE users SET usercreationdate = '2017-01-01 00:00:00' WHERE usercreationdate IS NULL"
    )
    op.alter_column(
        "users",
        "usercreationreason",
        existing_type=sa.String(length=1000),
        nullable=False,
        server_default="",
    )
    op.alter_column(
        "users",
        "usercreationdate",
        existing_type=postgresql.TIMESTAMP(),
        nullable=False,
        server_default=sa.text("now()"),
    )


def downgrade():
    op.alter_column(
        "users",
        "usercreationdate",
        existing_type=postgresql.TIMESTAMP(),
        nullable=True,
        server_default=None,
    )
    op.alter_column(
        "users",
        "usercreationreason",
        existing_type=sa.String(length=1000),
        nullable=True,
        server_default=None,
    )
