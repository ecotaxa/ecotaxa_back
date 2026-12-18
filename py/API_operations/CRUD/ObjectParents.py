# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
#
# The 3 (soon 2) entities under Project and grouping Objects
#
from typing import Optional, List, Sequence

from API_operations.helpers.Service import Service
from BO.Acquisition import (
    EnumeratedAcquisitionSet,
    AcquisitionBO,
    DescribedAcquisitionSet,
)
from BO.ColumnUpdate import ColUpdateList
from BO.Mappings import ProjectMapping
from BO.Process import EnumeratedProcessSet, ProcessBO
from BO.Rights import RightsBO, Action
from BO.Sample import (
    EnumeratedSampleSet,
    SampleBO,
    DescribedSampleSet,
    SampleTaxoStats,
    SampleMapPoint,
    SampleMapPoints,
)
from DB.Acquisition import Acquisition
from DB.Acquisition import AcquisitionIDT, AcquisitionIDListT
from DB.Process import ProcessIDT, ProcessIDListT
from DB.Project import ProjectIDT, ProjectIDListT
from DB.Sample import Sample
from DB.Sample import SampleIDT, SampleIDListT
from DB.User import UserIDT


class SamplesService(Service):
    """
    Basic CRUD operations on Sample.
        The creation is managed during import.
    """

    def query(
        self, current_user_id: Optional[UserIDT], sample_id: SampleIDT
    ) -> Optional[SampleBO]:
        ret = SampleBO(self.ro_session, sample_id)
        if not ret.exists():
            return None
        assert ret.sample is not None
        assert ret.sample.projid is not None  # TODO: Why need this?
        # Security check
        if current_user_id is None:
            project = RightsBO.anonymous_wants(
                self.ro_session, Action.READ, ret.sample.projid
            )
        else:
            _user, project = RightsBO.user_wants(
                self.session, current_user_id, Action.READ, ret.sample.projid
            )
        mappings = ProjectMapping().load_from_project(project)
        ret.map_free_columns(mappings.sample_mappings)
        setattr(ret, "objcount", ret.read_objcount())
        return ret

    def update_set(
        self,
        current_user_id: UserIDT,
        sample_ids: SampleIDListT,
        updates: ColUpdateList,
    ) -> int:
        # Get project IDs for the samples and verify rights
        sample_set = EnumeratedSampleSet(self.session, sample_ids)
        prj_ids = sample_set.get_projects_ids()
        # All should be in same project, so far
        assert len(prj_ids) == 1, "Too many or no projects for samples: %s" % sample_ids
        prj_id = prj_ids[0]
        _user, project = RightsBO.user_wants(
            self.session, current_user_id, Action.ADMINISTRATE, prj_id
        )
        assert project  # for mypy
        return sample_set.apply_on_all(project, updates)

    def search(
        self,
        current_user_id: Optional[UserIDT],
        project_ids: ProjectIDListT,
        orig_id_pattern: str,
    ) -> List[Sample]:
        # Security check, in a constant number of queries: a search can be over many projects
        # (e.g. global map). It is not an access to each project: recent projects are unchanged.
        if current_user_id is None:
            RightsBO.anonymous_wants_read_all(self.ro_session, project_ids)
        else:
            RightsBO.user_wants_read_all(self.session, current_user_id, project_ids)
        sample_set = DescribedSampleSet(self.ro_session, project_ids, orig_id_pattern)
        # mappings = ProjectMapping().load_from_project(project)
        # ret.map_free_columns(mappings.sample_mappings)
        return list(sample_set.list())

    def map_points(
        self,
        current_user_id: Optional[UserIDT],
        project_ids: ProjectIDListT,
        north: Optional[float],
        south: Optional[float],
        west: Optional[float],
        east: Optional[float],
        max_samples: int,
        cell_size: float,
        geographic_precision: float,
        own_ids: Sequence[int] = (),
        group: bool = False,
    ) -> List[SampleMapPoint]:
        # Same security check as search: many projects, constant number of queries, recent projects unchanged
        if current_user_id is None:
            RightsBO.anonymous_wants_read_all(self.ro_session, project_ids)
        else:
            RightsBO.user_wants_read_all(self.session, current_user_id, project_ids)
        points = SampleMapPoints(
            self.ro_session, project_ids, north, south, west, east, own_ids
        )
        return points.points(
            max_samples, cell_size, geographic_precision, group
        )

    def read_taxo_stats(
        self, current_user_id: Optional[UserIDT], sample_ids: SampleIDListT
    ) -> List[SampleTaxoStats]:
        # Get project IDs for the samples and verify rights
        sample_set = EnumeratedSampleSet(self.ro_session, sample_ids)
        project_ids = sample_set.get_projects_ids()
        # Security check
        if current_user_id is None:
            [
                RightsBO.anonymous_wants(self.ro_session, Action.READ, project_id)
                for project_id in project_ids
            ]
        else:
            # Stats are not an access to each project: keep recent projects
            [
                RightsBO.user_wants(
                    self.session,
                    current_user_id,
                    Action.READ,
                    project_id,
                    update_preference=False,
                )
                for project_id in project_ids
            ]
        return sample_set.read_taxo_stats()


class AcquisitionsService(Service):
    """
    Basic CRUD operations on Acquisition.
        The creation is managed during import.
    """

    def query(
        self, current_user_id: Optional[int], acquisition_id: AcquisitionIDT
    ) -> Optional[AcquisitionBO]:
        ret = AcquisitionBO(self.ro_session, acquisition_id)
        if not ret.exists():
            return None
        assert ret.acquis is not None
        # Security check
        if current_user_id is None:
            project = RightsBO.anonymous_wants(
                self.ro_session, Action.READ, ret.acquis.sample.projid
            )
        else:
            _user, project = RightsBO.user_wants(
                self.session, current_user_id, Action.READ, ret.acquis.sample.projid
            )
        mappings = ProjectMapping().load_from_project(project)
        ret.map_free_columns(mappings.acquisition_mappings)
        return ret

    def update_set(
        self,
        current_user_id: int,
        acquisition_ids: AcquisitionIDListT,
        updates: ColUpdateList,
    ) -> int:
        # Get project IDs for the acquisitions and verify rights
        acquisition_set = EnumeratedAcquisitionSet(self.session, acquisition_ids)
        prj_ids = acquisition_set.get_projects_ids()
        # All should be in same project, so far
        assert len(prj_ids) == 1, (
            "Too many or no projects for acquisitions: %s" % acquisition_ids
        )
        prj_id = prj_ids[0]
        _user, project = RightsBO.user_wants(
            self.session, current_user_id, Action.ADMINISTRATE, prj_id
        )
        assert project  # for mypy
        return acquisition_set.apply_on_all(project, updates)

    def search(
        self, current_user_id: Optional[UserIDT], project_id: ProjectIDT
    ) -> List[Acquisition]:
        # Security check
        if current_user_id is None:
            project = RightsBO.anonymous_wants(self.ro_session, Action.READ, project_id)
        else:
            _user, project = RightsBO.user_wants(
                self.session, current_user_id, Action.READ, project_id
            )
        acquisition_set = DescribedAcquisitionSet(self.ro_session, project_id)
        # mappings = ProjectMapping().load_from_project(project)
        # ret.map_free_columns(mappings.sample_mappings)
        return list(acquisition_set.list())


class ProcessesService(Service):
    """
    Basic CRUD operations on Process.
        The creation is managed during import.
    """

    def query(
        self, current_user_id: Optional[int], process_id: ProcessIDT
    ) -> Optional[ProcessBO]:
        ret = ProcessBO(self.session, process_id)
        if not ret.exists():
            return None
        assert ret.process is not None
        # Security check
        if current_user_id is None:
            project = RightsBO.anonymous_wants(
                self.ro_session, Action.READ, ret.process.acquisition.sample.projid
            )
        else:
            _user, project = RightsBO.user_wants(
                self.session,
                current_user_id,
                Action.READ,
                ret.process.acquisition.sample.projid,
            )
        mappings = ProjectMapping().load_from_project(project)
        ret.map_free_columns(mappings.process_mappings)
        return ret

    def update_set(
        self, current_user_id: int, process_ids: ProcessIDListT, updates: ColUpdateList
    ) -> int:
        # Get project IDs for the processes and verify rights
        process_set = EnumeratedProcessSet(self.session, process_ids)
        prj_ids = process_set.get_projects_ids()
        # All should be in same project, so far
        assert len(prj_ids) == 1, (
            "Too many or no projects for processes: %s" % process_ids
        )
        prj_id = prj_ids[0]
        _user, project = RightsBO.user_wants(
            self.session, current_user_id, Action.ADMINISTRATE, prj_id
        )
        assert project  # for mypy
        return process_set.apply_on_all(project, updates)
