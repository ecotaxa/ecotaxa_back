# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2022-2024 LOVNOWER : Amblard, Colin, Irisson, Reutenauer (UPMC-CNRS-FOTONOWER)
#
# Similarity Search on a project.
#

from API_models.filters import ProjectFiltersDict
from API_models.simsearch import SimilaritySearchRsp
from BO.ObjectSet import DescribedObjectSet
from BO.Prediction import DeepFeatures
from BO.AccessControl import Action, Resource, Subject
from DB.CNNFeatureVector import ObjectCNNFeatureVector
from DB.Object import ObjectIDT
from DB.Project import ProjectIDT
from DB.helpers import SQL
from DB.helpers.Direct import text
from DB.helpers.SQL import OrderClause, SelectClause
from helpers.DynamicLogs import get_logger
from .helpers.Service import Service  # TODO: Move somewhere else

logger = get_logger(__name__)


class SimilaritySearchForProject(Service):
    """ """

    def __init__(
        self,
        project_id: ProjectIDT,
        target_id: ObjectIDT,
        filters: ProjectFiltersDict,
        size: int,
    ) -> None:
        super().__init__()
        self.project_id = project_id
        self.target_id = target_id
        self.filters = filters
        self.limit = size

    def similarity_search(self, current_user) -> SimilaritySearchRsp:
        """
        Similarity search on a project.
        """
        project = self.rw_acl.enforce(
            Subject(current_user), Action.ANNOTATE, Resource.project(self.project_id)
        ).project
        assert project is not None  # for mypy

        # Check that deep features are present for given project.
        ids_and_images = DeepFeatures.find_missing(
            self.ro_session, self.project_id, True
        )
        if len(ids_and_images) != 0:
            feature_extractor_selected = (
                project.cnn_network_id is not None and project.cnn_network_id != ""
            )
            if feature_extractor_selected:
                # Launch a feature extraction job
                # TODO: Better do a transparent dependency management objects+extractor <-> features
                # with FeatureExtractionForProject(self.req.project_id) as sce:
                #     #                    sce.run(current_user)
                #     sce.run_in_background()

                rsp: SimilaritySearchRsp = SimilaritySearchRsp(
                    neighbor_ids=[],
                    sim_scores=[],
                    message="Some or all features are missing. Predict to generate features.",
                )
                return rsp

            # No feature extractor selected, so we cannot extract features
            else:
                rsp = SimilaritySearchRsp(
                    neighbor_ids=[],
                    sim_scores=[],
                    message="Project has no feature extractor, choose one in project settings.",
                )
                return rsp

        # Prepare a where clause and parameters from filter
        object_set: DescribedObjectSet = DescribedObjectSet(
            self.ro_session, project, current_user, self.filters
        )
        order_clause = OrderClause()
        order_clause.add_expression(None, "l2_dist")
        order_clause.set_window(None, self.limit)
        dist_exp = (
            SelectClause()
            .add_expr("acq.acquisid")
            .add_expr(
                f"""cnn.objcnnid, cnn.features::halfvec(50)<->(SELECT features::halfvec(50) FROM {ObjectCNNFeatureVector.__tablename__} WHERE objcnnid={self.target_id})""",
                "l2_dist",
            )
        )
        from_, where_clause, params = object_set.get_sql(dist_exp, order_clause)

        query = f"""
        {dist_exp.get_sql()}
        FROM {from_.get_sql()} {where_clause.get_sql()} \n{order_clause.get_sql()}
        """
        self.ro_session.execute(text("SET LOCAL ivfflat.probes = 10"))
        result = self.ro_session.execute(
            text(query).execution_options(
                stream_results=True, max_row_buffer=SQL.DB_CHUNK_SIZE * 20  # 2 columns
            ),
            params,
        ).mappings()
        neighbors = []
        distances = []
        for row in result:
            neighbors.append(row["objcnnid"])
            distances.append(row["l2_dist"])
        if len(distances) >= 1:
            # Scale scores based on largest distance, and compute a similarity, ~ inverse of distance
            scale = distances[-1]
            if scale == 0:
                scores = [1 for _dist in distances]
            else:
                scores = [round(1 - (dist / scale), 4) for dist in distances]
        else:
            scores = []

        rsp = SimilaritySearchRsp(
            neighbor_ids=neighbors, sim_scores=scores, message="Success"
        )

        return rsp
