# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2024  Picheral, Colin, Irisson (UPMC-CNRS), Amblard (LOVNOWER)
#

#
# A prediction is the output of an automatic classification process.
#    This is heavily based on machine learning algorithms.
#
from enum import Enum
from json import loads as json_loads
from typing import Dict, List, Optional

import numpy as np  # type: ignore
from sqlalchemy import func

from API_models.prediction import PredictionReq
from API_operations.Prediction import PredictForProject
from BO.Job import JobBO
from DB.Acquisition import Acquisition
from DB.CNNFeatureVector import (
    # N_DEEP_FEATURES,
    # ObjectCNNFeaturesVectorBean,
    ObjectCNNFeatureVector,
)
from DB.Image import Image
from DB.Job import Job, JobIDT, DBJobStateEnum
from DB.Object import ObjectHeader, ObjectIDT
from DB.Project import Project, ProjectIDT
from DB.Sample import Sample
from DB.User import UserIDT
from DB.helpers import Session, SQL
from DB.helpers.ORM import and_
from helpers import DateTime
from helpers.DynamicLogs import get_logger

logger = get_logger(__name__)


class PredictionCause(str, Enum):
    MISSING_CNN = "missing_cnn"  # It was found that some CNNs were missing
    OBJECTS_ADDED = (
        "objects_added"  # It's known that some objects were added without their CNNs
    )
    CNN_SETUP_CHANGED = "cnn_setup_changed"  # CNN setup changed for the project


class DeepFeatures(object):
    """
    ML predicting algorithm takes as input "features" which can be either input into EcoTaxa, and correspond
    to various measurements on the image and arbitrary data. @See ObjectFields.

    OTOH, it can also _generate_ features, using another class of machine learning algorithm: CNN
     @see https://en.wikipedia.org/wiki/Convolutional_neural_network
    These other features are stored in a dedicated DB table @see ObjectCNNFeatureVector.
    """

    # SAVE_EVERY: ClassVar = 500

    @staticmethod
    def delete_all(session: Session, proj_id: ProjectIDT) -> int:
        """
        Delete all CNN features from DB, for this project.
        """
        sub_qry = session.query(ObjectHeader.objid)
        sub_qry = sub_qry.join(
            Acquisition, Acquisition.acquisid == ObjectHeader.acquisid
        )
        sub_qry = sub_qry.join(
            Sample,
            and_(
                Sample.sampleid == Acquisition.acq_sample_id, Sample.projid == proj_id
            ),
        )
        sub_qry = sub_qry.where(
            and_(
                ObjectHeader.objid == ObjectCNNFeatureVector.objcnnid,
                ObjectHeader.objid.op("<@")(func.obj_in_prj(proj_id)),
                Acquisition.acquisid.op("<@")(func.acq_in_prj(proj_id)),
            )
        )
        nb_deleted = (
            session.query(ObjectCNNFeatureVector)
            .filter(sub_qry.exists())
            .delete(synchronize_session=False)
        )
        return nb_deleted

    @staticmethod
    def find_missing(
        session: Session, proj_id: ProjectIDT, fast: bool = False
    ) -> Dict[ObjectIDT, str]:
        """
        Find missing cnn features for this project.
        :param fast: If set, do a fast check that some are absent, not listing them all.
                    Note: It _still_ takes a few seconds for millions of objects
        """
        qry = session.query(ObjectHeader.objid, Image.imgid, Image.orig_file_name)
        qry = qry.where(ObjectHeader.objid.op("<@")(func.obj_in_prj(proj_id)))
        qry = qry.join(Acquisition, Acquisition.acquisid == ObjectHeader.acquisid)
        qry = qry.where(Acquisition.acquisid.op("<@")(func.acq_in_prj(proj_id)))
        qry = qry.join(
            Sample,
            and_(
                Sample.sampleid == Acquisition.acq_sample_id, Sample.projid == proj_id
            ),
        )
        qry = qry.outerjoin(Image)  # For detecting missing images
        qry = qry.outerjoin(ObjectCNNFeatureVector)  # For detecting missing features
        # noinspection PyComparisonWithNone
        qry = qry.filter(ObjectCNNFeatureVector.objcnnid == None)  # SQLAlchemy
        if not fast:
            qry = qry.order_by(ObjectHeader.objid, Image.imgrank)
            qry = qry.yield_per(SQL.DB_CHUNK_SIZE * 10)  # 3 columns
        if fast:
            # We don't need the whole list to check that some are missing
            qry = qry.limit(10)
        ret = {}
        for objid, imgid, orig_file_name in qry:
            assert imgid is not None, "Object %d has no image in DB" % objid
            if not objid in ret:
                ret[objid] = Image.img_from_id_and_orig(imgid, orig_file_name)
            else:  # Only pick the first image
                pass
        return ret

    @staticmethod
    def _active_prediction_jobs(session: Session, proj_id: ProjectIDT) -> List[Job]:
        """
        Return all active (Pending, Starting, or Running) Prediction jobs targeting `proj_id`.
        """
        active_jobs = (
            session.query(Job)
            .filter(
                Job.id > 0,
                Job.type == PredictForProject.JOB_TYPE,
                Job.state.in_(
                    (
                        DBJobStateEnum.Pending,
                        DBJobStateEnum.Starting,
                        DBJobStateEnum.Running,
                    )
                ),
            )
            .all()
        )
        ret: List[Job] = []
        for a_job in active_jobs:
            if not a_job.params:
                continue
            try:
                params = json_loads(a_job.params)
            except ValueError:
                continue
            if params.get("req", {}).get("project_id") == proj_id:
                ret.append(a_job)
        return ret

    @classmethod
    def kill_existing_predictions(cls, session: Session, proj_id: ProjectIDT) -> int:
        """
        Mark any active (Pending, Starting, or Running) Prediction job targeting `proj_id`
        as killed (Error / KILLED_MESSAGE).
        Returns the number of killed jobs.
        """
        now = DateTime.now_time()
        killed = 0
        for a_job in cls._active_prediction_jobs(session, proj_id):
            a_job.state = DBJobStateEnum.Error
            a_job.progress_msg = JobBO.KILLED_MESSAGE
            a_job.updated_on = now
            killed += 1
        return killed

    @classmethod
    def enqueue_prediction(
        cls,
        session: Session,
        proj_id: ProjectIDT,
        user_id: UserIDT,
        cause: PredictionCause,
    ) -> Optional[JobIDT]:
        """
        Add a pending Prediction job for `proj_id` (with use_scn=True and others params).
        """
        if cause == PredictionCause.MISSING_CNN and cls._active_prediction_jobs(
            session, proj_id
        ):
            return None

        req = PredictionReq(
            project_id=proj_id,
            source_project_ids=[proj_id],
            learning_limit=None,
            features=[],
            categories=[0],
            use_scn=True,
            pre_mapping={},
        )
        args = {
            "req": req.model_dump(),
            "filters": {},
        }
        new_job = JobBO.create_job(user_id, "Prediction", args)
        session.add(new_job)
        session.flush([new_job])
        return new_job.id

    @classmethod
    def enqueue_prediction_to_generate(
        cls,
        session: Session,
        proj_id: ProjectIDT,
        user_id: UserIDT,
        cause: PredictionCause,
    ) -> Optional[JobIDT]:
        """
        If `cause` is `PredictionCause.CNN_SETUP_CHANGED`, kill any active Prediction
        jobs targeting `proj_id` and delete all existing CNN features for `proj_id`.
        Then, if the project has a CNN network configured and at least one object is
        missing CNN features, enqueue a pending Prediction job.
        """
        if cause == PredictionCause.CNN_SETUP_CHANGED:
            cls.kill_existing_predictions(session, proj_id)
            # Delete CNN features, which depend on the CNN network and image position
            cls.delete_all(session, proj_id)
        project = session.get(Project, proj_id)
        if project is None or not project.cnn_network_id:
            return None
        if not cls.find_missing(session, proj_id, fast=True):
            return None
        return cls.enqueue_prediction(session, proj_id, user_id, cause=cause)

    # Now in ecotaxa_ML_back
    # @classmethod
    # def save(cls, session: Session, proj_id: ProjectIDT, features: Any) -> int:
    #     """
    #     Insert CNN features to DB.
    #     Features is an iterable dict-like, a pandas dataframe for the moment.
    #     """
    #     writer = DBWriter(session, proj_id)
    #     nb_rows = 0
    #     # for a_rec in features.to_records(index=True): # This is nice and can produce tuple()
    #     # but I found no way to feed them into DBWriter without going low-level.
    #     for obj_id, row in features.iterrows():
    #         bean = ObjectCNNFeaturesVectorBean(obj_id, row)
    #         writer.add_cnn_features_with_pk(bean)
    #         nb_rows += 1
    #         if nb_rows % cls.SAVE_EVERY == 0:
    #             writer.do_bulk_save()
    #     writer.do_bulk_save()
    #     return nb_rows

    # Now in ecotaxa_ML_back
    # @classmethod
    # def read_for_objects(
    #     cls, session: Session, oid_lst: List[int]
    # ) -> Result:  # TODO: Should be ObjectIDListT
    #     """
    #     Read CNN lines AKA features, in order, for given object_ids
    #     """
    #     fk_to_objid = ObjectCNNFeatureVector.objcnnid.name
    #     sql = "SELECT features "
    #     sql += " FROM " + ObjectCNNFeatureVector.__tablename__
    #     sql += (
    #         " JOIN UNNEST(:oids) WITH ORDINALITY AS ordr (objid, seq) ON "
    #         + fk_to_objid
    #         + " = ordr.objid "
    #     )
    #     sql += " ORDER BY ordr.seq "
    #     stmt = text(sql).bindparams(
    #         bindparam("oids", type_=ARRAY(BIGINT)),
    #     )
    #     params = {"oids": oid_lst}
    #     res: Result = session.execute(stmt, params=params)
    #     return res

    # Now in ecotaxa_ML_back
    # @classmethod
    # def np_read_for_objects(cls, session: Session, oid_lst: List[int]) -> ndarray:
    #     """
    #     Read CNN lines AKA features, in order, for given object_ids, into a NumPy array
    #     """
    #     res = cls.read_for_objects(session, oid_lst)
    #     ret: ndarray = np.ndarray(
    #         shape=(len(oid_lst), len(res.keys())), dtype=np.float32
    #     )
    #     ndx = 0
    #     for a_row in res:
    #         all_feats = (
    #             a_row["features"].strip("[]").split(",")
    #             if type(a_row["features"]) == str
    #             else a_row["features"]
    #         )
    #         ret[ndx] = [float(x) for x in all_feats]
    #         ndx += 1
    #     assert ndx == len(
    #         oid_lst
    #     ), "Not enough CNN features in DB: expected %d read %d" % (len(oid_lst), ndx)
    #     return ret
