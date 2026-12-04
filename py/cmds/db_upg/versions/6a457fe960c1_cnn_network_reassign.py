"""cnn network reassign

Revision ID: 6a457fe960c1
Revises: c593af18f13a
Create Date: 2026-10-07 16:00:00.000000

"""

# revision identifiers, used by Alembic.
revision = "6a457fe960c1"
down_revision = "c593af18f13a"

from typing import Dict, List, Optional

from alembic import op

from FS.MachineLearningModels import SavedModels
from helpers.AppConfig import Config

# FlowCam projects: network chosen per project, from flowcam_feature_extractors.csv
# (2026-12-04, projid,cnn_network_id). None = NA in the file: no suitable network, the
# project stays without one. FlowCam projects not listed here are not assigned either.
FLOWCAM_NETWORKS: Dict[int, Optional[str]] = {
    640: "flowcam_colour_beta_2025-04-28",
    641: "flowcam_colour_beta_2025-04-28",
    864: "flowcam_colour_beta_2025-04-28",
    878: "flowcam",
    905: "flowcam_colour_beta_2025-04-28",
    923: "flowcam_colour_beta_2025-04-28",
    924: "flowcam_colour_beta_2025-04-28",
    925: "flowcam_colour_beta_2025-04-28",
    977: "flowcam_colour_beta_2025-04-28",
    1256: None,
    1452: "flowcam",
    1543: "flowcam_colour_beta_2025-04-28",
    1650: "flowcam",
    2165: "flowcam_colour_beta_2025-04-28",
    2423: "flowcam",
    2500: "flowcam",
    2556: "flowcam",
    2557: "flowcam",
    2756: "flowcam_colour_beta_2025-04-28",
    3514: "flowcam",
    3703: "flowcam",
    3786: "flowcam",
    3795: "flowcam",
    3798: "flowcam",
    3807: "flowcam",
    3873: "flowcam_colour_beta_2025-04-28",
    4063: "flowcam",
    4277: "flowcam",
    5164: "flowcam_colour_beta_2025-04-28",
    5181: "flowcam_colour_beta_2025-04-28",
    5227: "flowcam_colour_beta_2025-04-28",
    5237: "flowcam_colour_beta_2025-04-28",
    5239: "flowcam_colour_beta_2025-04-28",
    5306: "flowcam_colour_beta_2025-04-28",
    5327: "flowcam_colour_beta_2025-04-28",
    5437: None,
    5445: "flowcam",
    5462: "flowcam_colour_beta_2025-04-28",
    5485: "flowcam_colour_beta_2025-04-28",
    5543: "flowcam_colour_beta_2025-04-28",
    5544: "flowcam_colour_beta_2025-04-28",
    5705: "flowcam_colour_beta_2025-04-28",
    5710: "flowcam_colour_beta_2025-04-28",
    5748: "flowcam_colour_beta_2025-04-28",
    5751: "flowcam_colour_beta_2025-04-28",
    5773: "flowcam_colour_beta_2025-04-28",
    5784: "flowcam_colour_beta_2025-04-28",
    6037: "flowcam_colour_beta_2025-04-28",
    6129: "flowcam_colour_beta_2025-04-28",
    6381: "flowcam",
    6382: "flowcam",
    6474: "flowcam",
    6485: "flowcam",
    6518: "flowcam",
    6549: "flowcam",
    6550: "flowcam",
    6551: "flowcam",
    6552: "flowcam",
    6790: "flowcam_colour_beta_2025-04-28",
    6799: "flowcam",
    6800: None,
    6872: "flowcam",
    7157: "flowcam",
    7277: "flowcam_colour_beta_2025-04-28",
    7689: None,
    7702: "flowcam",
    7745: None,
    7746: None,
    7747: None,
    7748: None,
    7749: None,
    7750: None,
    7751: None,
    7752: None,
    7753: None,
    7754: None,
    7755: None,
    7756: None,
    7757: None,
    7894: None,
    8021: "flowcam",
    8736: None,
    8737: None,
    8742: None,
    8743: None,
    8750: "flowcam",
    8756: None,
    8817: "flowcam",
    8843: None,
    8866: None,
    8900: "flowcam",
    8901: None,
    9110: None,
    9207: None,
    9924: "flowcam",
    10051: "flowcam_colour_beta_2025-04-28",
    10479: "flowcam_colour_beta_2025-04-28",
    10540: "flowcam",
    10541: "flowcam",
    10989: "flowcam_colour_beta_2025-04-28",
    11068: None,
    11082: "flowcam_colour_beta_2025-04-28",
    11255: "flowcam",
    11308: "flowcam",
    11324: "flowcam",
    11325: "flowcam",
    12001: "flowcam",
    12184: "flowcam_colour_beta_2025-04-28",
    12402: "flowcam_colour_beta_2025-04-28",
    12447: "flowcam",
    12464: "flowcam_colour_beta_2025-04-28",
    12465: "flowcam_colour_beta_2025-04-28",
    12909: "flowcam_colour_beta_2025-04-28",
    13142: "flowcam",
    13711: "flowcam",
    13880: "flowcam_colour_beta_2025-04-28",
    13925: "flowcam",
    13926: "flowcam",
    14490: "flowcam_colour_beta_2025-04-28",
    14675: "flowcam",
    14720: None,
    15162: "flowcam_colour_beta_2025-04-28",
    15424: "flowcam_colour_beta_2025-04-28",
    15452: "flowcam_colour_beta_2025-04-28",
    15454: None,
    15455: None,
    15474: "flowcam_colour_beta_2025-04-28",
    15992: None,
    16274: "flowcam",
    16275: "flowcam",
    16385: "flowcam",
    16603: "flowcam_colour_beta_2025-04-28",
    16790: "flowcam",
    16837: None,
    16854: None,
    17046: "flowcam_colour_beta_2025-04-28",
    17211: None,
    17221: "flowcam_colour_beta_2025-04-28",
    17331: "flowcam_colour_beta_2025-04-28",
    17342: "flowcam",
    17446: "flowcam_colour_beta_2025-04-28",
    17480: "flowcam_colour_beta_2025-04-28",
    17535: "flowcam",
    17598: "flowcam_colour_beta_2025-04-28",
    17629: "flowcam",
    17718: "flowcam_colour_beta_2025-04-28",
    17913: "flowcam",
    17945: None,
    18090: "flowcam_colour_beta_2025-04-28",
    18099: "flowcam",
    18100: "flowcam_colour_beta_2025-04-28",
    18222: "flowcam",
    18367: "flowcam",
    18500: "flowcam",
    18669: None,
    18755: None,
    18774: "flowcam_colour_beta_2025-04-28",
    18851: "flowcam",
    18861: "flowcam",
    18864: "flowcam",
    18865: "flowcam",
    18979: "flowcam",
    18988: "flowcam_colour_beta_2025-04-28",
    19136: "flowcam",
    19380: "flowcam_colour_beta_2025-04-28",
    19388: None,
    19536: "flowcam",
    19762: "flowcam_colour_beta_2025-04-28",
    20083: "flowcam",
    20107: "flowcam_colour_beta_2025-04-28",
    20163: "flowcam_colour_beta_2025-04-28",
    20308: None,
    20616: "flowcam_colour_beta_2025-04-28",
    20735: "flowcam_colour_beta_2025-04-28",
    20750: "flowcam_colour_beta_2025-04-28",
    20833: "flowcam_colour_beta_2025-04-28",
    20960: "flowcam_colour_beta_2025-04-28",
    21028: "flowcam_colour_beta_2025-04-28",
    21058: "flowcam_colour_beta_2025-04-28",
    21082: "flowcam_colour_beta_2025-04-28",
    21137: "flowcam_colour_beta_2025-04-28",
    21156: None,
    21188: "flowcam_colour_beta_2025-04-28",
    21215: "flowcam_colour_beta_2025-04-28",
    21279: "flowcam_colour_beta_2025-04-28",
    21320: "flowcam_colour_beta_2025-04-28",
    21353: "flowcam_colour_beta_2025-04-28",
    21359: "flowcam_colour_beta_2025-04-28",
    21360: "flowcam_colour_beta_2025-04-28",
    21378: "flowcam_colour_beta_2025-04-28",
    21380: "flowcam_colour_beta_2025-04-28",
    21419: "flowcam_colour_beta_2025-04-28",
    21458: "flowcam_colour_beta_2025-04-28",
    21465: "flowcam_colour_beta_2025-04-28",
    21634: "flowcam",
    21648: "flowcam",
    21717: None,
    21824: "flowcam_colour_beta_2025-04-28",
    21829: "flowcam_colour_beta_2025-04-28",
    21838: "flowcam_colour_beta_2025-04-28",
    21863: "flowcam_colour_beta_2025-04-28",
    21872: "flowcam_colour_beta_2025-04-28",
    21879: "flowcam_colour_beta_2025-04-28",
    21882: "flowcam_colour_beta_2025-04-28",
    21898: "flowcam_colour_beta_2025-04-28",
    21900: "flowcam_colour_beta_2025-04-28",
    21911: "flowcam_colour_beta_2025-04-28",
    21916: "flowcam_colour_beta_2025-04-28",
    22139: "flowcam",
    22140: "flowcam_colour_beta_2025-04-28",
    22141: "flowcam_colour_beta_2025-04-28",
    22142: "flowcam_colour_beta_2025-04-28",
    22144: "flowcam_colour_beta_2025-04-28",
    22145: "flowcam_colour_beta_2025-04-28",
    22150: "flowcam_colour_beta_2025-04-28",
    22163: "flowcam_colour_beta_2025-04-28",
    22209: "flowcam",
    22224: "flowcam",
    22259: "flowcam",
    22329: "flowcam",
    22431: "flowcam",
    22448: "flowcam_colour_beta_2025-04-28",
    22501: "flowcam",
    22567: "flowcam_colour_beta_2025-04-28",
    22569: "flowcam_colour_beta_2025-04-28",
    22615: "flowcam_colour_beta_2025-04-28",
    22619: "flowcam_colour_beta_2025-04-28",
    22677: "flowcam",
    22733: "flowcam",
    22734: "flowcam",
    22735: "flowcam",
    22837: "flowcam_colour_beta_2025-04-28",
    22900: "flowcam",
    23042: None,
    23100: "flowcam",
    23107: "flowcam_colour_beta_2025-04-28",
    23120: "flowcam",
    23123: "flowcam_colour_beta_2025-04-28",
    23129: None,
    23276: None,
    23308: "flowcam_colour_beta_2025-04-28",
    23429: None,
    23493: "flowcam",
    23695: "flowcam",
    24204: "flowcam",
    24223: "flowcam",
    24225: None,
    24239: "flowcam",
    24243: "flowcam",
    24292: "flowcam",
    24293: "flowcam",
    24294: "flowcam",
    24304: "flowcam",
    24324: "flowcam",
    24363: "flowcam",
    24440: "flowcam",
}

# Plain SQL only, so that offline mode (`alembic upgrade --sql`, QA/py/pg_files/upgrade_prod.sql)
# produces exactly what online mode runs. The available networks (MODELSAREA directory) are
# read when the SQL is produced.
UPGRADE_SQL = r"""
-- SQL port of the "match by instrument" rules of new_cnns_for_ecotaxa.R, applied only to the projects
-- without CNN network (NULL or blank cnn_network_id) as they are in the DB at upgrade time.
-- Projects with a network keep it, and their CNN features, untouched.
-- FlowCam projects take the network chosen for each of them in flowcam_feature_extractors.csv
-- (the flowcam CTE); NA there, or not listed, means no network, with no fallback.
-- Using the networks really available (MODELSAREA) and the instrument "clear" network, i.e. the only
-- available network whose name starts with the instrument id (case and punctuation apart), a project gets:
--  - the network chosen by the R rules (FlowCam: by the file), if available;
--  - else, except for FlowCam, the clear network, if any;
--  - else nothing, it stays without network.
-- Every change is logged in projects_cnn_reassign_log (kept for audit/downgrade, to drop later).
CREATE TABLE projects_cnn_reassign_log (
    projid INTEGER NOT NULL PRIMARY KEY,
    instrument_id VARCHAR(32),
    old_cnn_network_id VARCHAR(50),
    r_cnn_network_id VARCHAR(50),
    new_cnn_network_id VARCHAR(50)
);

INSERT INTO projects_cnn_reassign_log (projid, instrument_id, old_cnn_network_id, r_cnn_network_id,
                                       new_cnn_network_id)
WITH avail(network) AS (VALUES {available}),
     flowcam(projid, network) AS (VALUES {flowcam}),
     clear AS (SELECT ins.instrument_id, min(avail.network) AS network
                 FROM instrument ins
                 JOIN avail
                   ON lower(regexp_replace(avail.network, '[^a-zA-Z0-9]', '', 'g'))
                          LIKE lower(regexp_replace(ins.instrument_id, '[^a-zA-Z0-9]', '', 'g')) || '%'
                WHERE regexp_replace(ins.instrument_id, '[^a-zA-Z0-9]', '', 'g') <> ''
                GROUP BY ins.instrument_id
               HAVING count(*) = 1),
     prj AS (SELECT projid,
                    instrument_id,
                    cnn_network_id AS old_cnn
               FROM projects
              WHERE NULLIF(btrim(cnn_network_id), '') IS NULL),
     r AS (SELECT prj.*,
                  CASE instrument_id
                      -- FlowCam: per project, from flowcam_feature_extractors.csv
                      WHEN 'FlowCam' THEN (SELECT flowcam.network FROM flowcam
                                            WHERE flowcam.projid = prj.projid)
                      -- match by instrument
                      WHEN 'IFCB' THEN 'ifcb'
                      WHEN 'ISIIS' THEN 'isiis'
                      WHEN 'PlanktoScope' THEN 'planktoscope_2022-09'
                      WHEN 'UVP5HD' THEN 'UVP5HD-2024-01'
                      WHEN 'UVP5SD' THEN 'UVP5SD-2024-01'
                      WHEN 'UVP6' THEN 'uvp6_beta_2022-01-26'
                      WHEN 'ZooCam' THEN 'zoocam_2022-04-06'
                      WHEN 'Zooscan' THEN 'zooscan'
                      END AS r_cnn
             FROM prj),
     new AS (SELECT r.*,
                    CASE
                        -- R choice available
                        WHEN r_cnn IN (SELECT network FROM avail) THEN r_cnn
                        -- FlowCam: the file's choice only, no fallback
                        WHEN r.instrument_id = 'FlowCam' THEN NULL
                        -- else the clear one, if any
                        ELSE clear.network
                        END AS new_cnn
               FROM r
               LEFT JOIN clear ON clear.instrument_id = r.instrument_id)
SELECT projid,
       instrument_id,
       old_cnn,
       r_cnn,
       new_cnn
  FROM new
 WHERE new_cnn IS NOT NULL;

UPDATE projects prj
   SET cnn_network_id = log.new_cnn_network_id
  FROM projects_cnn_reassign_log log
 WHERE prj.projid = log.projid;
"""

DOWNGRADE_SQL = r"""
-- CNN network ids are restored, deleted CNN features are not (recomputed by predictions).
UPDATE projects prj
   SET cnn_network_id = log.old_cnn_network_id
  FROM projects_cnn_reassign_log log
 WHERE prj.projid = log.projid;

DROP TABLE projects_cnn_reassign_log;
"""


def upgrade_sql(networks: List[str]) -> str:
    """The upgrade SQL, for the given available networks."""
    assert len(networks) > 0, "No CNN network found in MODELSAREA, cannot reassign."
    available = ", ".join(
        "('%s')" % a_network.replace("'", "''") for a_network in sorted(networks)
    )
    flowcam = ", ".join(
        "(%d, %s)"
        % (prj_id, "NULL" if a_network is None else "'%s'" % a_network.replace("'", "''"))
        for prj_id, a_network in sorted(FLOWCAM_NETWORKS.items())
    )
    # str.replace and not format(), the SQL has braces in it
    return UPGRADE_SQL.replace("{available}", available).replace("{flowcam}", flowcam)


def upgrade():
    op.execute(upgrade_sql(SavedModels(Config()).list()))


def downgrade():
    op.execute(DOWNGRADE_SQL)
