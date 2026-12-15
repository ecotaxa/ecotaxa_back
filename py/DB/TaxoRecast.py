# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2023  Picheral, Colin, Irisson (UPMC-CNRS)
#
from enum import Enum
from typing import Any, TYPE_CHECKING

from sqlalchemy import Identity
from sqlalchemy.orm import mapped_column

from DB.helpers.ORM import Model, Mapped
from .helpers.DDL import ForeignKey
from .helpers.Postgres import VARCHAR, INTEGER, JSONB

if TYPE_CHECKING:
    from .Collection import Collection
    from .Project import Project


class RecastOperation(str, Enum):
    # Taxa are recast during Project prediction input phase, from reference dataset
    prediction_input = "pre_predict"
    # Taxa are recast during Project prediction output phase (unused)
    prediction_output = "post_predict"
    # Taxa are recast during Project summary export or Project general export
    project_export = "project_export"
    # Taxa are recast during Collection summary export or Collection general export
    collection_export = "collection_export"
    # Taxa recast overwrite automatic worms recast
    dwca_export_occurrence = "dwca_export_occurrence"
    # Taxa recast in dwca
    dwca_export_emof = "dwca_export_emof"
    # Missing taxa are recast during Project import
    project_import = "project_import"


class TaxoRecast(Model):
    """
    Make taxa appear as others (map) or disappear (filter) to an operation, in a given context.
    """

    __tablename__ = "taxo_recast"
    recast_id: Mapped[int] = mapped_column(
        INTEGER, Identity(always=True), primary_key=True
    )
    # The context is: all projects in this specific collection
    collection_id: Mapped[int | None] = mapped_column(
        INTEGER, ForeignKey("collection.id", ondelete="CASCADE")
    )
    # The context is: this specific project
    project_id: Mapped[int | None] = mapped_column(
        INTEGER, ForeignKey("projects.projid", ondelete="CASCADE")
    )
    # During this operation
    operation: Mapped[str] = mapped_column(VARCHAR(32))
    # Transforms in the form of a JSON object {from:to}, both taxa IDs, but from is a str
    # with 'to being null' means "filter out". Do some JSONB in case we need to query there.
    transforms: Mapped[Any] = mapped_column(JSONB)
    # Some doc per transform, JSON object with {from:doc}, from being str(ID) and doc being string
    documentation: Mapped[Any] = mapped_column(JSONB)

    if TYPE_CHECKING:
        # The relationship(s) are created in Relations.py but the typing here helps IDE
        collection: Mapped[Collection | None]
        project: Mapped[Project | None]

    def __str__(self):
        return "{0}/{1}/{2}".format(self.collection_id, self.project_id, self.operation)
