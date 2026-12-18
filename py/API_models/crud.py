# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
#  Models used in CRUD API_operations.
#
import re
from typing import Any, Dict, List, Optional, Union

from API_models.constants import FORMULAE
from BO.Collection import CollectionIDT
from BO.ColumnUpdate import ColUpdate
from BO.DataLicense import AccessLevelEnum, LicenseEnum
from BO.Job import DBJobStateEnum
from BO.Project import ProjectBO, ProjectUserStats, TITLE_REGEXP
from BO.ProjectSet import ProjectSetColumnStats
from BO.Sample import SampleTaxoStats
from DB.Acquisition import Acquisition
from DB.Collection import Collection
from DB.Instrument import UNKNOWN_INSTRUMENT
from DB.Job import Job, JobIDT
from DB.Process import Process
from DB.Project import Project, ProjectIDListT, ProjectIDT
from DB.Sample import Sample, SampleIDT
from DB.User import Guest, Organization, OrganizationIDT, User, UserIDT
from helpers.pydantic import (
    BaseModel,
    ConfigDict,
    DescriptiveModel,
    Field,
    field_validator,
)
from .helpers.DBtoModel import combine_models
from .helpers.DataclassToModel import dataclass_to_model_with_suffix

# Enriched model
FreeColT = Dict[str, str]


class _OrganizationModel(DescriptiveModel):
    """
    Organization
    """

    id: OrganizationIDT = Field(
        title="Organization Id",
        description="OrganizationIDT unique identifier.",
        examples=[1],
        default=-1,
    )
    name: str = Field(
        title="Organization Name",
        description="Organization's full name, as text.",
        examples=["OrganizationName"],
    )
    directories: Optional[str] = Field(
        default=None,
        title="Directories",
        description="References to official directories where the organization is referenced, separated by ,.",
        examples=["edmo:1278"],
    )


OrganizationModel = combine_models(Organization, _OrganizationModel)


class EDMOOrganizationModel(BaseModel):
    """
    An organization in EDMO, https://edmo.seadatanet.org/
    """

    code: int = Field(
        title="EDMO code",
        description="EDMO code of the organization, stored in directories as edmo:<code>.",
        examples=[1410],
    )
    name: str = Field(
        title="EDMO name",
        description="Official name of the organization in EDMO.",
        examples=["Akvaplan-NIVA AS"],
    )


class ROROrganizationModel(BaseModel):
    """
    An organization in ROR, https://ror.org/
    """

    ror_id: str = Field(
        title="ROR id",
        description="ROR id of the organization, stored in directories as ror:<id>.",
        examples=["02en5vm52"],
    )
    name: str = Field(
        title="ROR name",
        description="Official name of the organization in ROR.",
        examples=["Sorbonne Université"],
    )


# Minimal user information
class _MinimalUserModel(DescriptiveModel):
    id: Optional[UserIDT] = Field(
        title="Id",
        description="The unique numeric id of this user.",
        examples=[1],
        default=-1,  # For creation
    )
    email: str = Field(
        title="Email",
        description="User's email address, as text, used during registration.",
        examples=["ecotaxa.api.user@gmail.com"],
    )
    name: str = Field(
        title="Name", description="User's full name, as text.", examples=["userName"]
    )


_MinUserModel = combine_models(User, _MinimalUserModel)


class _DBGuestModel(_MinimalUserModel):
    orcid: str = Field(
        title="ORCID ID",
        description="The orcid id https://support.orcid.org.",
        examples=["0000-0001-2345-6789"],
    )
    country: str = Field(
        title="Country",
        description="The country name, as text (but chosen in a consistent list).",
        examples=["France"],
    )


_GuestModel = combine_models(Guest, _DBGuestModel)


class MinUserModel(_MinUserModel):
    organisation: str = Field(
        title="Organisation",
        description="User's organisation name, as text.",
        examples=["Oceanographic Laboratory of Villefranche sur Mer - LOV"],
    )


class GuestModel(_GuestModel):
    organisation: str = Field(
        title="Organisation",
        description="User's organisation name, as text.",
        examples=["Oceanographic Laboratory of Villefranche sur Mer - LOV"],
    )


# Direct mirror of DB models, i.e. the minimal + the rest we want
class _FullUserModel(_MinimalUserModel):
    status: int = Field(
        title="Account status",
        description="Status of the user : 1 for active, 0 for inactive ,2 for pending, -1 for blocked",
        examples=[1],
    )
    status_date = Field(
        title="status date",
        description="Timestamp status modification date",
        examples=["2020-11-05T12:31:48.299713"],
    )
    status_admin_comment: str = Field(
        title="Comment",
        description="Optional Users administrator comment about the account status.",
        examples=[""],
    )
    country: str = Field(
        title="Country",
        description="The country name, as text (but chosen in a consistent list).",
        examples=["France"],
    )
    orcid: str = Field(
        title="ORCID ID",
        description="The orcid id https://support.orcid.org.",
        examples=["0000-0001-2345-6789"],
    )
    usercreationdate = Field(
        default=None,
        title="User creation date",
        description="The date of creation of the user, as text formatted according to the ISO 8601 standard.",
        examples=["2020-11-05T12:31:48.299713"],
    )
    usercreationreason = Field(
        default=None,
        title="User creation reason",
        description="Paragraph describing the usage of EcoTaxa made by the user.",
        examples=["Analysis of size and shapes of plastic particles"],
    )
    password: str = Field(
        title="User's password'",
        description="Encrypted (or not) password.",
        examples=["$foobar45$"],
    )
    mail_status: bool = Field(
        title="Mail status",
        description="True for verified, False for waiting for verification, None for no action.",
        examples=[True],
    )
    mail_status_date = Field(
        title="Mail status date",
        description="Timestamp mail status modification date",
        examples=["2020-11-05T12:31:48.299713"],
    )


_UserModelFromDB = combine_models(User, _FullUserModel)


# TODO JCE - description example
class _Project2Model(DescriptiveModel):
    projid: ProjectIDT = Field(
        title="Project Id", description="The project Id.", examples=[4824]
    )
    title: str = Field(
        title="Title", description="The project title.", examples=["MyProject"]
    )
    status: str = Field(
        title="Status", description="The project status.", examples=["Annotate"]
    )
    objcount: float = Field(
        title="Object count", description="The number of objects.", examples=[32292.0]
    )
    pctvalidated: float = Field(
        title="Percentage validated",
        description="Percentage of validated images.",
        examples=[0.015483711135885049],
    )
    pctclassified: float = Field(
        title="Percentage classified",
        description="Percentage of classified images.",
        examples=[100.0],
    )
    classifsettings: str = Field(
        title="Classification settings",
        description="",
        examples=[
            "baseproject=1602\ncritvar=%area,angle,area,area_exc,bx,by,cdexc,centroids,circ.,circex,convarea,convperim,cv,elongation,esd,fcons,feret,feretareaexc,fractal,height,histcum1,histcum2,histcum3,intden,kurt,lat_end,lon_end,major,max,mean,meanpos,median,min,minor,mode,nb1,nb2,perim.,perimareaexc,perimferet,perimmajor,range,skelarea,skew,slope,sr,stddev,symetrieh,symetriehc,symetriev,symetrievc,thickr,width,x,xm,xstart,y,ym,ystart\nposttaxomapping=\nseltaxo=45074,84963,61990,13333,82399,61973,62005,25930,25932,61996,78426,81941,11514,85076,85061,30815,85185,92230,85079,84993,25824,85115,85004,26525,25944,11509,26524,92112,84976,25942,84980,85078,78418,84977,85060,61993,61991,85069,81871,74144,11758,72431,13381,11518,5,18758,85117,92042,84968,84997,87826,92236,92237,92039,84989,85193,83281,78412,92239,71617,81977,45071,12865,85044,81940,85067,12908,85116,56693,85008,92139,92068\nusemodel_foldername=testln1"
        ],
    )
    classiffieldlist: str = Field(
        title="Classification field list",
        description="",
        examples=[
            "depth_min=depth_min\r\ndepth_max=depth_max\r\narea=area [pixel]\r\nmean=mean [0-255]\r\nfractal=fractal\r\nmajor=major [pixel]\r\nsymetrieh=symetrieh\r\ncirc.=circ\r\nferet = Feret [pixel]"
        ],
    )
    initclassiflist: str = Field(
        title="Initial categories",
        description=" Aggregated categories from the collection projects.",
    )
    popoverfieldlist: str = Field(
        title="Pop over field list",
        description="",
        examples=[
            "depth_min=depth_min\r\ndepth_max=depth_max\r\narea=area [pixel]\r\nmean=mean [0-255]\r\nfractal=fractal\r\nmajor=major [pixel]\r\nsymetrieh=symetrieh\r\ncirc.=circ\r\nferet = Feret [pixel]"
        ],
    )
    comments: str = Field(
        title="Comments", description="The project comments.", examples=[""]
    )
    rf_models_used: str = Field(title="Rf models used", description="", examples=[""])
    cnn_network_id: str = Field(
        title="CNN model id", description="", examples=["SCN_zooscan_group1"]
    )
    cnn_image_position: int = Field(
        ge=1,
        title="CNN image position",
        description="Use image at this position (following imgrank) for predictions.",
        examples=[1],
    )
    access: AccessLevelEnum = Field(
        title="Access level",
        description="""When "1" (PUBLIC), the project is visible by all users."""
        + ", ".join(
            [
                access.name + ': "' + str(access.value) + '"'
                for access in AccessLevelEnum
            ]
        ),
        default=AccessLevelEnum.PUBLIC,
        examples=[AccessLevelEnum.PUBLIC],
    )
    formulae: Optional[str] = Field(
        title="Formulae",
        description="Concentration formulae.",
        default=FORMULAE,
        examples=[""],
    )


_ProjectModelFromDB = combine_models(Project, _Project2Model)


class ProjectSummaryModel(BaseModel):
    projid: ProjectIDT = Field(
        title="Project Id", description="Project unique identifier.", examples=[1]
    )
    title: str = Field(
        title="Project title",
        description="Project's title.",
        examples=["Zooscan Tara Med"],
    )


class UserModelWithRights(_UserModelFromDB):
    organisation: str = Field(
        title="Organisation",
        description="User's organisation name, as text.",
        examples=["Oceanographic Laboratory of Villefranche sur Mer - LOV"],
    )
    can_do: List[int] = Field(
        title="User's permissions",
        description="List of User's allowed actions : 1 create a project, 2 administrate the app, 3 administrate users, 4 create taxon.",
        default=[],
        examples=[[1, 4]],
    )
    last_used_projects: List[ProjectSummaryModel] = Field(
        title="Last used projects",
        description="List of User's last used projects.",
        default=[],
        examples=[
            [
                {"projid": 3, "title": "Zooscan point B"},
                {"projid": 1, "title": "Zooscan Tara Med"},
            ]
        ],
    )


# TODO JCE - description example
# We exclude free columns from base model, they will be mapped in a dedicated sub-entity
class _Sample2Model(DescriptiveModel):
    sampleid: SampleIDT = Field(
        title="Sample Id", description="The sample Id.", examples=[100]
    )
    projid: ProjectIDT = Field(
        title="Project Id", description="The project Id.", examples=[4]
    )
    orig_id: str = Field(
        title="Original id",
        description="Original sample ID from initial TSV load.",
        examples=["dewex_leg2_19"],
    )
    latitude: float = Field(
        title="Latitude", description="The latitude.", examples=[42.0231666666667]
    )
    longitude: float = Field(
        title="Longitude", description="The longitude.", examples=[4.71766666666667]
    )
    dataportal_descriptor: str = Field(
        title="Dataportal descriptor.", description="", examples=[""]
    )


_SampleModelFromDB = combine_models(Sample, _Sample2Model)


class _Acquisition2Model(DescriptiveModel):
    acquisid: int = Field(
        title="Acquisition Id", description="The acquisition Id.", examples=[144]
    )
    acq_sample_id: int = Field(
        title="Acquisition sample Id",
        description="The acquisition sample Id.",
        examples=[1039],
    )
    orig_id: str = Field(
        title="Original id",
        description="Original acquisition ID from initial TSV load.",
        examples=["uvp5_station1_cast1b"],
    )
    instrument: str = Field(
        title="Instrument", description="Instrument used.", examples=["uvp5"]
    )


_AcquisitionModelFromDB = combine_models(Acquisition, _Acquisition2Model)


class _Process2Model(DescriptiveModel):
    processid = Field(
        title="Process id", description="The process Id.", examples=[1000]
    )
    orig_id = Field(
        title="Original id",
        description="Original process ID from initial TSV load.",
        examples=["zooprocess_045"],
    )


_ProcessModelFromDB = combine_models(Process, _Process2Model)


# TODO JCE - example
class _Collection2Model(DescriptiveModel):
    id: CollectionIDT = Field(
        title="Id", description="The collection Id.", examples=[1]
    )
    external_id = Field(
        title="External Id", description="The external Id.", examples=[""]
    )
    external_id_system = Field(
        title="External id system", description="The external Id system.", examples=[""]
    )
    title: str = Field(
        title="Title", description="The collection title.", examples=["My collection"]
    )
    short_title: str = Field(
        title="Short title",
        description="The collection short title.",
        examples=["My coll"],
    )
    citation: str = Field(
        title="Citation", description="The collection citation.", examples=[""]
    )
    license: str = Field(
        title="License",
        description="The collection license.",
        examples=[LicenseEnum.CC_BY],
    )
    abstract: str = Field(
        title="Abstract",
        description="The collection abstract. It appears in the IPT under the description label",
        examples=[""],
    )
    description: str = Field(
        title="Description",
        description="The collection description. It appears in the EMLMeta fields as the additional_info field and in the IPT under the additional info label.",
        examples=[""],
    )


_CollectionModelFromDB = combine_models(Collection, _Collection2Model)


class _AddedToProject(BaseModel):
    obj_free_cols: FreeColT = Field(
        title="Object free cols",
        description="Object free columns.",
        default={},
        examples=[{"area": "n01", "esd": "n02"}],
    )
    sample_free_cols: FreeColT = Field(
        title="Sample free cols",
        description="Sample free columns.",
        default={},
        examples=[{"barcode": "t01"}],
    )
    acquisition_free_cols: FreeColT = Field(
        title="Acquisition free cols",
        description="Acquisition free columns.",
        default={},
        examples=[{"flash_delay": "t01"}],
    )
    process_free_cols: FreeColT = Field(
        title="Process free cols",
        description="Process free columns.",
        default={},
        examples=[{"nb_images": "t01"}],
    )
    init_classif_list: List[int] = Field(
        title="Init classification list",
        description="Favorite taxa used in classification.",
        default=[],
        examples=[[5, 11493, 11498, 11509]],
    )

    managers: List[MinUserModel] = Field(
        title="Managers", description="Managers of this project.", default=[]
    )
    annotators: List[MinUserModel] = Field(
        title="Annotators",
        description="Annotators of this project, if not manager.",
        default=[],
    )
    viewers: List[MinUserModel] = Field(
        title="Viewers",
        description="Viewers of this project, if not manager nor annotator.",
        default=[],
    )
    contact: Optional[MinUserModel] = Field(
        title="Contact",
        description="The contact person is a manager who serves as the contact person for other users and EcoTaxa's managers.",
        default=None,
    )
    instrument: Optional[str] = Field(
        title="Instrument",
        description="This project's instrument code.",
        examples=["Zooscan"],
        default=None,
    )
    instrument_url: Optional[str] = Field(
        title="Instrument URL",
        description="This project's instrument BODC definition.",
        examples=["https://vocab.nerc.ac.uk/collection/L22/current/TOOL1581/"],
        default=None,
    )

    highest_right: str = Field(
        title="Highest right",
        description="The highest right for requester on this project. One of 'Manage', 'Annotate', 'View'.",
        default="",
        examples=["View"],
    )
    # owner: UserModel = Field(title="Owner of this project")


def _validate_title(v: Optional[str], what: str = "Project") -> Optional[str]:
    if v is not None and re.fullmatch(TITLE_REGEXP, v) is None:
        raise ValueError(
            "%s title must not contain tabs or leading/trailing spaces." % what
        )
    return v



class ProjectModel(_AddedToProject, _ProjectModelFromDB):
    """
    Basic and computed information about the Project."""

    # Override: the DB column is jsonb (dict), but the API keeps serving/accepting
    # formulae as a JSON string, so pin the type back (combine_models would
    # otherwise infer dict from the jsonb column).
    formulae: Optional[str] = Field(
        title="Formulae",
        description="Concentration formulae.",
        default=FORMULAE,
        examples=[""],
    )

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        ret = _validate_title(v, "Project")
        assert ret is not None
        return ret


class ProjectReq(BaseModel):

    title: Optional[str] = Field(
        default=None,
        title="Title",
        description="The project title.",
        examples=["MyProject"],
    )
    instrument: Optional[str] = Field(
        default=None,
        title="Instrument",
        description="This project's instrument code.",
        examples=["Zooscan"],
    )
    status: Optional[str] = Field(
        default=None,
        title="Status",
        description="The project status.",
        examples=["Annotate"],
    )
    access: AccessLevelEnum = Field(
        title="Access level",
        description="""When "1" (PUBLIC), the project is visible by all users."""
        + ", ".join(
            [
                access.name + ': "' + str(access.value) + '"'
                for access in AccessLevelEnum
            ]
        ),
        default=AccessLevelEnum.PUBLIC,
        examples=[AccessLevelEnum.PUBLIC],
    )
    classiffieldlist: Optional[str] = Field(
        default=None,
        title="Classification field list",
        description="",
        examples=[
            "depth_min=depth_min\r\ndepth_max=depth_max\r\narea=area [pixel]\r\nmean=mean [0-255]\r\nfractal=fractal\r\nmajor=major [pixel]\r\nsymetrieh=symetrieh\r\ncirc.=circ\r\nferet = Feret [pixel]"
        ],
    )
    initclassiflist: Optional[str] = Field(
        default=None,
        title="Initial categories",
        description=" Aggregated categories from the collection projects.",
    )

    comments: Optional[str] = Field(
        default=None,
        title="Comments",
        description="The project comments.",
        examples=[""],
    )
    cnn_network_id: Optional[str] = Field(
        default=None,
        title="CNN model id",
        description="",
        examples=["SCN_zooscan_group1"],
    )
    cnn_image_position: Optional[int] = Field(
        default=None,
        ge=1,
        title="CNN image position",
        description="Use image at this position (following imgrank) for predictions",
        examples=[1],
    )
    formulae: Optional[str] = Field(
        title="Formulae",
        description="Concentration formulae.",
        default=FORMULAE,
        examples=[""],
    )
    managers: List[MinUserModel] = Field(
        title="Managers", description="Managers of this project.", default=[]
    )
    annotators: List[MinUserModel] = Field(
        title="Annotators",
        description="Annotators of this project, if not manager.",
        default=[],
    )
    viewers: List[MinUserModel] = Field(
        title="Viewers",
        description="Viewers of this project, if not manager nor annotator.",
        default=[],
    )
    contact: Optional[MinUserModel] = Field(
        default=None,
        title="Contact",
        description="The contact person is a manager who serves as the contact person for other users and EcoTaxa's managers.",
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: Optional[str]) -> Optional[str]:
        return _validate_title(v, "Project")

    @field_validator("formulae")
    @classmethod
    def formulae_validator(cls, v):
        v = ProjectBO.formulae_validator(v)
        return v

    model_config = ConfigDict(
        json_schema_extra={"title": "Update full or partial Project Model"}
    )


class UpdateProjectReq(ProjectReq):
    init_classif_list: List[int] = Field(
        title="Init classification list",
        description="Favorite taxa used in classification.",
        default=[],
        examples=[[5, 11493, 11498, 11509]],
    )
    popoverfieldlist: Optional[str] = Field(
        default=None,
        title="Pop over field list",
        examples=[
            "depth_min=depth_min\r\ndepth_max=depth_max\r\narea=area [pixel]\r\nmean=mean [0-255]\r\nfractal=fractal\r\nmajor=major [pixel]\r\nsymetrieh=symetrieh\r\ncirc.=circ\r\nferet = Feret [pixel]"
        ],
    )

    @field_validator("title")
    @classmethod
    def title_validator(cls, v):
        assert v is not None, AssertionError("A valid Title is needed.")
        return v

    @field_validator("instrument")
    @classmethod
    def instrument_validator(cls, v):
        assert v is not None, AssertionError("A valid Instrument is needed.")
        return v

    @field_validator("contact")
    @classmethod
    def contact_validator(cls, v):
        assert v is not None, AssertionError("A valid Contact is needed.")
        return v

    @field_validator("formulae")
    @classmethod
    def update_formulae_validator(cls, v):
        v = ProjectBO.formulae_validator(v)
        return v

    model_config = ConfigDict(
        json_schema_extra={"title": "Update full or partial Project Model"}
    )


class CollectionAggregatedRsp(BaseModel):
    """
    collection model extended with computed information about the collection projects
    """

    can_be_administered: bool = Field(
        title="Can be administered",
        description="Whether the current user is manager of all collection projects",
        default=False,
    )
    instrument: str = Field(
        title="Instrument",
        description="The collection instrument from projects.",
        default=UNKNOWN_INSTRUMENT,
        examples=["UVP5"],
    )
    access: AccessLevelEnum = Field(
        title="Access",
        description="The restricted access for collection projects."
        + ", ".join(
            [
                access.name + ': "' + str(access.value) + '"'
                for access in AccessLevelEnum
            ]
        ),
        examples=[AccessLevelEnum.OPEN],
        default=AccessLevelEnum.OPEN,
    )
    initclassiflist: str = Field(
        title="Initial categories",
        description=" Aggregated categories from the collection projects.",
    )
    classiffieldlist: str = Field(
        title="Sorting fields",
        description=" Aggregated sorting and displaying fields from the collection projects.",
    )
    cnn_network_id: str = Field(
        title="Deep Features",
        description=" Common deep features for the collection projects. Can be None (???)",
    )
    status: str = Field(
        title="Status",
        description=" the restricted collection status calculated from projects.",
    )
    creator_users: List[MinUserModel] = Field(
        title="Creator users",
        description="""Annotators extracted from history.""",
        default=[],
    )
    privileges: Dict[str, List[MinUserModel]] = Field(
        title="privileges",
        description="Aggregated user privileges of projects with user minimal right on projects",
        examples=[
            {
                "managers": [],
                "annotators": [],
                "viewers": [],
            }
        ],
        default={"managers": [], "annotators": [], "viewers": []},
    )
    freecols: Dict[str, Dict[str, str]] = Field(
        title="freecols",
        description="Common free cols of projects.",
        default={},
        examples=[
            {
                "mappingobj": {"n01": "annotation_confidencepmax"},
                "mappingsample": {"t01": "cruise", "t02": "vessel", "t03": "barcode"},
                "mappingprocess": {},
                "mappingacq": {},
            }
        ],
    )
    excluded: Dict[str, ProjectIDListT] = Field(
        title="excluded",
        default={},
        description="Excluded projects for common values ",
        examples=[{"status": [1, 5, 12], "access": [1]}],
    )


class SampleModel(_SampleModelFromDB):
    free_columns: Dict[str, Any] = Field(
        title="Free columns",
        description="Free columns from sample mapping in project.",
        default={},
        examples=[{"flash_delay": "t01"}],
    )


class SampleDetailModel(SampleModel):
    objcount: float = Field(
        title="Object count",
        description="The number of objects in this sample.",
        examples=[15.0],
    )


class SamplesSearchReq(BaseModel):
    """
    Body form of GET /samples/search, for long project lists which could exceed URL length limits.
    The parameters must not also be sent in the query string.
    """

    project_ids: str = Field(
        title="Project Ids",
        description="String containing the list of one or more project id separated by non-num char.",
        examples=["1,55"],
    )
    id_pattern: str = Field(
        default="",
        title="Pattern Id",
        description="Sample id textual pattern. Use * or '' for 'any matches'. Match is case-insensitive.",
        examples=["*"],
    )


class SampleMapPointsReq(BaseModel):
    """
    The located samples of projects for a map: every sample when they are few, else grouped
    by cells of a latitude/longitude grid.
    """

    project_ids: str = Field(
        title="Project Ids",
        description="String containing the list of one or more project id separated by non-num char.",
        examples=["1,55"],
    )
    north: Optional[float] = Field(
        default=None, title="North", description="Max latitude, none for no limit."
    )
    south: Optional[float] = Field(
        default=None, title="South", description="Min latitude, none for no limit."
    )
    west: Optional[float] = Field(
        default=None,
        title="West",
        description="Min longitude, none for no limit. West greater than East is a box across the antimeridian.",
    )
    east: Optional[float] = Field(
        default=None, title="East", description="Max longitude, none for no limit."
    )
    own_project_ids: Optional[str] = Field(
        default=None,
        title="Own project Ids",
        description="The projects of the user, among project_ids, separated by non-num char. "
        "Their samples are counted apart, in nb_own.",
        examples=["55"],
    )
    max_samples: int = Field(
        default=2,
        ge=0,
        le=20000,
        title="Max samples",
        description="Up to this number of matching samples, every sample is returned, else they are grouped.",
    )
    cell_size: float = Field(
        default=1,
        gt=0,
        le=180,
        title="Cell size",
        description="Size in degrees of the latitude/longitude cells of the grid, when grouped. "
        "The cells are aligned on multiples of it.",
    )
    geographic_precision: float = Field(
        default=0.001,
        ge=0.001,
        le=10,
        title="Geographic precision",
        description="In degrees: the positions are rounded to multiples of it, and the grouping cells are "
        "never finer than it.",
    )
    group: bool = Field(
        default=False,
        title="Group",
        description="When every sample is returned, the ones at the same rounded position are one point, "
        "with 40 of them drawn at random in random_samples, to spread them on a map.",
    )


class SampleMapPointModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    lat: float = Field(title="Latitude", description="Of the sample, or the mean of the group's ones.")
    lon: float = Field(title="Longitude", description="Of the sample, or the mean of the group's ones.")
    nb_samples: int = Field(title="Number of samples", description="1 for a single sample.")
    nb_own: int = Field(
        default=0,
        title="Number of own samples",
        description="Among nb_samples, the ones of the own projects.",
    )
    sample_id: SampleIDT = Field(
        title="Sample id", description="The sample, or the lowest sample id of the group."
    )
    project_ids: List[ProjectIDT] = Field(
        title="Project ids", description="The distinct projects of the samples, sorted."
    )
    orig_id: Optional[str] = Field(
        default=None,
        title="Original id",
        description="The name of the sample when the point is a single one, else none.",
    )
    random_samples: Optional[List["SampleMapPointModel"]] = Field(
        default=None,
        title="Random samples",
        description="With group, for the samples at the same position: 40 of them drawn at random, one by one.",
    )


class _DBSampleTaxoStatsDescription(DescriptiveModel):
    sample_id: SampleIDT = Field(title="Sample id", description="The sample id.")
    used_taxa = Field(
        title="Used taxa",
        description="The taxa/category ids used inside the sample. -1 for stats on unclassified objects.",
    )
    nb_unclassified: int = Field(
        title="Number of unclassified",
        description="The number of unclassified objects inside the sample.",
    )
    nb_validated: int = Field(
        title="Number of validated",
        description="The number of validated objects inside the sample.",
    )
    nb_dubious: int = Field(
        title="Number of dubious",
        description="The number of dubious objects inside the sample.",
    )
    nb_predicted: int = Field(
        title="Number of predicted",
        description="The number of predicted objects inside the sample.",
    )


SampleTaxoStatsModel = dataclass_to_model_with_suffix(
    SampleTaxoStats, _DBSampleTaxoStatsDescription
)


class AcquisitionModel(_AcquisitionModelFromDB):
    free_columns: Dict[str, Any] = Field(
        title="Free columns",
        description="Free columns from acquisition mapping in project.",
        default={},
        examples=[{"bottomdepth": 322, "ship": "suroit"}],
    )


class ProcessModel(_ProcessModelFromDB):
    free_columns: Dict[str, Any] = Field(
        title="Free columns from process mapping in project",
        default={},
        examples=[
            {
                "software": "zooprocess_pid_to_ecotaxa_7.26_2017/12/19",
                "pressure_gain": "10",
            }
        ],
    )


class CreateProjectReq(BaseModel):
    clone_of_id: Optional[int] = Field(
        title="Clone of id",
        description="Internal, numeric id of a project to clone as a new one. By default it does not clone anything.",
        default=None,
        examples=[2],
    )
    title: str = Field(
        title="Title",
        description="The project title, as text.",
        examples=["My new project title"],
    )
    instrument: str = Field(
        title="Instrument",
        description="The project instrument.",
        default=UNKNOWN_INSTRUMENT,
        examples=["UVP5"],
    )
    visible: bool = Field(
        title="Visible",
        description="When TRUE, the project is created visible by all users.",
        default=True,
        examples=[True],
    )
    access: AccessLevelEnum = Field(
        title="Access",
        description="""When "1" (PUBLIC), the project is created visible by all users."""
        + ", ".join(
            [
                access.name + ': "' + str(access.value) + '"'
                for access in AccessLevelEnum
            ]
        ),
        default=AccessLevelEnum.PUBLIC,
        examples=[AccessLevelEnum.PUBLIC],
    )

    model_config = ConfigDict(
        json_schema_extra={"title": "Create project request Model"}
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        ret = _validate_title(v, "Project")
        assert ret is not None
        return ret


class BulkUpdateReq(BaseModel):
    target_ids: List[int] = Field(
        title="Target Id",
        description="The IDs of the target entities.",
        examples=[[1, 5, 290]],
    )
    updates: List[ColUpdate] = Field(
        title="Updates",
        description="The list of updates, to do on all impacted entities. \n\n \
    { \n\n \
        ucol : A column name, pseudo-columns AKA free ones, are OK. \n\n \
        uval : The new value to set, always as a string \n\n \
    }",
        examples=[[{"ucol": "sub_part", "uval": "2"}]],
    )

    model_config = ConfigDict(json_schema_extra={"title": "Update request Model"})


# TODO: Derive from ProjectTaxoStats
class ProjectTaxoStatsModel(BaseModel):
    projid: ProjectIDT = Field(
        title="projid", description="The project id.", examples=[1]
    )
    used_taxa: List[int] = Field(
        title="Used taxa",
        description="The taxa/category ids used inside the project."
        " An id of -1 means some unclassified objects.",
        default=[],
        examples=[[45072, 78418, 84963, 85011, 85012, 85078]],
    )
    nb_unclassified: int = Field(
        title="Number of unclassified",
        description="The number of unclassified objects inside the project.",
        examples=[0],
    )
    nb_validated: int = Field(
        title="Number of validated",
        description="The number of validated objects inside the project.",
        examples=[5000],
    )
    nb_dubious: int = Field(
        title="Number of dubious",
        description="The number of dubious objects inside the project.",
        examples=[56],
    )
    nb_predicted: int = Field(
        title="Number of predicted",
        description="The number of predicted objects inside the project.",
        examples=[1345],
    )


class _DBProjectUserStatsDescription(DescriptiveModel):
    projid: ProjectIDT = Field(title="Project id", description="The project id.")
    annotators = Field(
        title="Annotators",
        description="The users who ever decided on classification or state of objects.",
    )
    activities = Field(
        title="Activities", description="More details on annotators' activities."
    )


ProjectUserStatsModel = dataclass_to_model_with_suffix(
    ProjectUserStats, _DBProjectUserStatsDescription
)


class _DBProjectSetColumnStatDescription(DescriptiveModel):
    proj_ids = Field(title="Projects IDs", description="Projects IDs from the call.")
    columns = Field(title="Columns", description="Column names from the call.")
    total = Field(
        title="Total of rows", description="All rows regardless of emptiness."
    )
    counts = Field(
        title="Counts", description="Counts of non-empty values, one per column."
    )
    variances = Field(
        title="Variances", description="Variances of values, one per column."
    )


ProjectSetColumnStatsModel = dataclass_to_model_with_suffix(
    ProjectSetColumnStats, _DBProjectSetColumnStatDescription
)


class CreateCollectionReq(BaseModel):
    title: str = Field(
        title="Title", description="The collection title.", examples=["My collection"]
    )
    project_ids: List[int] = Field(
        title="Project ids",
        description="The list of composing project IDs.",
        examples=[[1]],
        min_length=1,
    )

    model_config = ConfigDict(
        json_schema_extra={"title": "Create collection request Model"}
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        ret = _validate_title(v, "Collection")
        assert ret is not None
        return ret


class _AddedToCollection(BaseModel):
    """
    What's added to Collection comparing to the plain DB record.
    """

    project_ids: List[int] = Field(
        title="Project ids",
        description="The list of composing project IDs.",
        examples=[[1]],
        min_length=1,
    )
    provider_user: Optional[MinUserModel] = Field(
        title="Provider user",
        description="""Is the person who
        is responsible for the content of this metadata record. Writer of the title and abstract.""",
        default=None,
    )
    contact_user: Optional[MinUserModel] = Field(
        title="Contact user",
        description="""Is the person who
        should be contacted in cases of questions regarding the content of the dataset or any data restrictions.
        This is also the person who is most likely to stay involved in the dataset the longest.""",
        default=None,
    )
    creator_users: List[MinUserModel] = Field(
        title="Creator users",
        description="""All people who
        are responsible for the creation of the collection. Data creators should receive credit
        for their work and should therefore be included in the citation. (with display order)""",
        default=[],
    )
    creator_organisations: List[OrganizationModel] = Field(
        title="Creator organisations",
        description="""All
        organisations who are responsible for the creation of the collection. Data creators should
        receive credit for their work and should therefore be included in the citation. (with display order)""",
        default=[],
    )
    associate_users: List[MinUserModel] = Field(
        title="Associate users",
        description="""Other person(s)
        associated with the collection (with display order).""",
        default=[],
    )
    associate_organisations: List[OrganizationModel] = Field(
        title="Associate organisations",
        description="""Other
        organisation(s) associated with the collection (with display order) .""",
        default=[],
    )
    display_order: Dict[str, Any] = Field(
        title="Creators and associates display order",
        description="display order of creators and asosciates (users and organizations) needed to publish",
        default={"creators": [], "associates": []},
        examples=[
            {
                "creators": ["123_o", "657_u", "213_u"],
                "associates": ["13_u", "823_o", "3_u"],
            }
        ],
    )
    is_private: bool = Field(
        title="Is the collection private.",
        description="The most restrictive access among the projects in the collection",
        default=False,
    )


class CollectionModel(_AddedToCollection, _CollectionModelFromDB):
    """
    Basic and computed information about the Collection.
    """

    model_config = ConfigDict(json_schema_extra={"title": "Collection Model"})


class CollectionReq(BaseModel):
    """
    update full or partial collection Request model
    """

    external_id: Optional[str] = Field(
        title="External Id",
        description="The external Id.",
        examples=[""],
        default=None,
    )
    title: Optional[str] = Field(
        title="Title",
        description="The collection title.",
        examples=["My collection"],
        default=None,
    )
    short_title: Optional[str] = Field(
        title="Short title",
        description="The collection short title.",
        examples=["My coll"],
        default=None,
    )
    provider_user: Union[UserIDT, Any] = Field(
        title="Provider user Id",
        description="""Id of the person who
        is responsible for the content of this metadata record. Writer of the title and abstract.""",
        default=None,
    )
    contact_user: Union[UserIDT, Any] = Field(
        title="Contact user Id",
        description="""Id of the person who
        should be contacted in cases of questions regarding the content of the dataset or any data restrictions.
        This is also the person who is most likely to stay involved in the dataset the longest.""",
        default=None,
    )
    project_ids: Optional[ProjectIDListT] = Field(
        title="Project ids",
        description="The list of composing project IDs.",
        examples=[[1]],
        min_length=1,
        default=None,
    )
    license: Optional[LicenseEnum] = Field(
        title="License",
        description="The collection license.",
        examples=[LicenseEnum.CC_BY],
        default=None,
    )
    citation: Optional[str] = Field(
        title="Citation",
        description="The collection citation.",
        examples=[""],
        default=None,
    )
    abstract: Optional[str] = Field(
        title="Abstract",
        description="The collection abstract.",
        examples=[""],
        default=None,
    )
    description: Optional[str] = Field(
        title="Description",
        description="The collection description.",
        examples=[""],
        default=None,
    )
    creator_users: Optional[List[Union[UserIDT, Any]]] = Field(
        title="Creator users Ids",
        description="""List of users id's or dict with name, organization for external persons.""",
        default=None,
    )
    associate_users: Optional[List[Union[UserIDT, Any]]] = Field(
        title="Associate users",
        description="""List of users id's or dict with name, organization for external persons.""",
        default=None,
    )
    creator_organisations: Optional[List[Union[OrganizationIDT, Any]]] = Field(
        title="Creator organisations Ids or names",
        description="""All
        organisations who are responsible for the creation of the collection. Data creators should
        receive credit for their work and should therefore be included in the citation.""",
        default=None,
    )
    associate_organisations: Optional[List[Union[OrganizationIDT, Any]]] = Field(
        title="Associate organisations",
        description="""Other
        organisation(s) Ids or names associated with the collection.""",
        default=None,
    )
    display_order: Dict[str, Any] = Field(
        title="Creators and associates display order",
        description="display order of creators and asosciates (users and organizations) needed to publish",
        default={"creators": [], "associates": []},
        examples=[
            {
                "creators": ["123_o", "657_u", "213_u"],
                "associates": ["13_u", "823_o", "3_u"],
            }
        ],
    )

    model_config = ConfigDict(
        json_schema_extra={
            "title": "Update full or partial Collection Model",
            "exclude_unset": True,
        }
    )

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: Optional[str]) -> Optional[str]:
        return _validate_title(v, "Collection")


class _Job2Model(DescriptiveModel):
    id: JobIDT = Field(
        title="id", description="Job unique identifier.", examples=[47445]
    )
    owner_id: UserIDT = Field(
        title="owner_id",
        description="The user who created and thus owns the job. ",
        examples=[1],
    )
    type: str = Field(
        title="type",
        description="The job type, e.g. import, export... ",
        examples=["Subset"],
    )
    state: str = Field(
        title="state",
        description="What the job is doing. Could be 'P' for Pending (Waiting for an execution thread), 'S' for Starting, 'R' for Running (Being executed), 'A' for Asking (Needing user information before resuming), 'E' for Error (Stopped with error), 'F' for Finished (Done).",
        examples=[DBJobStateEnum.Finished],
    )
    progress_pct: int = Field(
        title="progress_pct",
        description="The progress percentage for UI. ",
        examples=[100],
    )
    progress_msg: str = Field(
        title="progress_msg",
        description="The message for UI, short version. ",
        examples=["Done"],
    )
    creation_date = Field(
        title="creation_date",
        description="The date of creation of the Job, as text formatted according to the ISO 8601 standard.",
        examples=["2021-09-28T08:43:20.196061"],
    )
    updated_on = Field(
        title="updated_on",
        description="Last time that anything changed in present line. ",
        examples=["2021-09-28T08:43:21.441969"],
    )


_JobModelFromDB = combine_models(Job, _Job2Model)


class _AddedToJob(BaseModel):
    """
    What's added to a Job compared to the plain DB record.
    """

    params: Dict[str, Any] = Field(
        title="params",
        description="Creation parameters.",
        default={},
        examples=[
            {
                "prj_id": 1,
                "req": {
                    "filters": {"taxo": "85067", "taxochild": "N"},
                    "dest_prj_id": 1,
                    "group_type": "S",
                    "limit_type": "P",
                    "limit_value": 100.0,
                    "do_images": True,
                },
            }
        ],
    )
    result: Dict[str, Any] = Field(
        title="result",
        description="Final result of the run.",
        default={},
        examples=[{"rowcount": 3}],
    )
    errors: List[str] = Field(
        title="errors",
        description="The errors seen during last step.",
        default=[],
        examples=[[]],
    )
    question: Dict[str, Any] = Field(
        title="question",
        description="The data provoking job move to Asking state.",
        default={},
        examples=[{}],
    )
    reply: Dict[str, Any] = Field(
        title="reply",
        description="The data provided as a reply to the question.",
        default={},
        examples=[{}],
    )
    inside: Dict[str, Any] = Field(
        title="inside",
        description="Internal state of the job.",
        default={},
        examples=[{}],
    )


class JobModel(_JobModelFromDB, _AddedToJob):
    """
    All information about the Job.
    """


class ResetPasswordReq(BaseModel):
    """
    Minimal user information need to reset the password
    """

    id: UserIDT = Field(
        title="User Id",
        description="User unique identifier.",
        examples=[1],
        default=-1,
    )
    email: Optional[str] = Field(title="Email", default=None)
    password: Optional[str] = Field(title="Password", default=None)


class UserActivateReq(BaseModel):
    """
    Request to modify status of a user by a Users Administrator
        or confirm email_status
        or resend emails (when token is expired) to confirm email
        or modify pending profile by a user.
    """

    token: Optional[str] = Field(
        default=None,
        title="token",
        description="token when the user is not an admin and must confirm the email. ",
    )
    reason: Optional[str] = Field(
        default=None,
        title="Reason",
        description="status,optional users administrator comment related to the status. ",
        examples=["Email is not accepted...."],
    )
    password: Optional[str] = Field(
        default=None,
        title="Password",
        description="Existing user can modify own email and must confirm it with token and password when email confirmation is on. ",
    )
