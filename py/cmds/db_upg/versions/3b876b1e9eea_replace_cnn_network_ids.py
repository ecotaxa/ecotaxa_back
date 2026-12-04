"""replace_cnn_network_ids

Revision ID: 3b876b1e9eea
Revises: 6931948c8071
Create Date: 2026-12-04 12:25:11.523290

"""

# revision identifiers, used by Alembic.
revision = "3b876b1e9eea"
down_revision = "6931948c8071"

from alembic import op

# Plain SQL, mirrored in QA/py/pg_files/upgrade_prod.sql
DELETE_FEATURES_SQL = """
                      DELETE
                      FROM obj_cnn_features_vector ocv
                          USING projects prj
                              JOIN samples sam ON sam.projid = prj.projid
                              JOIN acquisitions acq ON acq.acq_sample_id = sam.sampleid
                              JOIN obj_head obh ON obh.acquisid = acq.acquisid
                      WHERE prj.cnn_network_id IN (
                                                   'zoocam',
                                                   'uvp5ccelter_group2',
                                                   'uvp5ccelter_group1',
                                                   'flowcam_macro_2024-04_beta',
                                                   'SCN_flowcam_group1'
                          )
                        AND ocv.objcnnid = obh.objid \
                      """

UPDATE_PROJECTS_SQL = """
                      UPDATE projects
                      SET cnn_network_id = CASE cnn_network_id
                                               WHEN 'zoocam' THEN 'io_zoocam_2022-04-06'
                                               WHEN 'uvp5ccelter_group2' THEN 'io_UVP5SD-2024-01'
                                               WHEN 'uvp5ccelter_group1' THEN 'io_UVP5SD-2024-01'
                                               WHEN 'flowcam_macro_2024-04_beta' THEN 'io_flowcam_macro_2024-04'
                                               WHEN 'SCN_flowcam_group1' THEN 'io_flowcam'
                          END
                      WHERE cnn_network_id IN (
                                               'zoocam',
                                               'uvp5ccelter_group2',
                                               'uvp5ccelter_group1',
                                               'flowcam_macro_2024-04_beta',
                                               'SCN_flowcam_group1'
                          ) \
                      """


def upgrade():
    op.execute(DELETE_FEATURES_SQL)
    op.execute(UPDATE_PROJECTS_SQL)


def downgrade():
    pass
