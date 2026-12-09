"""clean_project_titles

Revision ID: 4294333140d4
Revises: 0a4ff97388a9
Create Date: 2026-12-02 10:02:37.844709

"""

# revision identifiers, used by Alembic.
revision = "4294333140d4"
down_revision = "0a4ff97388a9"

from alembic import op

# Plain SQL, mirrored in QA/py/pg_files/upgrade_prod.sql
UPGRADE_SQL = """
UPDATE projects
SET title = btrim(replace(title, chr(9), ' '), ' ')
WHERE position(chr(9) IN title) > 0
   OR title LIKE ' %'
   OR title LIKE '% '
"""


def upgrade():
    op.execute(UPGRADE_SQL)


def downgrade():
    pass
