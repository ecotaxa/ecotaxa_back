# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
import json
import typing
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import (
    List,
    Dict,
    Any,
    Iterable,
    Optional,
    Union,
    Tuple,
    cast,
    Final,
    TYPE_CHECKING,
)

from API_models.filters import ProjectFiltersDict
from BO.Classification import ClassifIDListT
from BO.Collection import MinimalCollectionBO
from BO.DataLicense import AccessLevelEnum
from BO.Mappings import (
    RemapOp,
    MappedTableTypeT,
    ProjectMapping,
    ProjectSetMapping,
)
from BO.ObjectSet import DescribedObjectBOSet
from BO.Prediction import DeepFeatures, PredictionCause
from BO.ProjectPrivilege import ProjectPrivilegeBO
from BO.ProjectVars import ProjectVar
from BO.SpaceTime import USED_FIELDS_FOR_SUNPOS, compute_sun_position
from BO.User import (
    MinimalUserBO,
    ContactUserBO,
    ContactUserListT,
    UserActivity,
    MinimalUserBOListT,
    UserActivityListT,
)
from DB.Acquisition import Acquisition
from DB.Collection import CollectionProject, Collection
from DB.Image import Image
from DB.Object import (
    VALIDATED_CLASSIF_QUAL,
    PREDICTED_CLASSIF_QUAL,
    DUBIOUS_CLASSIF_QUAL,
    ObjectsClassifHisto,
    ObjectHeader,
    ObjectFields,
)
from DB.Process import Process
from DB.Project import (
    ProjectIDT,
    ProjectIDListT,
    Project,
    ANNOTATE_STATUS,
    ANNOTATE_NO_PREDICTION,
    EXPLORE_ONLY,
)
from DB.ProjectPrivilege import ProjectPrivilege
from DB.ProjectVariables import KNOWN_PROJECT_VARS
from DB.Sample import Sample
from DB.User import Role, User, UserStatus, Organization
from DB.User import UserIDT, UserIDListT
from DB.helpers import Session, Result, SQL
from DB.helpers.Bean import Bean
from DB.helpers.Core import select
from DB.helpers.Direct import text
from DB.helpers.Hints import RECURS_HINT
from DB.helpers.ORM import (
    Delete,
    Query,
    any_,
    and_,
    selectinload,
    load_only,
    joinedload,
    minimal_table_of,
    func,
    column,
    Integer,
    values,
)
from DB.helpers.SQL import SelectClause
from helpers.DynamicLogs import get_logger
from helpers.FieldListType import FieldListType
from helpers.Timer import CodeTimer

if TYPE_CHECKING:
    # Avoid a circular import: API_models.crud itself imports from BO.Project.
    from API_models.crud import ProjectReq

logger = get_logger(__name__)

# Project & collection titles: no TAB anywhere, no leading/trailing space.
# Shared with clients via /constants, usable as-is as an HTML input pattern.
TITLE_REGEXP = r"^(?:[^\t ](?:[^\t]*[^\t ])?)?$"
TITLE_REGEXP_DESCRIPTION = "No tab, no leading or trailing space."

ChangeTypeT = Dict[int, Dict[str, int]]

RestrictedStatus: Final = {
    ANNOTATE_STATUS: 3,
    ANNOTATE_NO_PREDICTION: 2,
    EXPLORE_ONLY: 1,
}

FORMULAE_KEYS = tuple(KNOWN_PROJECT_VARS)

# Historical default formulae, not real user customizations, blanked out on read.
DEFAULT_FORMULAE: Final = {
    "total_water_volume/1000",
    "1/subsampling_coefficient",
    "4/3 * math.pi * (math.sqrt(area/math.pi)*pixel_size)**3",
    "4/3 * math.pi * (major_axis * pixel_size) * (minor_axis * pixel_size)**2",
    "4/3 * pi * (major_axis * pixel_size) * (minor_axis * pixel_size)^2",
}


class MappingColumnEnum(str, Enum):
    obj = "mappingobj"
    sample = "mappingsample"
    acq = "mappingacq"
    process = "mappingprocess"


@dataclass()
class ProjectTaxoStats:
    """
    Taxonomy statistics for a project.
    """

    projid: ProjectIDT
    used_taxa: ClassifIDListT
    nb_unclassified: int
    nb_validated: int
    nb_dubious: int
    nb_predicted: int


@dataclass()
class ProjectUserStats:
    """
    User statistics for a project.
    """

    projid: ProjectIDT
    annotators: MinimalUserBOListT
    activities: UserActivityListT


class FieldsList(object):
    @staticmethod
    def required() -> List[str]:
        return ["projid", "title", "access", "status"]

    @staticmethod
    def privileges() -> List[str]:
        return ["viewers", "annotators", "managers", "contact"]

    @staticmethod
    def mapping() -> List[str]:
        return [
            "obj_free_cols",
            "sample_free_cols",
            "acquisition_free_cols",
            "process_free_cols",
        ]

    @staticmethod
    def instrument() -> List[str]:
        return ["instrument", "instrument_url"]

    @staticmethod
    def classif() -> List[str]:
        return ["init_classif_list"]

    @staticmethod
    def counts() -> List[str]:
        return ["objcount", "pctvalidated", "pctclassified"]

    @staticmethod
    def public() -> List[str]:
        # The only fields returned to anonymous calls
        public: List[str] = (
            FieldsList.required() + FieldsList.instrument() + FieldsList.counts()
        )
        return public

    @staticmethod
    def project() -> List[str]:
        return [
            "status",
            "cnn_network_id",
            "cnn_image_position",
            "formulae",
            "rf_models_used",
            "classifsettings",
            "initclassiflist",
            "classiffieldlist",
            "popoverfieldlist",
            "comments",
        ]

    @staticmethod
    def info() -> List[str]:
        return [
            "instrument",
            "instrument_url",
            "comments",
        ]

    @staticmethod
    def fileloaded() -> List[str]:
        return ["fileloaded"]

    @staticmethod
    def summary() -> List[str]:
        summary: List[str] = FieldsList.required() + FieldsList.info()
        return summary

    @staticmethod
    def default() -> List[str]:
        default: List[str] = (
            FieldsList.required()
            + FieldsList.summary()
            + FieldsList.counts()
            + FieldsList.privileges()
        )
        return default

    @staticmethod
    def all() -> List[str]:
        all: List[str] = (
            FieldsList.required()
            + FieldsList.privileges()
            + FieldsList.instrument()
            + FieldsList.project()
            + FieldsList.counts()
            + FieldsList.mapping()
            + FieldsList.classif()
        )
        return all

    @staticmethod
    def order_field() -> List[str]:
        orderfield: List[str] = (
            FieldsList.required()
            + FieldsList.counts()
            + FieldsList.classif()
            + FieldsList.instrument()
            + [
                "comments",
                "rf_models_used",
                "cnn_network_id",
                "cnn_image_position",
                "formulae",
                "highest_right",
            ]
        )
        return orderfield

    @staticmethod
    def attributes() -> Dict[str, List[str]]:
        projectvars = [v for v in list(vars(Project)) if v[0:1] != "_"]
        projectvars.remove("formulae_old")
        # minimal fields
        projectbovars = [v for v in list(ProjectBO.__slots__) if v[0:1] != "_"]
        return dict({"project": projectvars, "projectbo": projectbovars})


# DB column needed to compute each derived (enriched) field
DERIVED_FIELDS_COLUMNS: Dict[str, str] = {
    "obj_free_cols": "mappingobj",
    "sample_free_cols": "mappingsample",
    "acquisition_free_cols": "mappingacq",
    "process_free_cols": "mappingprocess",
    "init_classif_list": "initclassiflist",
}

key_rights: Dict[str, str] = {
    "managers": ProjectPrivilegeBO.MANAGE,
    "annotators": ProjectPrivilegeBO.ANNOTATE,
    "viewers": ProjectPrivilegeBO.VIEW,
}


# noinspection SqlDialectInspection
class ProjectBO(object):
    """
    A Project business object. So far (but less and less...) mainly a container
    for static API_operations involving it.

    Only the requested `fields` are enriched (computed) onto the instance; any
    other (plain DB) field is served on demand by __getattr__ from the wrapped
    project. `_out_fields` records the requested list so the serializer can emit
    only those keys (see MyORJSONResponse.orjson_default).
    """

    __slots__ = [
        "_project",
        "_out_fields",
        "instrument",
        "instrument_url",
        "highest_right",
        "obj_free_cols",
        "sample_free_cols",
        "acquisition_free_cols",
        "process_free_cols",
        "init_classif_list",
        "contact",
        "viewers",
        "annotators",
        "managers",
    ]

    def __init__(self, project: Project, fields: Optional[List[str]] = None):
        self._project = project
        # Requested field list, used to narrow serialization. None means "all".
        if fields is None:
            fields = [FieldListType.all]
        self._out_fields: Optional[List[str]] = fields
        # Safe defaults for the _derived_ (non-DB-column) attributes, so that
        # serialization never fails whatever the requested fields. Plain DB columns
        # are NOT copied here: they are served on demand by __getattr__.
        self.instrument: Optional[str] = None
        self.instrument_url: Optional[str] = None
        # Involved members
        self.contact: Optional[ContactUserBO] = None
        self.viewers: ContactUserListT = []
        self.annotators: ContactUserListT = []
        self.managers: ContactUserListT = []
        self.highest_right = (
            ""  # This field depends on the user asking for the information
        )
        self.obj_free_cols: Dict[str, str] = {}
        self.sample_free_cols: Dict[str, str] = {}
        self.acquisition_free_cols: Dict[str, str] = {}
        self.process_free_cols: Dict[str, str] = {}
        self.init_classif_list: List[int] = []
        if fields is not None:
            self.base_enrich(fields, project)

    def base_enrich(self, listfields: List[str], project: Project) -> "ProjectBO":
        """
        Compute only the requested _derived_ fields (privileges, instrument,
        mappings, initial classification). Plain DB columns need no enrichment:
        they are read from the wrapped project through __getattr__.
        """
        wanted = set(listfields)
        priv_fields = list(wanted & set(FieldsList.privileges()))
        if priv_fields:
            self.privileges_enrich(project.privs_for_members, priv_fields)
        instr_fields = list(wanted & set(FieldsList.instrument()))
        if instr_fields:
            self.instrument_enrich(project, instr_fields)
        map_fields = list(wanted & set(FieldsList.mapping()))
        if map_fields:
            self.mapping_enrich(project, map_fields)
        classif_fields = list(wanted & set(FieldsList.classif()))
        if classif_fields:
            self.classif_enrich(project, classif_fields)
        return self

    def privileges_enrich(
        self, privs_for_members: Iterable[ProjectPrivilege], fields: List[str]
    ) -> None:
        # Involved members
        colprivs = {v: k for k, v in key_rights.items()}
        # Dispatch members by right
        by_right_fct: Dict[str, Any] = {
            "managers": [],
            "annotators": [],
            "viewers": [],
            "contact": None,
        }
        a_priv: ProjectPrivilege
        # noinspection PyTypeChecker
        for a_priv in privs_for_members:
            assert a_priv.privilege is not None
            if a_priv.user is None:  # TODO: There is a line with NULL somewhere in DB
                continue
            privname = colprivs[a_priv.privilege]
            is_contact = "C" == a_priv.extra
            # A user can be e.g. both a manager _and_ the contact: these are not exclusive.
            if privname not in fields and not (is_contact and "contact" in fields):
                continue
            if a_priv.user.status != UserStatus.active.value:
                continue
            priv_user = ContactUserBO(
                id=a_priv.user.id,
                name=a_priv.user.name,
                email=a_priv.user.email,
                orcid=a_priv.user.orcid,
                organisation=a_priv.user.organisation,
            )
            if privname in fields:
                by_right_fct[privname].append(priv_user)
            if is_contact and "contact" in fields:
                by_right_fct["contact"] = priv_user
        for privfield in fields:
            setattr(self, privfield, by_right_fct[privfield])

    def instrument_enrich(self, project, fields: List[str]) -> None:
        if "instrument" in fields:
            self.instrument = project.instrument.instrument_id
        if "instrument_url" in fields:
            self.instrument_url = project.instrument.bodc_url

    def mapping_enrich(self, project: Project, fields: List[str]) -> None:
        mappings = ProjectMapping()
        if "obj_free_cols" in fields:
            self.obj_free_cols = mappings.object_mappings.load_from_equal_list(
                project.mappingobj
            ).tsv_cols_to_real
        if "sample_free_cols" in fields:
            self.sample_free_cols = mappings.sample_mappings.load_from_equal_list(
                project.mappingsample
            ).tsv_cols_to_real
        if "acquisition_free_cols" in fields:
            self.acquisition_free_cols = (
                mappings.acquisition_mappings.load_from_equal_list(
                    project.mappingacq
                ).tsv_cols_to_real
            )
        if "process_free_cols" in fields:
            self.process_free_cols = mappings.process_mappings.load_from_equal_list(
                project.mappingprocess
            ).tsv_cols_to_real

    def classif_enrich(self, project: Project, fields: List[str]) -> None:
        if "init_classif_list" in fields:
            db_list = project.initclassiflist
            db_list = db_list if db_list else ""
            self.init_classif_list = [int(x) for x in db_list.split(",") if x.isdigit()]

    @staticmethod
    def build_attr(
        fields: List[Union[str, FieldListType]],
        attributes: List[str],
    ) -> List[str]:
        keepattr = FieldsList.required()
        # only visible attributes  ( exclude fields like fileloaded ...)
        attributes = list(set(attributes) & set(FieldsList.all()))
        if FieldListType.all in fields:
            keepattr.extend(FieldsList.all())
        else:
            for field in fields:
                if field == FieldListType.default:
                    keepattr.extend(FieldsList.default())
                elif field == FieldListType.summary:
                    keepattr.extend(FieldsList.summary())
                elif field in attributes:
                    keepattr.append(field)
                else:
                    logger.warning("Field %s not in ProjectBO attributes", field)
        return list(set(keepattr))

    def get_preset(self) -> ClassifIDListT:
        """
        Return the list of preset classification IDs.
        """
        if not self._project:
            return []
        init_list = self._project.initclassiflist
        if not init_list:
            return []
        return [int(cl_id) for cl_id in init_list.split(",")]

    @property
    def formulae(self) -> Optional[str]:
        """Serve the jsonb-stored formulae as a JSON string, for API back-compat."""
        stored = self._project.formulae
        return json.dumps(stored) if stored is not None else None

    def __getattr__(self, item):
        """Fallback for 'not found' field after the C getattr() call.
        If we did not enrich a Project field somehow then return it"""
        return getattr(self._project, item)

    def __delattr__(self, item):
        """Fallback for 'not found' field after the C delattr() call."""
        return delattr(self._project, item)

    def enrich(self) -> "ProjectBO":
        """
        Add all derived fields (mappings, classification list, members, instrument), same logic as ProjectBOSet
        """
        return self.base_enrich(FieldsList.all(), self._project)

    def update(
        self,
        session: Session,
        instrument: Optional[str],
        title: str,
        status: Optional[str],
        init_classif_list: List[int],
        classiffieldlist: Optional[str],
        popoverfieldlist: Optional[str],
        cnn_network_id: Optional[str],
        comments: Optional[str],
        contact: Any,
        managers: List[Any],
        annotators: List[Any],
        viewers: List[Any],
        access: Optional[str],
        formulae: Optional[str],
        user_id: UserIDT,
        cnn_image_position: Optional[int] = None,
    ):
        assert contact is not None, "A valid Contact is needed."
        proj_id = self._project.projid
        # strip title
        title = title.strip()
        assert instrument is not None, "Project update: A valid Instrument is needed."
        if (
            cnn_image_position is not None
            and cnn_image_position != self._project.cnn_image_position
        ):
            self.validate_cnn_image_position(session, cnn_image_position)
        # Field reflexes
        cnn_changed = False
        if cnn_network_id != self._project.cnn_network_id or (
            cnn_image_position or 1
        ) != (self._project.cnn_image_position or 1):
            cnn_changed = True
        # Fields update
        self._project.instrument_id = instrument
        self._project.title = title
        self._project.status = status
        # self._project.description = description
        self._project.classiffieldlist = classiffieldlist
        self._project.popoverfieldlist = popoverfieldlist
        self._project.cnn_network_id = cnn_network_id
        self._project.cnn_image_position = cnn_image_position
        self._project.comments = comments
        self._project.access = access if access is not None else AccessLevelEnum.OPEN
        self._project.formulae = json.loads(formulae) if formulae is not None else None
        # Inverse for extracted values
        self._project.initclassiflist = ",".join(
            [str(cl_id) for cl_id in init_classif_list]
        )
        # Inverse for users by privilege
        # Dispatch members by right
        # TODO: Nothing prevents or cares about redundant rights, such as adding same
        #     user as both Viewer and Annotator.
        by_right = {
            ProjectPrivilegeBO.MANAGE: managers,
            ProjectPrivilegeBO.ANNOTATE: annotators,
            ProjectPrivilegeBO.VIEW: viewers,
        }
        # Remove all to avoid tricky diffs
        session.query(ProjectPrivilege).filter(
            ProjectPrivilege.projid.__eq__(proj_id)
        ).delete()
        # Add all
        contact_used = False
        for a_right, a_user_list in by_right.items():
            for a_user in a_user_list:
                # Set flag for contact person
                extra = None
                if a_user.id == contact.id and a_right == ProjectPrivilegeBO.MANAGE:
                    extra = "C"
                    contact_used = True
                projectpriv = ProjectPrivilege()
                projectpriv.projid = proj_id
                projectpriv.member = a_user.id
                projectpriv.privilege = a_right
                projectpriv.extra = extra
                session.add(projectpriv)
        # Sanity check
        assert (
            contact_used
        ), "Could not set Contact, the designated user is not in Managers list."
        if cnn_changed:
            DeepFeatures.enqueue_prediction_to_generate(
                session, proj_id, user_id, cause=PredictionCause.CNN_SETUP_CHANGED
            )
        session.commit()

    def patch(
        self,
        session: Session,
        projectreq: "ProjectReq",
        modelfields: List[str],
        user_id: UserIDT,
    ) -> None:
        """
        Apply a partial update: only `modelfields` (the fields the client actually
        sent) are read off `projectreq` and applied to the wrapped project.
        """
        projid = self._project.projid
        cnn_changed = False
        for modelfield in modelfields:
            if modelfield == "instrument":
                assert (
                    projectreq.instrument is not None
                ), "Project patch: A valid Instrument is needed."
                self._project.instrument_id = projectreq.instrument.strip()
            elif modelfield == "title":
                assert (
                    projectreq.title is not None and projectreq.title.strip() != ""
                ), "A valid Title is needed."
                self._project.title = projectreq.title.strip()
            elif modelfield == "cnn_network_id":
                if projectreq.cnn_network_id != self._project.cnn_network_id:
                    cnn_changed = True
                self._project.cnn_network_id = projectreq.cnn_network_id
            elif modelfield == "cnn_image_position":
                if (
                    projectreq.cnn_image_position is not None
                    and projectreq.cnn_image_position
                    != self._project.cnn_image_position
                ):
                    self.validate_cnn_image_position(
                        session, projectreq.cnn_image_position
                    )
                if (projectreq.cnn_image_position or 1) != (
                    self._project.cnn_image_position or 1
                ):
                    cnn_changed = True
                self._project.cnn_image_position = projectreq.cnn_image_position
            elif modelfield == "access":
                self._project.access = projectreq.access
            elif modelfield == "formulae":
                formulae = projectreq.formulae
                self._project.formulae = (
                    json.loads(formulae) if formulae is not None else None
                )
            elif modelfield in FieldsList.project():
                setattr(self._project, modelfield, getattr(projectreq, modelfield))
            elif modelfield in FieldsList.privileges():
                # The contact can be relevant even when patching managers/annotators/
                # viewers (to tag their privilege row), so read it once upfront.
                contact = projectreq.contact
                if modelfield == "contact":
                    if contact is None:
                        logger.warning("contact is None. A valid Contact is needed.")
                    else:
                        usercontact = (
                            session.query(ProjectPrivilege)
                            .filter(
                                ProjectPrivilege.projid == projid,
                                ProjectPrivilege.member == contact.id,
                            )
                            .scalar()
                        )
                        if (
                            usercontact is not None
                            and usercontact.privilege == ProjectPrivilegeBO.MANAGE
                        ):
                            session.query(ProjectPrivilege).filter(
                                ProjectPrivilege.projid == projid,
                                ProjectPrivilege.member == contact.id,
                            ).update({"extra": "C"})
                else:
                    # Remove all to avoid tricky diffs by privilege
                    session.query(ProjectPrivilege).filter(
                        ProjectPrivilege.projid == projid,
                        ProjectPrivilege.privilege == key_rights[modelfield],
                    ).delete()
                    for a_user in getattr(projectreq, modelfield):
                        projectpriv = ProjectPrivilege()
                        projectpriv.projid = projid
                        projectpriv.member = a_user.id
                        projectpriv.privilege = key_rights[modelfield]
                        if contact is not None and contact.id == a_user.id:
                            if modelfield == "managers":
                                projectpriv.extra = "C"
                            else:
                                logger.warning(
                                    "Contact is not a manager. Contact not updated."
                                )
                        session.add(projectpriv)
        if cnn_changed:
            DeepFeatures.enqueue_prediction_to_generate(
                session, projid, user_id, cause=PredictionCause.CNN_SETUP_CHANGED
            )
        session.commit()

    def validate_cnn_image_position(
        self, session: Session, cnn_image_position: int
    ) -> None:
        """
        Ensure every object in the project has at least `cnn_image_position` images.
        """
        proj_id = self._project.projid
        non_compliant_subq = (
            select(ObjectHeader.objid)
            .join(Acquisition, Acquisition.acquisid == ObjectHeader.acquisid)
            .join(Sample, Sample.sampleid == Acquisition.acq_sample_id)
            .outerjoin(Image, Image.objid == ObjectHeader.objid)
            .where(
                ObjectHeader.objid.op("<@")(func.obj_in_prj(proj_id)),
                Acquisition.acquisid.op("<@")(func.acq_in_prj(proj_id)),
                Sample.projid == proj_id,
            )
            .group_by(ObjectHeader.objid)
            .having(func.count(Image.imgid) < cnn_image_position)
            .subquery()
        )
        non_compliant_count = session.execute(
            select(func.count()).select_from(non_compliant_subq)
        ).scalar_one()
        assert non_compliant_count == 0, (
            f"Cannot set cnn_image_position to {cnn_image_position}: "
            f"{non_compliant_count} object(s) have fewer than {cnn_image_position} image(s)."
        )

    def get_all_num_columns_values(self, session: Session):
        """
        Get all numerical free fields values for all objects in a project.
        """
        mappings = ProjectMapping().load_from_project(self._project)
        num_fields_cols = {
            col
            for col in mappings.object_mappings.tsv_cols_to_real.values()
            if col[0] == "n"
        }
        obj_fields_tbl = minimal_table_of(
            ObjectFields, num_fields_cols, exact_floats=True
        )
        qry = (
            select(Acquisition.acquisid, Acquisition.orig_id, obj_fields_tbl)
            .select_from(Project)
            .join(Project.all_samples)
            .join(Sample.all_acquisitions)
            .join(Acquisition.all_objects)
            .join(obj_fields_tbl, ObjectHeader.objid == obj_fields_tbl.c.objfid)
            .where(Project.projid == self._project.projid)
            .order_by(Acquisition.acquisid)
        )
        return session.execute(qry).all()

    @staticmethod
    def update_taxo_stats(session: Session, projid: int):
        sql = text(
            f"""
        SELECT 1 FROM projects WHERE projid = :prjid FOR NO KEY UPDATE;
         """
        )  # Prevent simultaneous updates from e.g. jobs without blocking child FK checks
        session.execute(sql, {"prjid": projid})
        sql = text(f"""
        DELETE FROM projects_taxo_stat pts
         WHERE pts.projid = :prjid;
         """)
        session.execute(sql, {"prjid": projid})
        sql = text(
            f"""
        INSERT INTO projects_taxo_stat(projid, id, nbr, nbr_v, nbr_d, nbr_p)
        SELECT {RECURS_HINT} sam.projid, COALESCE(obh.classif_id, -1) id, COUNT(*) nbr,
               COUNT(CASE WHEN obh.classif_qual = '"""
            + VALIDATED_CLASSIF_QUAL
            + """' THEN 1 END) nbr_v,
               COUNT(CASE WHEN obh.classif_qual = '"""
            + DUBIOUS_CLASSIF_QUAL
            + """' THEN 1 END) nbr_d,
               COUNT(CASE WHEN obh.classif_qual = '"""
            + PREDICTED_CLASSIF_QUAL
            + """' THEN 1 END) nbr_p
          FROM obj_head obh 
          JOIN acquisitions acq ON acq.acquisid = obh.acquisid
          JOIN samples sam ON sam.sampleid = acq.acq_sample_id AND sam.projid = :prjid
         WHERE obh.objid <@ obj_in_prj(:prjid)
        GROUP BY sam.projid, obh.classif_id;"""
        )
        session.execute(sql, {"prjid": projid})

    @staticmethod
    def update_stats(session: Session, projid: int):
        sql = text("""
        UPDATE projects
           SET objcount=tsp.nbr_sum,
               pctclassified=100.0*nbrclassified/tsp.nbr_sum,
               pctvalidated=100.0*nbrvalidated/tsp.nbr_sum
          FROM projects prj
          LEFT JOIN
             (SELECT projid, SUM(nbr) nbr_sum, SUM(CASE WHEN id>0 THEN nbr END) nbrclassified, SUM(nbr_v) nbrvalidated
                FROM projects_taxo_stat
               WHERE projid = :prjid
              GROUP BY projid) tsp ON prj.projid = tsp.projid
        WHERE projects.projid = :prjid
          AND prj.projid = :prjid""")
        session.execute(sql, {"prjid": projid})

    @staticmethod
    def read_taxo_stats(
        session: Session,
        prj_ids: ProjectIDListT,
        taxa_ids: Union[str, ClassifIDListT],
        filters: Optional[ProjectFiltersDict] = None,
        current_user_id: Optional[UserIDT] = None,
    ) -> List[ProjectTaxoStats]:
        if len(prj_ids) == 0:
            return []
        has_filters = filters is not None and any(filters.values())
        if not has_filters:
            sql = """
            SELECT pts.projid, ARRAY_AGG(pts.id) as used_taxa,
                   SUM(CASE WHEN pts.id = -1 THEN pts.nbr ELSE 0 END) as nb_unclassified,
                   SUM(pts.nbr_v) as nb_validated, SUM(pts.nbr_d) as nb_dubious, SUM(pts.nbr_p) as nb_predicted
              FROM projects_taxo_stat pts
             WHERE pts.projid = ANY(:ids)"""
            params: Dict[str, Any] = {"ids": prj_ids}
            if len(taxa_ids) > 0:
                if taxa_ids == "all":
                    pass
                else:
                    sql += " AND pts.id = ANY(:tids)"
                    params["tids"] = taxa_ids
            sql += """
            GROUP BY pts.projid"""
            if len(taxa_ids) > 0:
                sql += ", pts.id"
        else:
            assert filters is not None
            object_set = DescribedObjectBOSet(
                session, prj_ids, current_user_id, filters
            )
            select_clause = SelectClause()
            select_clause.add_expr("sam.projid", "projid")
            select_clause.add_expr(
                "ARRAY_AGG(DISTINCT COALESCE(obh.classif_id, -1))", "used_taxa"
            )
            select_clause.add_expr(
                "COUNT(*) FILTER (WHERE COALESCE(obh.classif_id, -1) = -1)",
                "nb_unclassified",
            )
            select_clause.add_expr(
                f"COUNT(*) FILTER (WHERE obh.classif_qual = '{VALIDATED_CLASSIF_QUAL}')",
                "nb_validated",
            )
            select_clause.add_expr(
                f"COUNT(*) FILTER (WHERE obh.classif_qual = '{DUBIOUS_CLASSIF_QUAL}')",
                "nb_dubious",
            )
            select_clause.add_expr(
                f"COUNT(*) FILTER (WHERE obh.classif_qual = '{PREDICTED_CLASSIF_QUAL}')",
                "nb_predicted",
            )
            from_, where, sql_params = object_set.get_sql(select_clause)
            params = dict(sql_params)
            if len(taxa_ids) > 0 and taxa_ids != "all":
                where.chain("COALESCE(obh.classif_id, -1) = ANY(:tids)").add_param(
                    "tids", taxa_ids
                )
                params.update(where.params)
            sql = (
                select_clause.get_sql()
                + " FROM "
                + from_.get_sql()
                + where.get_sql()
                + " GROUP BY sam.projid"
            )
            if len(taxa_ids) > 0:
                sql += ", COALESCE(obh.classif_id, -1)"
        res: Result = session.execute(text(sql), params)
        with CodeTimer("stats for %d projects:" % len(prj_ids), logger):
            ret = [ProjectTaxoStats(**rec) for rec in res.mappings()]
        for a_stat in ret:
            a_stat.used_taxa.sort()
        return ret

    @staticmethod
    def read_user_stats(
        session: Session, prj_ids: ProjectIDListT
    ) -> List[ProjectUserStats]:
        """
        Read the users (annotators) involved in each project.
        Also compute a summary of their activity. This can only be an estimate since, e.g.
        imported data contains exact same data as the one obtained from live actions.
        """
        # Activity count: Count 1 for present classification for a user per object.
        #  Of course, the classification date is the latest for the user.
        prjs_vals = values(column("projid", Integer), name="prjs").data(
            [(pid,) for pid in prj_ids]
        )
        pqry = session.query(
            Project.projid,
            User.id,
            User.name,
            func.count(ObjectHeader.objid),
            func.max(
                ObjectHeader.classif_date
            ),  # OK we filter manual action via user id below
        ).select_from(prjs_vals)
        pqry = pqry.join(Project, Project.projid == prjs_vals.c.projid)
        pqry = pqry.join(Sample).join(Acquisition).join(ObjectHeader)
        pqry = pqry.join(User, User.id == ObjectHeader.classif_who)
        pqry = pqry.filter(ObjectHeader.classif_who == User.id)
        pqry = pqry.group_by(prjs_vals.c.projid, Project.projid, User.id)
        pqry = pqry.order_by(prjs_vals.c.projid, User.name)
        pqry = pqry.where(
            ObjectHeader.objid.op("<@")(func.obj_in_prj(prjs_vals.c.projid))
        )
        ret = []
        user_activities: Dict[UserIDT, UserActivity] = {}
        user_activities_per_project = {}
        stats_per_project = {}
        with CodeTimer(
            "user present stats for %d projects, qry: %s:" % (len(prj_ids), str(pqry)),
            logger,
        ):
            last_prj: Optional[int] = None
            prj_stat = ProjectUserStats(0, [], [])
            for projid, user_id, user_name, cnt, last_date in pqry:
                if last_date is None:
                    continue
                last_date_str = last_date.replace(microsecond=0).isoformat()
                if projid != last_prj:
                    last_prj = projid
                    prj_stat = ProjectUserStats(projid, [], [])
                    ret.append(prj_stat)
                    user_activities = {}
                    # Store for second pass with history
                    stats_per_project[projid] = prj_stat
                    user_activities_per_project[projid] = user_activities
                prj_stat.annotators.append(MinimalUserBO(user_id, user_name))
                user_activity = UserActivity(user_id, cnt, last_date_str)
                prj_stat.activities.append(user_activity)
                # Store for second pass
                user_activities[user_id] = user_activity
        # Activity count update: Add 1 for each entry in history for each user.
        # The dates in history are ignored, except for users which do not appear in first resultset.
        hqry = session.query(
            prjs_vals.c.projid,
            User.id,
            User.name,
            func.count(ObjectsClassifHisto.objid),
            func.max(ObjectsClassifHisto.classif_date),
        ).select_from(prjs_vals)
        hqry = hqry.join(Project, Project.projid == prjs_vals.c.projid)
        hqry = hqry.join(Sample)
        hqry = hqry.join(Acquisition)
        hqry = hqry.join(ObjectHeader)
        hqry = hqry.join(ObjectsClassifHisto)
        hqry = hqry.join(User, User.id == ObjectsClassifHisto.classif_who)
        hqry = hqry.group_by(prjs_vals.c.projid, User.id)
        hqry = hqry.order_by(prjs_vals.c.projid, User.name)
        hqry = hqry.where(
            ObjectHeader.objid.op("<@")(func.obj_in_prj(prjs_vals.c.projid))
        )
        with CodeTimer(
            "user history stats for %d projects, qry: %s:" % (len(prj_ids), str(hqry)),
            logger,
        ):
            last_prj = None
            for projid, user_id, user_name, cnt, last_date in hqry:
                last_date_str = last_date.replace(microsecond=0).isoformat()
                if projid != last_prj:
                    last_prj = projid
                    # Just in case
                    if projid not in user_activities_per_project:
                        continue
                    # Get stored data for the project
                    user_activities = user_activities_per_project[projid]
                    prj_stat = stats_per_project[projid]
                already_there = user_activities.get(user_id)
                if already_there is not None:
                    # A user in both history and present classification
                    already_there.nb_actions += cnt
                else:
                    # A user _only_ in history
                    prj_stat.annotators.append(MinimalUserBO(user_id, user_name))
                    user_activity = UserActivity(user_id, cnt, last_date_str)
                    prj_stat.activities.append(user_activity)
                    user_activities[user_id] = user_activity
        return ret

    @staticmethod
    def projects_for_user(
        session: Session,
        user: User,
        for_managing: bool = False,
        not_granted: bool = False,
        title_filter: str = "",
        instrument_filter: str = "",
        filter_subset: bool = False,
        project_ids: str = "",
        order_field: Optional[str] = None,
        window_start: Optional[int] = 0,
        window_size: Optional[int] = 0,
    ) -> List[ProjectIDT]:
        """
        :param session:
        :param user: The user for which the list is needed.
        :param for_managing: If set, list the projects that the user can manage.
        :param not_granted: If set, list (only) the projects on which given user has no right, so user can
                                request access to them.
        :param title_filter: If set, filter out the projects with title not matching the required string,
                                or if set to a number, filter out the projects of which ID does not match.
        :param instrument_filter: If set, filter out the projects which do not have given instrument in at least
                                     one sample.
        :param filter_subset: If set, filter out any project of which title contains 'subset'.
        :return: The project IDs
        """
        sql_params: Dict[str, Any] = {"user_id": user.id}

        # Default query: all projects
        # noinspection SqlResolve
        sql = """SELECT prj.projid
                       FROM projects prj """
        if not_granted:
            if not user.has_role(Role.APP_ADMINISTRATOR):
                # Add the projects for which no entry is found in ProjectPrivilege
                sql_params.update({"private": AccessLevelEnum.PRIVATE.value})
                sql += """
                       LEFT JOIN projectspriv prp ON prj.projid = prp.projid AND prp.member = :user_id
                      WHERE prp.member is null
                        AND prj.access!= :private """
                if for_managing:
                    # No right so no possibility to manage
                    sql += " AND False "
            else:
                # Admin can see all, so nothing is not granted to Admin
                sql += " WHERE False "
        else:
            if not user.has_role(Role.APP_ADMINISTRATOR):
                # Not an admin, so restrict to projects which current user can work on, or view
                sql += """
                        JOIN projectspriv prp
                          ON prj.projid = prp.projid
                         AND prp.member = :user_id """
                if for_managing:
                    sql += (
                        """
                                 AND prp.privilege = '%s' """
                        % ProjectPrivilegeBO.MANAGE
                    )
            sql += " WHERE 1 = 1 "

        if title_filter != "":
            sql += """      AND ( prj.title ILIKE '%%'|| :title ||'%%'
                          OR TO_CHAR(prj.projid,'999999') LIKE '%%'|| :title ) """
            sql_params["title"] = title_filter

        if instrument_filter != "":
            sql += """
                     AND prj.instrument_id ILIKE '%%'|| :instrum ||'%%' """
            sql_params["instrum"] = instrument_filter

        if filter_subset:
            sql += """
                     AND NOT prj.title ILIKE '%%subset%%'  """
        if project_ids != "":
            sql_params.update(
                {"pids": [int(p.strip()) for p in project_ids.split(",")]}
            )
            sql += """ AND prj.projid = ANY(:pids) """
        if order_field in FieldsList.order_field():
            if order_field == "instrument":
                order_field = "instrument_id"
            # Only sort in SQL on genuine columns, so a derived/computed field
            # (e.g. highest_right) safely falls back to Python-side sorting
            # instead of erroring out with "column does not exist".
            if order_field in Project.__table__.columns:
                sql += """ ORDER BY %s """ % order_field

        if window_start != 0:
            sql += """ offset  :window_start """
            sql_params["window_start"] = window_start
        if window_size != 0:
            sql += """limit :window_size """
            sql_params["window_size"] = window_size

        with CodeTimer("Projects.projects_for_user query (ids):", logger):
            res: Result = session.execute(
                text(sql).execution_options(
                    stream_results=True,
                    max_row_buffer=SQL.DB_CHUNK_SIZE * 40,  # 1 column
                ),
                sql_params,
            )
            # single-element tuple :( DBAPI
            ret = [an_id for an_id, in res]
        return ret

    @staticmethod
    def list_public_projects(
        session: Session,
        access_levels: List[str],
        title_filter: str = "",
        project_ids: str = "",
        order_field: Optional[str] = None,
        window_start: Optional[int] = 0,
        window_size: Optional[int] = 0,
    ) -> List[ProjectIDT]:
        """
        :param session:
        :param access_levels: The access levels to list, decided by the caller
                              (AccessControl.levels_for_anyone).
        :param title_filter: If set, filter out the projects with title not matching the required string.
        :return: The project IDs
        """
        qry = session.query(Project.projid)
        qry = qry.filter(Project.access.in_(access_levels))
        if title_filter != "":
            qry = qry.filter(Project.title.ilike("%" + title_filter + "%"))
        if project_ids != "":
            # ints, as for a logged-in caller (projects_for_user): projid is an integer column
            pids = [int(p.strip()) for p in project_ids.split(",")]
            qry = qry.filter(Project.projid.in_(pids))
        if order_field:
            # Only sort in SQL on genuine columns, so an unsupported/derived
            # field (e.g. a computed one) safely falls back to Python-side
            # sorting instead of erroring out.
            sort_col = "instrument_id" if order_field == "instrument" else order_field
            if sort_col in Project.__table__.columns:
                qry = qry.order_by(getattr(Project, sort_col))
        if window_start:
            qry = qry.offset(window_start)
        if window_size:
            qry = qry.limit(window_size)
        ret = [an_id for an_id, in qry]
        return ret

    @staticmethod
    def in_collections(session: Session, projid: int) -> List[MinimalCollectionBO]:
        """
        :param session:
        :param projid:
        :return: The collection the project belongs to.
        """
        qry = (
            session.query(
                Collection.id,
                Collection.external_id,
                Collection.title,
                Collection.short_title,
                Collection.provider_user_id,
                Collection.contact_user_id,
            )
            .join(CollectionProject)
            .where(CollectionProject.project_id == projid)
        )
        ret = []
        for r in qry:
            qry_proj = session.query(CollectionProject.project_id).where(
                CollectionProject.collection_id == r.id
            )
            project_ids = [p.project_id for p in qry_proj]

            ret.append(
                MinimalCollectionBO(
                    id=r.id,
                    external_id=r.external_id or None,
                    title=r.title,
                    short_title=r.short_title or None,
                    provider_user=r.provider_user_id or None,
                    contact_user=r.contact_user_id or None,
                    project_ids=project_ids,
                )
            )
        return ret

    @classmethod
    def get_bounding_geo(
        cls, session: Session, project_ids: ProjectIDListT
    ) -> Iterable[float]:
        sql = (
            f"SELECT {RECURS_HINT} min(obh.latitude), max(obh.latitude), min(obh.longitude), max(obh.longitude)"
            "  FROM obj_head obh "
            "  JOIN acquisitions acq ON obh.acquisid = acq.acquisid "
            "  JOIN samples sam ON acq.acq_sample_id = sam.sampleid "
            " WHERE sam.projid = ANY(:prj)"
        )
        res: Result = session.execute(text(sql), {"prj": project_ids})
        vals = res.first()
        assert vals
        return [a_val for a_val in vals]

    @classmethod
    def get_date_range(
        cls, session: Session, project_ids: ProjectIDListT
    ) -> Iterable[datetime]:
        sql = (
            f"SELECT {RECURS_HINT} min(obh.objdate), max(obh.objdate)"
            "  FROM obj_head obh "
            "  JOIN acquisitions acq ON obh.acquisid = acq.acquisid "
            "  JOIN samples sam ON acq.acq_sample_id = sam.sampleid "
            " WHERE sam.projid = ANY(:prj)"
        )
        res: Result = session.execute(text(sql), {"prj": project_ids})
        vals = res.first()
        assert vals
        return [a_val for a_val in vals]

    @staticmethod
    def do_after_load(session: Session, prj_id: int) -> None:
        """
        After loading of data, update various cross counts.
        """
        # Ensure the ORM has no shadow copy before going to plain SQL
        session.expunge_all()
        Sample.propagate_geo(session, prj_id)
        ProjectBO.update_taxo_stats(session, prj_id)
        # Stats depend on taxo stats
        ProjectBO.update_stats(session, prj_id)

    @classmethod
    def delete_object_parents(cls, session: Session, prj_id: int) -> List[int]:
        """
        Remove object parents, also project children entities, in the project.
        """
        # The EcoTaxa samples which are going to disappear.
        soon_deleted_samples: Query[Any] = Query(Sample.sampleid).filter(
            Sample.projid == prj_id
        )

        ret: List = []
        del_acquis_qry: Delete = Acquisition.__table__.delete().where(
            Acquisition.acq_sample_id.in_(soon_deleted_samples)
        )
        logger.info("Del acquisitions :%s", str(del_acquis_qry))
        gone_acqs = session.execute(del_acquis_qry).rowcount  # type: ignore  # case1
        ret.append(gone_acqs)
        logger.info("%d rows deleted", gone_acqs)

        del_sample_qry: Delete = Sample.__table__.delete().where(
            Sample.sampleid.in_(soon_deleted_samples)
        )
        logger.info("Del samples :%s", str(del_sample_qry))
        gone_sams = session.execute(del_sample_qry).rowcount  # type: ignore  # case1
        ret.append(gone_sams)
        logger.info("%d rows deleted", gone_sams)

        ret.append(gone_acqs)
        session.commit()
        return ret

    @staticmethod
    def delete(session: Session, prj_id: int) -> None:
        """
        Completely remove the project. It is assumed that contained objects have been removed.
        """
        # TODO: Remove from user preferences
        # Remove project
        session.query(Project).filter(Project.projid == prj_id).delete()
        # Remove privileges
        # TODO: Should be in a relationship rule already. To check using DB trace when moving to SQLAlchemy v2
        session.query(ProjectPrivilege).filter(
            ProjectPrivilege.projid == prj_id
        ).delete()

    @staticmethod
    def remap(
        session: Session, prj_id: int, table: MappedTableTypeT, remaps: List[RemapOp]
    ) -> None:
        """
        Apply remapping operations onto the given table for given project.
        """
        # Do the remapping, including blanking of unused columns
        values = {
            a_remap.to: text(a_remap.frm) if a_remap.frm is not None else a_remap.frm
            for a_remap in remaps
        }
        qry: Query[Any] = session.query(table)
        samples_4_prj: Query[Any]
        acqs_4_samples: Query[Any]
        if table == Sample:
            qry = qry.filter(Sample.projid == prj_id)
        elif table == Acquisition:
            samples_4_prj = Query(Sample.sampleid).filter(Sample.projid == prj_id)
            qry = qry.filter(Acquisition.acq_sample_id.in_(samples_4_prj))
        elif table == Process:
            samples_4_prj = Query(Sample.sampleid).filter(Sample.projid == prj_id)
            acqs_4_samples = Query(Acquisition.acquisid).filter(
                Acquisition.acq_sample_id.in_(samples_4_prj)
            )
            qry = qry.filter(Process.processid.in_(acqs_4_samples))
        elif table == ObjectFields:
            samples_4_prj = Query(Sample.sampleid).filter(Sample.projid.__eq__(prj_id))
            acqs_4_samples = Query(Acquisition.acquisid).filter(
                Acquisition.acq_sample_id.in_(samples_4_prj)
            )
            objs_for_acqs: Query[Any] = Query(ObjectHeader.objid).filter(
                ObjectHeader.acquisid.in_(acqs_4_samples)
            )
            qry = qry.filter(ObjectFields.objfid.in_(objs_for_acqs))
        rowcount = qry.update(values=values, synchronize_session=False)

        logger.info("Remap query for %s: %s -> %d", table.__tablename__, qry, rowcount)

    @classmethod
    def get_all_object_ids(
        cls, session: Session, prj_id: int
    ) -> List[int]:  # TODO: Problem with recursive import -> ObjectIDListT:
        """
        Return the full list of objects IDs inside a project.
        TODO: Maybe better in ObjectBO
        """
        qry = session.query(ObjectHeader.objid)
        qry = qry.join(Acquisition, Acquisition.acquisid == ObjectHeader.acquisid)
        qry = qry.join(
            Sample,
            and_(Sample.sampleid == Acquisition.acq_sample_id, Sample.projid == prj_id),
        )
        qry = qry.yield_per(SQL.DB_CHUNK_SIZE * 40)  # 1 column
        return [an_id for an_id, in qry]

    @classmethod
    def incremental_update_taxo_stats(
        cls, session: Session, prj_id: int, collated_changes: ChangeTypeT
    ) -> None:
        """
        Do not recompute the full stats for a project (which can be long).
        Instead, apply deltas because in this context we know them.
        TODO: All SQL to SQLAlchemy form
        """
        needed_ids = sorted(collated_changes.keys())
        # Lock project first (same order as update_taxo_stats) to prevent deadlocks
        # and serialize with full stats recomputations
        prj_sql = """SELECT 1
                       FROM projects
                      WHERE projid = :prjid
                     FOR NO KEY UPDATE"""
        session.execute(text(prj_sql), {"prjid": prj_id})
        # Lock taxo lines to prevent re-entering, during validation it's often a handful of them.
        pts_sql = """SELECT id
                       FROM taxonomy
                      WHERE id = ANY(:ids)
                      ORDER BY id
                     FOR NO KEY UPDATE
        """
        session.execute(text(pts_sql), {"ids": needed_ids})
        # Lock the rows we are going to update, including -1 for unclassified
        pts_sql = """SELECT id, nbr
                       FROM projects_taxo_stat
                      WHERE projid = :prj
                        AND id = ANY(:ids)
                      ORDER BY id
                     FOR NO KEY UPDATE"""
        res = session.execute(text(pts_sql), {"prj": prj_id, "ids": needed_ids})
        ids_in_db = {classif_id: nbr for (classif_id, nbr) in res}
        ids_not_in_db = set(needed_ids).difference(ids_in_db.keys())
        if len(ids_not_in_db) > 0:
            # Insert rows for missing IDs
            # TODO: We can't lock what does not exists, so it can fail here.
            pts_ins = (
                """INSERT INTO projects_taxo_stat(projid, id, nbr, nbr_v, nbr_d, nbr_p)
                                 SELECT :prjid, COALESCE(obh.classif_id, -1), COUNT(*) nbr,
                                        COUNT(CASE WHEN obh.classif_qual = '"""
                + VALIDATED_CLASSIF_QUAL
                + """' THEN 1 END) nbr_v,
                                COUNT(CASE WHEN obh.classif_qual = '"""
                + DUBIOUS_CLASSIF_QUAL
                + """' THEN 1 END) nbr_d,
                                COUNT(CASE WHEN obh.classif_qual = '"""
                + PREDICTED_CLASSIF_QUAL
                + """' THEN 1 END) nbr_p
                           FROM %s obh
                           JOIN acquisitions acq ON acq.acquisid = obh.acquisid
                           JOIN samples sam ON sam.sampleid = acq.acq_sample_id AND sam.projid = :prjid
                          WHERE obh.objid <@ obj_in_prj(:prjid)
                            AND COALESCE(obh.classif_id, -1) = ANY(:ids)
                       GROUP BY obh.classif_id""" % ObjectHeader.__tablename__
            )
            session.execute(
                text(pts_ins), {"prjid": prj_id, "ids": list(ids_not_in_db)}
            )
        # Apply delta
        for classif_id, chg in collated_changes.items():
            if classif_id in ids_not_in_db:
                # The line was created just above, with OK values
                continue
            if ids_in_db[classif_id] + chg["n"] == 0:
                # The delta means 0 for this taxon in this project, delete the line
                sqlparam = {"prj": prj_id, "cid": classif_id}
                ts_sql = """DELETE FROM projects_taxo_stat
                             WHERE projid = :prj AND id = :cid"""
            else:
                # General case
                sqlparam = {
                    "prj": prj_id,
                    "cid": classif_id,
                    "nul": chg["n"],
                    "val": chg[VALIDATED_CLASSIF_QUAL],
                    "dub": chg[DUBIOUS_CLASSIF_QUAL],
                    "prd": chg[PREDICTED_CLASSIF_QUAL],
                }
                ts_sql = """UPDATE projects_taxo_stat
                               SET nbr=nbr+:nul, nbr_v=nbr_v+:val, nbr_d=nbr_d+:dub, nbr_p=nbr_p+:prd
                             WHERE projid = :prj AND id = :cid"""
            session.execute(text(ts_sql), sqlparam)

    @classmethod
    def recompute_sunpos(cls, session: Session, prj_id: ProjectIDT) -> int:
        """
        Recompute sun position for all objects.
        :return the number of objects with sun position changed
        """
        used_fields: List[str] = sorted(USED_FIELDS_FOR_SUNPOS)
        qry_cols = [ObjectHeader.objid, ObjectHeader.sunpos] + [
            getattr(ObjectHeader, fld) for fld in used_fields
        ]
        qry = session.query(*qry_cols)
        qry = qry.join(Acquisition, Acquisition.acquisid == ObjectHeader.acquisid)
        qry = qry.join(
            Sample,
            and_(Sample.sampleid == Acquisition.acq_sample_id, Sample.projid == prj_id),
        )
        # qry = qry.yield_per(SQL.DB_CHUNK_SIZE) # Cannot use cursor and commit every chunk
        ret = 0
        cache: Dict[typing.Tuple[Any], str] = {}
        for a_line in qry:
            objid, sunpos, *vals = a_line
            # A bit of caching
            vals = tuple(vals)
            if vals in cache:
                new_pos = cache[vals]
            else:
                vals_dict = {fld: val for fld, val in zip(used_fields, vals)}
                new_pos = compute_sun_position(Bean(vals_dict))
                cache[vals] = new_pos
            if new_pos != sunpos:
                obj = session.get(ObjectHeader, objid)
                assert obj is not None
                obj.sunpos = new_pos
                ret += 1
                if ret % 1000 == 0:
                    # Don't let a too big transaction grow
                    session.commit()
        session.commit()
        return ret

    @staticmethod
    def formulae_validator(formulae: Optional[str]):
        errors = []
        if formulae is None or formulae.strip() == "None":
            return None
        else:
            try:
                _val = json.loads(formulae)
            except json.JSONDecodeError as e:
                raise AssertionError(
                    "Invalid formulae: not a valid JSON string ({})".format(str(e))
                )
            assert isinstance(
                _val, dict
            ), "Invalid formulae: expected a JSON object, got {}".format(
                type(_val).__name__
            )
            if _val and all(
                its_def is None or (isinstance(its_def, str) and its_def.strip() == "")
                for its_def in _val.values()
            ):
                return None
            for a_var, its_def in _val.items():
                if its_def is None:
                    continue
                assert isinstance(
                    its_def, str
                ), "Invalid project variable value for '{}': expected a string, got {}".format(
                    a_var, type(its_def).__name__
                )
                if its_def.strip() == "":
                    continue
                assert (
                    a_var in KNOWN_PROJECT_VARS
                ), "Invalid project variable key: {}".format(a_var)
                try:
                    _ = ProjectVar.from_project(a_var, its_def)
                except TypeError as e:
                    errors.append("Error {} in formula '{}': ".format(str(e), its_def))
        assert len(errors) == 0, json.dumps(errors)
        return formulae


class ProjectBOSet(object):
    """
    Many projects...
    """

    def __init__(
        self,
        session: Session,
        prj_ids: ProjectIDListT,
        public: bool = False,
        fields: Optional[str] = FieldListType.all,
    ):
        listfields: List[Union[str, FieldListType]] = [FieldListType.all]
        if fields is not None:
            listfields = fields.split(",")
        # Query the project and ORM-load neighbours as well, as they will be needed in enrich()
        attributes = FieldsList.attributes()
        allattributes: List[str] = []
        for key, value in attributes.items():
            allattributes.extend(value)
        wanted_fields = ProjectBO.build_attr(listfields, allattributes)
        if public:
            # Anonymous access: restrict (intersection) to the public fields, never members
            wanted_fields = list(set(wanted_fields) & set(FieldsList.public()))
        needs_privileges = bool(set(wanted_fields) & set(FieldsList.privileges()))
        needs_instrument = bool(set(wanted_fields) & set(FieldsList.instrument()))
        # keep only project DB object
        projectfields = list(set(wanted_fields) & set(attributes["project"]))
        if "instrument" in projectfields:
            projectfields.remove("instrument")
            projectfields.extend(["instrument_id"])
        # derived fields computed from DB columns of other names, which load_only would defer
        for fld in wanted_fields:
            if fld in DERIVED_FIELDS_COLUMNS:
                projectfields.append(DERIVED_FIELDS_COLUMNS[fld])
        selectfields = [getattr(Project, fld) for fld in projectfields]
        options = []
        if selectfields:
            options.append(load_only(*selectfields))
        if needs_privileges:
            # Save a bit of time by joining privileges & users in a single query
            # Con: More data is returned as users in several projects are returned several times
            options.append(
                selectinload(Project.privs_for_members)
                .load_only(
                    ProjectPrivilege.privilege,
                    ProjectPrivilege.extra,
                )
                .joinedload(ProjectPrivilege.user)
                .load_only(
                    User.id,
                    User.name,
                    User.email,
                    User.status,
                    User.orcid,
                    User.organization_id,
                )
                .joinedload(User.organization)
                .load_only(Organization.name)
            )
        if needs_instrument:
            options.append(joinedload(Project.instrument))
        qry = select(Project).options(*options)
        qry = qry.filter(Project.projid == any_(prj_ids))
        self.projects: List[ProjectBO] = []
        # De duplicate
        projs = []
        if not public and FieldListType.all in listfields:
            wanted_fields.append("highest_right")
        with CodeTimer("%s BO projects query:" % len(prj_ids), logger):
            for (a_proj,) in session.execute(qry):
                projs.append(a_proj)
            # Force the same order as parameter, as we need the 'first' occurrence somewhere
            id_to_position = {id_proj: index for index, id_proj in enumerate(prj_ids)}
            projs.sort(key=lambda p: id_to_position.get(p.projid, float("inf")))
        # Build BOs and enrich
        with CodeTimer("%s BO projects init:" % len(projs), logger):
            self.projects = [ProjectBO(proj, wanted_fields) for proj in projs]

    def as_list(self) -> List[ProjectBO]:
        return self.projects

    @staticmethod
    def get_one(session: Session, prj_ids: ProjectIDT) -> Optional[ProjectBO]:
        """
        Get a single BO per its id
        """
        mini_set = ProjectBOSet(session, [prj_ids])
        if len(mini_set.projects) > 0:
            return mini_set.projects[0]
        else:
            return None


class CollectionProjectBOSet(ProjectBOSet):
    """
    Operations on the collection projects .
    """

    def __init__(
        self,
        session: Session,
        prj_ids: ProjectIDListT,
        public: bool = False,
        # *all: aggregation reads classif, cnn network and mapping columns, not in *default
        fields: Optional[str] = FieldListType.all,
    ):
        super().__init__(session=session, prj_ids=prj_ids, public=public, fields=fields)

    def get_access_from_projects(self) -> Tuple[AccessLevelEnum, ProjectIDListT]:
        """
        return list of projects id validating the restricted_access.
        """
        noaccesses: ProjectIDListT = []
        # "0" PRIVATE < "1" PUBLIC < "2" OPEN, so the most restricted is the min
        restricted_access = min(
            [cast(AccessLevelEnum, project.access) for project in self.projects]
        )
        for project in self.projects:
            if project.access > restricted_access:
                noaccesses.append(project.projid)
        return restricted_access, noaccesses

    def get_status_from_projects(self) -> Tuple[str, ProjectIDListT]:
        """
        return list of projects id validating the restricted_access.
        """
        nostatus: ProjectIDListT = []
        restricted_status = min(
            [RestrictedStatus[project.status] for project in self.projects]
        )
        status = ""
        for project in self.projects:
            if RestrictedStatus[project.status] > restricted_status:
                nostatus.append(project.projid)
            elif status == "" and RestrictedStatus[project.status] == restricted_status:
                status = project.status
        return status, nostatus

    def get_annotators_from_histo(
        self, session, status: Optional[int] = None
    ) -> List[User]:
        project_ids: ProjectIDListT = [project.projid for project in self.projects]
        stats = ProjectBO.read_user_stats(session, project_ids)
        ids: UserIDListT = []
        for stat in stats:
            ids += [annotator.id for annotator in stat.annotators]
        qry = session.query(User).filter(User.id == any_(ids))
        if status is not None:
            qry = qry.filter(User.status == status)
        users: List[User] = []
        with CodeTimer("%s BO users query:" % len(ids), logger):
            for u in qry:
                # usr = ContactUserBO(
                #    u.id, u.email, u.name, u.orcid or "None", u.organisation
                # )
                users.append(u)

        return users

    def get_initclassiflist_from_projects(
        self,
    ) -> str:
        """
        Read aggregated Initial list of categories for these projects.
        """
        ret: List = []
        sep: str = ","
        for project in self.projects:
            initclassif = project.initclassiflist
            if initclassif is not None:
                ret = ret + initclassif.split(sep)
        ret = list(set(ret))
        return sep.join(ret)

    def get_privileges_from_projects(
        self,
    ) -> Dict[str, ContactUserListT]:
        """
        Read common privileges for these projects.
        """
        keys = {v: k for k, v in key_rights.items()}
        projects = self.projects
        privileges: Dict[str, List[ContactUserBO]] = {}
        # Set common privileges for users in all projects.
        # Intersect/dedup by user id rather than by whole-object equality:
        # ContactUserBO is a plain mutable dataclass, so hashing/comparing it
        # by value is fragile (and requires it to stay hashable just for this).
        for key, value in keys.items():
            per_project_lists = [getattr(project, value) for project in projects]
            common_ids = set.intersection(
                *[{u.id for u in a_list} for a_list in per_project_lists]
            )
            seen_ids: set = set()
            deduped = []
            for a_list in per_project_lists:
                for u in a_list:
                    if u.id in common_ids and u.id not in seen_ids:
                        seen_ids.add(u.id)
                        deduped.append(u)
            privileges[value] = deduped
        # aggregate and remove anomalies from projects
        for u in privileges[keys[ProjectPrivilegeBO.VIEW]]:
            for k in [
                keys[ProjectPrivilegeBO.ANNOTATE],
                keys[ProjectPrivilegeBO.MANAGE],
            ]:
                if u in privileges[k]:
                    privileges[k].remove(u)
        for u in privileges[keys[ProjectPrivilegeBO.ANNOTATE]]:
            if u in privileges[keys[ProjectPrivilegeBO.MANAGE]]:
                privileges[keys[ProjectPrivilegeBO.MANAGE]].remove(u)
        return privileges

    def get_classiffieldlist_from_projects(
        self,
    ) -> str:
        """
        Read aggregated Fields available on sort & displayed field of Manual classif screen for these projects.
        """
        obj: Dict = {}
        ret: List = []
        linesep = "\n"
        projects = self.projects
        for project in projects:
            if project.classiffieldlist is None:
                fields = []
            else:
                fields = project.classiffieldlist.split(linesep)
            for field in fields:
                arrfield = field.split("=")
                key = arrfield[0].strip()
                if len(arrfield) == 2 and key != "" and key not in obj.keys():
                    # for same var name add only the first
                    obj[key] = arrfield[1].strip()
        for k, v in obj.items():
            ret.append(k + "=" + v)

        return linesep.join(ret)

    def get_mapping_from_projects(self) -> Dict[str, Dict[str, str]]:
        """
        Read common freecols for these projects. return List of common free cols names .
        """
        projects = [project._project for project in self.projects]
        mappings: ProjectSetMapping = ProjectSetMapping().load_from_projects(projects)
        dictmap = mappings.as_dict()
        return dictmap

    def get_common_attr_from_projects(
        self,
        column: str,
    ) -> Tuple[Optional[str], ProjectIDListT]:
        """
        Read common attribute for these projects. return None, projerr as soon as one project has a different one or value if all are equal.
        """
        values = [
            (project.projid, getattr(project, column, None))
            for project in self.projects
        ]
        commonvalue = None
        projerr: ProjectIDListT = []
        for i, value in enumerate(values):
            if i > 0 and value[1] != values[i - 1][1]:
                projerr.append(value[0])
        if len(projerr) == 0:
            commonvalue = values[0][1]
        return commonvalue, projerr
