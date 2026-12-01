# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Centralized per-table configuration for technical project dump and import.
#
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Tuple

from DB.Acquisition import ACQ_PRJ_OFFSET, Acquisition
from DB.CNNFeatureVector import ObjectCNNFeatureVector
from DB.Collection import Collection, CollectionProject
from DB.Image import Image, ImageFile
from DB.Instrument import Instrument
from DB.Object import OBJ_PRJ_OFFSET, ObjectFields, ObjectHeader, ObjectsClassifHisto
from DB.Prediction import Prediction, PredictionHisto
from DB.Process import Process
from DB.Project import Project, ProjectTaxoStat
from DB.ProjectPrivilege import ProjectPrivilege
from DB.ProjectVariables import ProjectVariables
from DB.Sample import SAM_PRJ_OFFSET, Sample
from DB.TaxoRecast import TaxoRecast
from DB.Taxonomy import Taxonomy, TaxonomyChangeLog
from DB.Training import Training
from DB.User import Organization, User
from DB.UserPreferences import UserPreferences

ProgressCallback = Callable[[int, str], None]


def dedup_progress_cb(
    progress_cb: Optional[ProgressCallback],
) -> Optional[ProgressCallback]:
    """
    Wrap progress_cb to suppress consecutive calls with the same (percent, message).
    """
    if progress_cb is None:
        return None
    last_reported: Optional[Tuple[int, str]] = None

    def _wrapped(percent: int, message: str) -> None:
        nonlocal last_reported
        current = (percent, message)
        if current == last_reported:
            return
        last_reported = current
        progress_cb(percent, message)

    return _wrapped


@dataclass(frozen=True)
class TableDumpConfig:
    """
    Per-table configuration for technical dump/import in FK dependency order.

    ``col_offsets`` maps column names to remapping behavior when importing into a
    different ``target_project_id``:
      - ``None``: replace ``source_project_id`` with ``target_project_id``
      - ``int``: shift ID by ``(target_project_id - source_project_id) * offset``
    """

    model: Any
    col_offsets: Mapping[str, Optional[int]] = field(default_factory=dict)
    conflict_tolerant: bool = False
    regenerate_pk: Optional[Tuple[str, Optional[str]]] = None
    fk_remaps: Mapping[str, str] = field(default_factory=dict)

    @property
    def table_name(self) -> str:
        return self.model.__tablename__


# Ordered in FK dependency order (must match TechnicalDump._table_queries).
TABLE_DUMP_CONFIGS: Tuple[TableDumpConfig, ...] = (
    TableDumpConfig(Instrument, conflict_tolerant=True),
    TableDumpConfig(Organization, conflict_tolerant=True),
    TableDumpConfig(
        User,
        conflict_tolerant=True,
        fk_remaps={"organization_id": Organization.__tablename__},
    ),
    TableDumpConfig(Taxonomy, conflict_tolerant=True),
    TableDumpConfig(
        Collection,
        conflict_tolerant=True,
        fk_remaps={
            "provider_user_id": User.__tablename__,
            "contact_user_id": User.__tablename__,
        },
    ),
    TableDumpConfig(Project, col_offsets={"projid": None}),
    TableDumpConfig(
        ProjectPrivilege,
        col_offsets={"projid": None},
        regenerate_pk=(ProjectPrivilege.id.name, "nextval('seq_projectspriv')"),
        fk_remaps={"member": User.__tablename__},
    ),
    TableDumpConfig(ProjectTaxoStat, col_offsets={"projid": None}),
    TableDumpConfig(ProjectVariables, col_offsets={"project_id": None}),
    TableDumpConfig(
        TaxoRecast,
        col_offsets={"project_id": None},
        regenerate_pk=(TaxoRecast.recast_id.name, None),
        fk_remaps={"collection_id": Collection.__tablename__},
    ),
    TableDumpConfig(
        CollectionProject,
        col_offsets={"project_id": None},
        fk_remaps={"collection_id": Collection.__tablename__},
    ),
    TableDumpConfig(
        UserPreferences,
        col_offsets={"project_id": None},
        fk_remaps={"user_id": User.__tablename__},
    ),
    TableDumpConfig(
        Training,
        col_offsets={"projid": None},
        conflict_tolerant=True,
        fk_remaps={"training_author": User.__tablename__},
    ),
    TableDumpConfig(
        Sample,
        col_offsets={"projid": None, "sampleid": SAM_PRJ_OFFSET},
    ),
    TableDumpConfig(
        Acquisition,
        col_offsets={"acquisid": ACQ_PRJ_OFFSET, "acq_sample_id": SAM_PRJ_OFFSET},
    ),
    TableDumpConfig(Process, col_offsets={"processid": ACQ_PRJ_OFFSET}),
    TableDumpConfig(
        ObjectHeader,
        col_offsets={"objid": OBJ_PRJ_OFFSET, "acquisid": ACQ_PRJ_OFFSET},
        fk_remaps={"classif_who": User.__tablename__},
    ),
    TableDumpConfig(
        ObjectFields,
        col_offsets={"objfid": OBJ_PRJ_OFFSET, "acquis_id": ACQ_PRJ_OFFSET},
    ),
    TableDumpConfig(
        Image,
        col_offsets={
            "objid": OBJ_PRJ_OFFSET,
        },
    ),
    TableDumpConfig(ImageFile),
    TableDumpConfig(
        ObjectsClassifHisto,
        col_offsets={"objid": OBJ_PRJ_OFFSET},
        fk_remaps={"classif_who": User.__tablename__},
    ),
    TableDumpConfig(ObjectCNNFeatureVector, col_offsets={"objcnnid": OBJ_PRJ_OFFSET}),
    TableDumpConfig(
        Prediction,
        col_offsets={"object_id": OBJ_PRJ_OFFSET},
        fk_remaps={"training_id": Training.__tablename__},
    ),
    TableDumpConfig(
        PredictionHisto,
        col_offsets={"object_id": OBJ_PRJ_OFFSET},
        fk_remaps={"training_id": Training.__tablename__},
    ),
    TableDumpConfig(TaxonomyChangeLog, col_offsets={"project_id": None}),
)


# Natural-key remapping for conflict-tolerant reference/shared tables during import.
#
# Goal:
#   When importing a technical archive into a different EcoTaxa instance, shared
#   entities (organizations, users, collections, trainings) may already exist in
#   the target database under a different surrogate primary key, or an unrelated
#   row may already occupy the archived primary key. Blindly doing
#   `ON CONFLICT DO NOTHING` would silently drop the row and leave downstream
#   foreign keys pointing to the wrong entity (or failing with FK violations).
#
#   Instead, `TechImport` resolves each archived row by its natural key into a
#   temporary `_id_map_<table>(old_id, new_id)` table:
#     1. If a target row (`tgt`) matches the staging row (`t`) on `match_cond`,
#        the archived row is not inserted and `old_id` is mapped to `tgt.<pk_col>`.
#     2. Otherwise, the row is inserted, keeping `old_id` if free in `tgt` or
#        allocating a fresh ID from `seq_name` if `old_id` is already taken.
#     3. Any `old_id <> new_id` mapping is propagated to dependent tables via
#        `TableDumpConfig.fk_remaps`.
#
# Format:
#   table_name -> (pk_col, seq_name, match_cond)
#     - pk_col: surrogate primary key column name
#     - seq_name: PostgreSQL sequence used when a fresh pk_col must be allocated
#     - match_cond: SQL predicate joining staging alias `t` with target alias `tgt`
NATURAL_KEY_REMAP: Mapping[str, Tuple[str, str, str]] = {
    Organization.__tablename__: ("id", "organizations_id_seq", "tgt.name = t.name"),
    User.__tablename__: ("id", "seq_users", "tgt.email = t.email"),
    Collection.__tablename__: ("id", "collection_id_seq", "tgt.title = t.title"),
    Training.__tablename__: (
        "training_id",
        "training_training_id_seq",
        "tgt.projid = t.projid AND tgt.training_start = t.training_start AND t.projid IS NOT NULL",
    ),
}


# Primary-key conflict ignore for globally shared reference tables during import.
#
# Goal:
#   Unlike surrogate-keyed entities in `NATURAL_KEY_REMAP`, some reference tables
#   use canonical, instance-independent primary keys (`Instrument.instrument_id`
#   is a natural string key; `Taxonomy.id` is a globally synchronized EcoTaxoServer
#   taxon ID). When importing into another instance where these rows already exist,
#   they share the exact same primary key and can safely be skipped via
#   `ON CONFLICT (<pk_col>) DO NOTHING` without remapping downstream foreign keys.
#
# Format:
#   table_name -> pk_col (primary key column name used in the ON CONFLICT clause)
CONFLICT_IGNORE_PK: Mapping[str, str] = {
    Instrument.__tablename__: Instrument.instrument_id.name,
    Taxonomy.__tablename__: Taxonomy.id.name,
}
