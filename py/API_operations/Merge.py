# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
from typing import List, Dict, Union

from sqlalchemy.orm import Session

from API_models.merge import MergeRsp
from BO.Bundle import InBundle
from BO.Mappings import ProjectMapping, RemapOp, MAPPED_TABLES, MappedTableTypeT
from BO.Prediction import DeepFeatures, PredictionCause
from BO.Project import ProjectBO
from BO.ProjectPrivilege import ProjectPrivilegeBO
from BO.AccessControl import Action, Resource, Subject
from DB.Acquisition import Acquisition, AcquisitionIDT
from DB.Object import ObjectHeader, ObjectFields
from DB.Project import Project
from DB.Sample import Sample, SampleIDT, SAM_PRJ_OFFSET
from DB.helpers import SQL
from DB.helpers.ORM import orm_equals, any_, all_, func, update, delete, not_, or_
from DB.helpers.Postgres import values_cte, text
from helpers.DynamicLogs import get_logger
from .helpers.Service import Service

logger = get_logger(__name__)

FIX_FOREIGN_CHUNK_SIZE = 8000


class MergeService(Service):
    """
    Merge operation, move everything from source into a destination project.
    """

    def __init__(self, prj_id: int, src_prj_id: int, dry_run: bool):
        super().__init__()
        # params
        self.prj_id = prj_id
        self.src_prj_id = src_prj_id
        self.dry_run = dry_run
        # work vars
        self.remap_operations: Dict[MappedTableTypeT, List[RemapOp]] = {}
        self.dest_augmented_mappings = ProjectMapping()

    def run(self, current_user_id: int) -> MergeRsp:
        return self.do_run(current_user_id)

    def do_run(self, current_user_id: int) -> MergeRsp:
        """
            Run the service, merge the projects.
        :return:
        """
        # Security check: Manage on the destination, then on the source. Both become
        # recent projects.
        subject = Subject(current_user_id)
        for a_prj_id in (self.prj_id, self.src_prj_id):
            self.rw_acl.enforce(
                subject, Action.ADMINISTRATE, Resource.project(a_prj_id)
            )
        # OK
        prj = self.session.get(Project, self.prj_id)
        assert prj is not None
        src_prj = self.session.get(Project, self.src_prj_id)
        assert src_prj is not None

        logger.info("Validating Merge of '%s'", prj.title)
        ret = MergeRsp()
        errs = self._verify_possible(prj, src_prj)
        ret.errors = errs
        # Exit if errors or dry run
        if self.dry_run or len(errs) > 0:
            return ret

        logger.info("Remaps: %s", self.remap_operations)
        # Go for real if not dry run AND len(errs) == 0

        if src_prj.cnn_network_id != prj.cnn_network_id or (
            src_prj.cnn_image_position or 1
        ) != (prj.cnn_image_position or 1):
            # The features _follow_ the objects during the merge due to DB CASCADE,
            # so we erase them from source, in order to _not_ find them flawed in target.
            nb_deleted = DeepFeatures.delete_all(self.session, self.src_prj_id)
            logger.info(
                "Deleted %d CNN features from source project %d",
                nb_deleted,
                self.src_prj_id,
            )

        logger.info("Starting Merge of '%s'", prj.title)
        self._do_merge(prj, src_prj)
        self.session.commit()

        # Recompute stats and so on
        ProjectBO.do_after_load(self.session, prj_id=self.prj_id)
        DeepFeatures.enqueue_prediction_to_generate(
            self.session,
            self.prj_id,
            current_user_id,
            cause=PredictionCause.OBJECTS_ADDED,
        )  # Will do nothing 99% of the times as models are the same
        self.session.commit()
        return ret

    def _verify_possible(self, dest_prj: Project, src_prj: Project) -> List[str]:
        """
        Verify that the merge would not mean a loss of information.
            The mappings of src project should be preserved and copied into dest project.
            Augmented mappings should fit in the allowed maximum size for each entity.
        :param dest_prj:
        :param src_prj:
        :return: a list of problems, empty means we can proceed.
        """
        ret = []
        if dest_prj.instrument_id != src_prj.instrument_id:
            ret.append("Source and target projects have different instruments")
        dest_mappings = ProjectMapping().load_from_project(dest_prj)
        src_mappings = ProjectMapping().load_from_project(src_prj)
        a_tbl: MappedTableTypeT
        for a_tbl in MAPPED_TABLES:
            mappings_for_dest_tbl = dest_mappings.by_table[a_tbl]
            mappings_for_src_tbl = src_mappings.by_table[a_tbl]
            # Compute the new mapping and eventual transformations to get there
            aug, remaps, errs = mappings_for_dest_tbl.augmented_with(
                mappings_for_src_tbl
            )
            ret.extend(errs)
            if len(remaps) > 0:
                self.remap_operations[a_tbl] = remaps
            # Load future mapping
            self.dest_augmented_mappings.by_table[a_tbl].load_from(aug)

        # Also check problems on consistency of unique orig_id
        src_samples, src_acquisitions = InBundle.fetch_existing_parents(
            self.ro_session, prj_id=self.src_prj_id
        )
        dest_samples, dest_acquisitions = InBundle.fetch_existing_parents(
            self.ro_session, prj_id=self.prj_id
        )

        def verif(container: str, src_entities: Dict, dest_entities: Dict) -> None:
            common_orig_ids = set(dest_entities.keys()).intersection(
                src_entities.keys()
            )
            if len(common_orig_ids) != 0:
                logger.info("Common %s orig_ids: %s", container, common_orig_ids)
            for common_orig_id in common_orig_ids:
                orm_diff = orm_equals(
                    dest_entities[common_orig_id], src_entities[common_orig_id]
                )
                if orm_diff:
                    msg = (
                        "Data conflict: %s record with orig_id '%s' is different in destination project: %s"
                        % (container, common_orig_id, str(orm_diff))
                    )
                    # TODO: Should be an error?
                    logger.warning(msg)

        verif(Sample.__tablename__, src_samples, dest_samples)
        verif(Acquisition.__tablename__, src_acquisitions, dest_acquisitions)
        return ret

    @staticmethod
    def fix_foreign_ids(session: Session, prj_id: int) -> None:
        """
        Fix in-place the given project foreign ID after a merge.
        Samples which don't match the project ID in their IDs should receive new ones.
        In OK Samples, Acquisitions which don't match the project ID in their IDs should receive new ones.
        In OK Acquisitions, Objects which don't match the project ID in their IDs should receive new ones.
        """
        # Note: only IDs are read, and ranges are used for the "outside project" test,
        # so that indexes are used. An expression on the IDs leads to a full scan of obj_head.
        # 1. Fix Samples
        sam_ids = (
            session.query(Sample.sampleid)
            .filter(Sample.projid == prj_id)
            .filter(
                or_(
                    Sample.sampleid < prj_id * SAM_PRJ_OFFSET,
                    Sample.sampleid >= (prj_id + 1) * SAM_PRJ_OFFSET,
                )
            )
            .all()
        )
        new_sam_id = Sample.get_next_pk(session, prj_id)
        sam_updates = []
        for (old_sam_id,) in sam_ids:
            sam_updates.append({"new": new_sam_id, "old": old_sam_id})
            new_sam_id += 1

        if sam_updates:
            # Update Sample itself and Acquisitions pointing to it
            sql = "UPDATE samples SET sampleid = :new WHERE sampleid = :old"
            for i in range(0, len(sam_updates), FIX_FOREIGN_CHUNK_SIZE):
                chunk = sam_updates[i : i + FIX_FOREIGN_CHUNK_SIZE]
                logger.info(
                    f"Renaming chunk of {len(chunk)} Samples: %s", str(chunk)[:100]
                )
                session.execute(text(sql), chunk)

        # 2. Fix Acquisitions
        acq_ids = (
            session.query(Acquisition.acquisid)
            .join(Sample)
            .filter(Sample.projid == prj_id)
            .filter(not_(Acquisition.acquisid.op("<@")(func.acq_in_prj(prj_id))))
            .all()
        )
        new_acq_id = Acquisition.get_next_pk(session, prj_id)
        acq_updates = []
        for (old_acq_id,) in acq_ids:
            acq_updates.append({"new": new_acq_id, "old": old_acq_id})
            new_acq_id += 1

        if acq_updates:
            # Update Acquisition itself, Process, Objects (via cascade) and ObjectFields (not a declared FK)
            for sql in [
                "UPDATE acquisitions SET acquisid = :new WHERE acquisid = :old",
                "UPDATE obj_field SET acquis_id = :new WHERE acquis_id = :old",
            ]:
                for i in range(0, len(acq_updates), FIX_FOREIGN_CHUNK_SIZE):
                    chunk = acq_updates[i : i + FIX_FOREIGN_CHUNK_SIZE]
                    logger.info(
                        f"Renaming chunk of {len(chunk)} Acquisitions: %s",
                        str(chunk)[:300],
                    )
                    session.execute(text(sql), chunk)

        # 3. Fix Objects
        obj_ids = (
            session.query(ObjectHeader.objid)
            .join(Acquisition)
            .join(Sample)
            .filter(Sample.projid == prj_id)
            .filter(not_(ObjectHeader.objid.op("<@")(func.obj_in_prj(prj_id))))
            .yield_per(SQL.DB_CHUNK_SIZE * 40)  # 1 column
        )
        new_obj_id = ObjectHeader.get_next_pk(session, prj_id)
        obj_updates = []
        for (old_obj_id,) in obj_ids:
            obj_updates.append({"new": new_obj_id, "old": old_obj_id})
            new_obj_id += 1

        if obj_updates:
            # Update ObjectHeader, ObjectFields, ObjectsClassifHisto, Prediction, PredictionHisto and Image (via cascade)
            sql = "UPDATE obj_head SET objid = :new WHERE objid = :old"
            for i in range(0, len(obj_updates), FIX_FOREIGN_CHUNK_SIZE):
                chunk = obj_updates[i : i + FIX_FOREIGN_CHUNK_SIZE]
                logger.info(
                    f"Renaming chunk of {len(chunk)} Objects: %s...", str(chunk)[:300]
                )
                session.execute(text(sql), chunk)

        session.expire_all()
        session.commit()

    def _do_merge(self, dest_prj: Project, src_prj: Project) -> None:
        """
        Real merge operation.
        """
        # Loop over involved tables and remap free columns
        for a_mapped_tbl in MAPPED_TABLES:
            remaps = self.remap_operations.get(a_mapped_tbl)
            # Do the remappings if any
            if remaps is not None:
                logger.info(
                    "Doing re-mapping in %s: %s", a_mapped_tbl.__tablename__, remaps
                )
                ProjectBO.remap(self.session, self.src_prj_id, a_mapped_tbl, remaps)

        # Collect orig_id
        src_samples, src_acquisitions = InBundle.fetch_existing_parents(
            self.ro_session, prj_id=self.src_prj_id
        )
        dest_samples, dest_acquisitions = InBundle.fetch_existing_parents(
            self.ro_session, prj_id=self.prj_id
        )

        # Compute needed projections in order to keep orig_id unicity
        common_samples = self.get_ids_for_common_orig_id(dest_samples, src_samples)
        common_acquisitions = self.get_ids_for_common_orig_id(
            dest_acquisitions, src_acquisitions
        )

        # Align foreign keys, to Project, Sample and Acquisition
        for a_fk_to_proj_tbl in [Sample, Acquisition, ObjectHeader, ObjectFields]:
            upd = update(a_fk_to_proj_tbl)
            if a_fk_to_proj_tbl == Sample:
                # Move (i.e. change project) samples which are 'new' from merged project,
                #    so take all of them from src project...
                upd = upd.filter(a_fk_to_proj_tbl.projid == self.src_prj_id)  # type: ignore
                # ...but not the ones with same orig_id, which will be merged below with Acquisition
                upd = upd.filter(Sample.sampleid != all_(list(common_samples.keys())))
                # And update the column
                upd = upd.values({"projid": self.prj_id})
            elif a_fk_to_proj_tbl == Acquisition:
                if len(common_samples) == 0:
                    # Nothing to do. There were only new samples, all of them moved to self.
                    continue
                # Acquisitions which were created, in source, under new samples, will 'follow'
                #    them during above move, thanks to the FK on acq_sample_id.
                # BUT some acquisitions were potentially created in source project, inside
                #    forked samples. They need to be attached to the dest (self) corresponding sample.
                # Build a CTE with values for the update
                smp_cte = values_cte(
                    "upd_smp",
                    ("src_id", "dst_id"),
                    [(k, v) for k, v in common_samples.items()],
                )
                smp_subqry = self.session.query(smp_cte.c.column2).filter(
                    smp_cte.c.column1 == Acquisition.acq_sample_id
                )
                upd = upd.values(
                    {
                        "acq_sample_id": func.coalesce(
                            smp_subqry.scalar_subquery(),
                            Acquisition.acq_sample_id,
                        )
                    }
                )
                upd = upd.filter(
                    Acquisition.acq_sample_id == any_(list(common_samples.keys()))
                )
                upd = upd.filter(
                    Acquisition.acquisid != all_(list(common_acquisitions.keys()))
                )
            elif a_fk_to_proj_tbl == ObjectHeader:
                if len(common_acquisitions) == 0:
                    # Nothing to do. There were only new acquisitions, all of them moved to self.
                    continue
                # Generated SQL looks like:
                # with upd_acq (src_id, dst_id) as (values (5,6), (7,8))
                # update obj_head
                #    set acquisid = coalesce((select dst_id from upd_acq where acquisid=src_id), acquisid)
                #  where acquisid in (select src_id from upd_acq)
                # Object must follow its acquisition
                acq_cte = values_cte(
                    "upd_acq",
                    ("src_id", "dst_id"),
                    [(k, v) for k, v in common_acquisitions.items()],
                )
                acq_subqry = self.session.query(acq_cte.c.column2).filter(
                    acq_cte.c.column1 == ObjectHeader.acquisid
                )
                upd = upd.values(
                    {
                        "acquisid": func.coalesce(
                            acq_subqry.scalar_subquery(), ObjectHeader.acquisid
                        )
                    }
                )
                upd = upd.filter(
                    ObjectHeader.acquisid == any_(list(common_acquisitions.keys()))
                )
            elif a_fk_to_proj_tbl == ObjectFields:
                if len(common_acquisitions) == 0:
                    # Nothing to do. There were only new acquisitions, all of them moved to self.
                    continue
                # Generated SQL looks like:
                # with upd_acq (src_id, dst_id) as (values (5,6), (7,8))
                # update obj_field
                #    set acquis_id = coalesce((select dst_id from upd_acq where acquisid=src_id), acquis_id)
                #  where acquis_id in (select src_id from upd_acq)
                # ObjectField must follow its acquisition
                acq_cte = values_cte(
                    "upd_acq",
                    ("src_id", "dst_id"),
                    [(k, v) for k, v in common_acquisitions.items()],
                )
                acq_subqry = self.session.query(acq_cte.c.column2).filter(
                    acq_cte.c.column1 == ObjectFields.acquis_id
                )
                upd = upd.values(
                    {
                        "acquis_id": func.coalesce(
                            acq_subqry.scalar_subquery(), ObjectFields.acquis_id
                        )
                    }
                )
                upd = upd.filter(
                    ObjectFields.acquis_id == any_(list(common_acquisitions.keys()))
                )
            upd_rowcount = self.session.execute(upd).rowcount  # type: ignore # case1
            table_name = a_fk_to_proj_tbl.__tablename__
            logger.info("Update in %s: %s rows", table_name, upd_rowcount)

        # Acquisition & twin Process have followed their enclosing Sample

        # Remove the parents which are duplicate from orig_id point of view.
        # They should be empty due to transfers above.
        for a_fk_to_proj_tbl in [Acquisition, Sample]:
            del_qry = delete(a_fk_to_proj_tbl)
            if a_fk_to_proj_tbl == Acquisition:
                # Remove conflicting acquisitions, they should be empty?
                del_qry = del_qry.filter(
                    Acquisition.acquisid == any_(list(common_acquisitions.keys()))
                )
            elif a_fk_to_proj_tbl == Sample:
                # Remove conflicting samples
                del_qry = del_qry.filter(
                    Sample.sampleid == any_(list(common_samples.keys()))
                )
            del_rowcount = self.session.execute(del_qry).rowcount  # type: ignore # case1
            table_name = a_fk_to_proj_tbl.__tablename__  # type: ignore # case7
            logger.info("Delete in %s: %s rows", table_name, del_rowcount)

        self.dest_augmented_mappings.write_to_project(dest_prj)

        ProjectPrivilegeBO.generous_merge_into(
            self.session, self.prj_id, self.src_prj_id
        )

        self.fix_foreign_ids(self.session, self.prj_id)

        # Completely erase the source project
        ProjectBO.delete(self.session, self.src_prj_id)

    @staticmethod
    def get_ids_for_common_orig_id(
        dst_orig_ids, src_orig_ids
    ) -> Dict[Union[SampleIDT, AcquisitionIDT], Union[SampleIDT, AcquisitionIDT]]:
        """
            Return a link between IDs for resolving colliding orig_id.
            E.g. sample 'moose2015_ge_leg2_026' is present in source with ID 15482
                and also in destination with ID 84678
            -> return {15482:84678}, to read 15482->84678
        :param a_parent_class: Sample/Acquisition
        :param dest_parents:
        :param src_parents:
        :return:
        """
        ret = {}
        common_orig_ids = set(dst_orig_ids.keys()).intersection(src_orig_ids.keys())
        for a_common_orig_id in common_orig_ids:
            src_orig_id = src_orig_ids[a_common_orig_id].pk()
            dst_orig_id = dst_orig_ids[a_common_orig_id].pk()
            ret[src_orig_id] = dst_orig_id
        return ret
