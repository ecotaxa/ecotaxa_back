"""clean_collection_titles

Revision ID: 6931948c8071
Revises: 4294333140d4
Create Date: 2026-12-02 11:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "6931948c8071"
down_revision = "4294333140d4"

from alembic import op

# Plain SQL, mirrored in QA/py/pg_files/upgrade_prod.sql
# Same cleanup as projects (4294333140d4). Collection titles are unique: a row whose
# cleaned title is already used by another collection is left untouched.
UPGRADE_SQL = """
UPDATE collection c
SET title = btrim(replace(c.title, chr(9), ' '), ' ')
WHERE (position(chr(9) IN c.title) > 0
       OR c.title LIKE ' %'
       OR c.title LIKE '% ')
  AND NOT EXISTS (SELECT 1
                  FROM collection o
                  WHERE o.id <> c.id
                    AND o.title = btrim(replace(c.title, chr(9), ' '), ' '))
"""


def upgrade():
    op.execute(UPGRADE_SQL)


def downgrade():
    pass
