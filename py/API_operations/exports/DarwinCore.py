# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Useful links:
#   - https://github.com/EMODnet/EMODnetBiocheck for doing quality control of DwCA archives
#
# GBIF validator:
#      ../../DwCA/gbif-data-validator/validator-ws/run-prod coll_6512_export.zip
# EMODnet QC source code:
#      https://github.com/EMODnet/EMODnetBiocheck
import datetime
import json
import re
from collections import OrderedDict
from functools import lru_cache
from typing import Dict, List, Optional, Tuple, cast, Set, Any, Iterable
from urllib.parse import quote_plus

from fastapi import HTTPException
from sqlalchemy import bindparam

import BO.ProjectVarsDefault as DefaultVars
from API_models.exports import ExportRsp, SciExportTypeEnum
from BO.Classification import ClassifIDT, ClassifIDListT, ClassifIDSetT
from BO.Collection import (
    CollectionIDT,
    CollectionBO,
    creators_key,
    associates_key,
    user_order_type,
)
from BO.CommonObjectSets import CommonObjectSets
from BO.DataLicense import LicenseEnum, DataLicense, AccessLevelEnum
from BO.ObjectSet import DescribedObjectSet
from BO.ObjectSetQueryPlus import (
    ResultGrouping,
    TaxoRemappingT,
    ObjectSetQueryPlus,
)
from BO.Project import ProjectBO, ProjectTaxoStats, ProjectIDListT
from BO.ProjectSet import PermissionConsistentProjectSet
from BO.ProjectVars import REQUIRED_VARS_PER_QUANTITY, QUANTITY_NAMES
from BO.Sample import SampleBO, SampleAggregForTaxon
from BO.TaxoRecast import TaxoRecastBO
from BO.Taxonomy import TaxonBOSet, WoRMSBO
from BO.Vocabulary import Vocabulary, Units
from BO.WoRMSification import WoRMSifier
from DB.Acquisition import AcquisitionIDT
from DB.Collection import Collection
from DB.Project import ProjectTaxoStat, Project
from DB.Sample import Sample
from DB.TaxoRecast import TaxoRecast, RecastOperation
from DB.Taxonomy import Taxonomy
from DB.User import Organization, User, UserIDT
from DB.helpers import Session
from DB.helpers.Direct import text
from DB.helpers.Postgres import timestamp_to_str
from data.Countries import countries_by_name
from formats.DarwinCore.Archive import DwC_Archive, DwcArchive
from formats.DarwinCore.DatasetMeta import DatasetMetadata
from formats.DarwinCore.MoF import (
    SamplingNetMeshSizeInMicrons,
    SampleDeviceApertureAreaInSquareMeters,
    AbundancePerUnitVolumeOfTheWaterBody,
    BiovolumeOfBiologicalEntity,
    SamplingInstrumentName,
    CountOfBiologicalEntity,
    AnalyticalInstrumentName,
)
from formats.DarwinCore.models import (
    DwC_Event,
    RecordTypeEnum,
    DwC_Occurrence,
    OccurrenceStatusEnum,
    BasisOfRecordEnum,
    IdentificationVerificationEnum,
    EMLGeoCoverage,
    EMLTemporalCoverage,
    EMLMeta,
    EMLTitle,
    EMLPerson,
    EMLKeywordSet,
    EMLTaxonomicClassification,
    EMLAdditionalMeta,
    EMLIdentifier,
    EMLAssociatedPerson,
)
from helpers.AppConfig import Config
from helpers.CustomException import ValidationException
from helpers.DateTime import now_time
from helpers.DynamicLogs import get_logger, LogsSwitcher
from helpers.httpexception import DETAIL_ONE_OR_MORE_PRIVATE, DETAIL_EXPORT_PREVENTED
from providers.NERC import NERCFetcher
from ..CRUD.Organizations import InstitutionCodeSource, institution_code
from ..helpers.JobService import JobServiceBase, ArgsDict

logger = get_logger(__name__)

AbundancePerAcquisitionT = Dict[AcquisitionIDT, Dict[ClassifIDT, int]]
LsidT = str  # Life Science Identifier @see https://en.wikipedia.org/wiki/LSID
OccIDT = str  # An occurenceId, sampleid+taxon ID
WoRMSAggregT = Dict[LsidT, Tuple[OccIDT, SampleAggregForTaxon, WoRMSBO]]
# For absent records: per sample WoRMS taxa & occurrence IDs written as 'present',
# and for the collection a representative EcoTaxa taxon per WoRMS taxon
PresenceT = Tuple[
    Dict[str, Set[LsidT]],
    Dict[str, Set[OccIDT]],
    Dict[LsidT, Tuple[ClassifIDT, WoRMSBO]],
]
# EML associatedParty roles, from the GBIF vocabulary https://rs.gbif.org/vocabulary/gbif/agentRole
ROLE_FOR_ASSOCIATE = "originator"
# "an agent who is responsible for/takes care of the dataset": the organization providing the institutionCode
ROLE_FOR_CUSTODIAN = "custodianSteward"
# "involved in the publishing or distribution chain of the dataset": the organization hosting EcoTaxa
ROLE_FOR_DISTRIBUTOR = "distributor"


def get_scientific_name_id(worms) -> str:
    return "urn:lsid:marinespecies.org:taxname:" + str(worms.aphia_id)


class DarwinCoreExport(JobServiceBase):
    """
    EMODNet export.
    Help during development:
        http://tools.gbif.org/dwca-assistant/
    Output validation:
        Before IPT publishing:
            https://www.gbif.org/fr/tools/data-validator/
        After IPT publishing
            http://rshiny.lifewatch.be/BioCheck/
    """

    JOB_TYPE = "DarwinCoreExport"
    OCCURENCE_REPORT_EVERY = 10
    PUBLISHER_ECOTAXA = "EcoTaxa"

    def init_args(self, args: ArgsDict) -> ArgsDict:
        # A bit unusual to find a method before init(), but here we can visually ensure
        # that arg lists are identical.
        args.update(
            {
                "collection_id": self.collection.id,
                "dry_run": self.dry_run,
                "include_predicted": self.include_predicted,
                "with_absent": self.with_absent,
                "with_computations": self.with_computations,
                "extra_xml": self.extra_xml,
                "current_user_id": self.current_user_id,
            }
        )
        return args

    def __init__(
        self,
        collection_id: CollectionIDT,
        dry_run: bool,
        include_predicted: bool,
        with_absent: bool,
        with_computations: List[SciExportTypeEnum],
        extra_xml: List[str],
        current_user_id: UserIDT,
    ):
        super().__init__()
        # Input params
        collection = self.ro_session.get(Collection, collection_id)
        assert collection is not None, "Invalid collection ID"
        self.collection: Collection = collection
        self.the_collection: CollectionBO = CollectionBO(self.collection).enrich()
        self.dry_run: bool = dry_run
        self.include_predicted: bool = include_predicted
        # Output params
        self.with_absent: bool = with_absent
        self.with_computations: List[SciExportTypeEnum] = with_computations
        # Each project keeps its own definitions: with several projects in the
        # collection, they are not merged/shared across each other.
        self.formulae_by_project: Dict[int, Dict[str, str]] = {
            a_project.projid: self._project_formulae(a_project)
            for a_project in self.collection.projects
        }
        # TODO: Some sanity check on XML
        self.extra_xml: List[str] = extra_xml
        self.current_user_id = current_user_id
        #
        # During processing
        self.computations_occurrence: TaxoRemappingT = {}
        self.computations_emof: TaxoRemappingT = {}
        self.coverage_taxa: Dict[ClassifIDT, WoRMSBO] = {}
        #
        # Output
        self.errors: List[str] = []
        self.warnings: List[str] = []
        # Summary, for human sanity checks and logging issues
        self.validated_count = 0  # Validated objects in projects
        self.predicted_count = 0  # Predicted objects in projects
        self.produced_count = 0
        self.ignored_count: Dict[ClassifIDT, int] = {}
        self.ignored_morpho: int = 0
        self.ignored_taxa: Dict[ClassifIDT, Tuple[ClassifIDT, str]] = {}
        self.unknown_nets: Dict[str, List[str]] = {}
        self.empty_samples: List[str] = []
        self.stats_per_rank: Dict[str, Dict[str, Any]] = {}
        self.suspicious_vals: Dict[str, List[str]] = {}

    DWC_ZIP_NAME = "dwca.zip"
    PRODUCED_FILE_NAME = DWC_ZIP_NAME

    @staticmethod
    def _project_formulae(project: Project) -> Dict[str, str]:
        """
        This project's own computation formulae. Can come back empty, e.g. for an
        abundance-only export, which needs none -- see _check_darwincore_formulae
        for the actual per-quantity requirement check.
        """
        return dict(cast(Dict[str, str], project.formulae)) if project.formulae else {}

    def _check_darwincore_formulae(self) -> None:
        """
        Validate, upfront, that each project's formulae cover what each requested
        quantity needs (see BO.ProjectVars.REQUIRED_VARS_PER_QUANTITY), so the job
        fails fast with a clear message instead of a deep, cryptic formula-evaluation
        error part-way through the export.
        """
        # Note: with_computations items can be plain strings ('CNC') rather than
        # SciExportTypeEnum members once round-tripped through job (de)serialization
        # (no deser_args override here, unlike ForProject.py). SciExportTypeEnum
        # being a (str, Enum), both forms are usable directly as dict keys/values.
        problems = []
        for a_project in self.collection.projects:
            formulae = self.formulae_by_project[a_project.projid]
            if self.with_computations and not formulae:
                problems.append("project %s: no formulae configured" % a_project.projid)
                continue
            for a_quantity in self.with_computations:
                missing = [
                    a_var
                    for a_var in REQUIRED_VARS_PER_QUANTITY[a_quantity]
                    if a_var not in formulae
                ]
                if missing:
                    problems.append(
                        "project %s: cannot compute '%s', missing formula(e) for: %s"
                        % (
                            a_project.projid,
                            QUANTITY_NAMES[a_quantity],
                            ", ".join(missing),
                        )
                    )
        if problems:
            raise Exception("Incomplete formulae:\n" + "\n".join(problems))

    def run(self) -> ExportRsp:
        """
        Initial run, basically just create the job, after permission check.
        """
        project_ids = [a_project.projid for a_project in self.collection.projects]
        logger.info("---------- verify collection permission -----------")
        PermissionConsistentProjectSet(
            self.session, project_ids
        ).can_be_administered_by(self.current_user_id)
        logger.info("---------- verify collection access -----------")
        if self.the_collection.is_private:
            detail = (
                DETAIL_EXPORT_PREVENTED
                + " "
                + DETAIL_ONE_OR_MORE_PRIVATE
                + ": "
                + ", ".join(
                    [
                        prj.title + "(" + str(prj.projid) + ")"
                        for prj in self.collection.projects
                        if (prj.access == AccessLevelEnum.PRIVATE.value)
                    ]
                )
            )
            raise HTTPException(status_code=422, detail=detail)
        logger.info("---------- create job -----------")
        # Security OK, create pending job
        self.create_job(self.JOB_TYPE, self.current_user_id)
        ret = ExportRsp(job_id=self.job_id)
        return ret

    def do_background(self) -> None:
        """
        Background part of the job.
        """
        with LogsSwitcher(self):
            self.do_export()

    def do_export(self) -> None:
        # Security check
        # Do the job
        logger.info("------------ starting --------------")
        self._check_darwincore_formulae()
        # Update DB statistics to ensure correctness of geo in produced output
        self.update_db_stats()
        # 2 taxonomic mappings/spaces need to be used
        self.compute_taxo_spaces()
        # Build metadata with what comes from the collection
        meta, institution_code = self.build_meta()
        if meta is None:
            # If we can't have meta there has to be reasons
            assert len(self.errors) > 0
            self.set_job_result(self.errors, {"wrns": self.warnings})
            return
        # Create a container
        arch = DwC_Archive(
            DatasetMetadata(meta, self.extra_xml),
            self.temp_for_jobs.base_dir_for(self.job_id) / self.DWC_ZIP_NAME,
        )
        # Add data from DB
        self.fill_archive(arch, institution_code)

        # OK we issue warning in case of individual issue, but if there is no content at all
        # then it's an _error_.
        if (
            arch.events.count() == 0
            and arch.occurrences.count() == 0
            and arch.emofs.count() == 0
        ):
            self.errors.append(
                "No content produced."
                " See previous warnings or check the presence of samples in the projects"
            )
        else:
            # Produce the zip
            arch.build()
            self.log_stats()
        logger.info("------------ produce zip -------------- %s", self.DWC_ZIP_NAME)
        done_infos = {
            "collection_id": self.collection.id,
            "out_file": self.DWC_ZIP_NAME,
        }
        infotaxonomy = {
            "taxonomy": {
                "rename_occurrence": self.computations_occurrence,
                "rename_emof": self.computations_emof,
                "taxonomy_coverage": {
                    str(k): str(v.id) for k, v in self.coverage_taxa.items()
                },
            }
        }
        done_infos.update(infotaxonomy)

        logger.info(
            "------------------ taxonomy renames --------------- %s",
            json.dumps(infotaxonomy),
        )
        done_infos.update({"wrns": self.warnings})
        self.set_job_result(self.errors, infos=done_infos)

    @staticmethod
    def note_present_occurrences(
        event_id: str,
        written: Iterable[WoRMSAggregT],
        presence: PresenceT,
    ) -> None:
        """
        Remember, for the absent pass, which WoRMS taxa got a 'present' occurrence record in the sample,
        under which occurrenceIDs, and a collection-wide representative EcoTaxa taxon per WoRMS taxon.
        """
        lsids_per_sample, occ_ids_per_sample, lsid_repr = presence
        lsids = lsids_per_sample.setdefault(event_id, set())
        occ_ids = occ_ids_per_sample.setdefault(event_id, set())
        for an_aggreg in written:
            for a_lsid, (occurrence_id, aggreg_for_lsid, worms) in an_aggreg.items():
                lsids.add(a_lsid)
                occ_ids.add(occurrence_id)
                if a_lsid not in lsid_repr:
                    lsid_repr[a_lsid] = (aggreg_for_lsid.taxo_id, worms)

    @staticmethod
    def compute_absent_occurrences(
        presence: PresenceT,
        warnings: List[str],
    ) -> List[Tuple[str, OccIDT, WoRMSBO]]:
        """
        Return (event_id, occurrence_id, worms) for each WoRMS taxon seen in the collection
        but without any 'present' occurrence record in the sample.
        Comparison is done per WoRMS taxon, as 'present' records are one per WoRMS taxon,
        possibly grouping several EcoTaxa taxa, and come from both occurrence & eMoF recasts.
        """
        lsids_per_sample, occ_ids_per_sample, lsid_repr = presence
        # Work with the representative EcoTaxa IDs, which are used for building occurrence IDs
        lsid_for_taxo = {taxo_id: a_lsid for a_lsid, (taxo_id, _w) in lsid_repr.items()}
        all_taxa: ClassifIDSetT = set(lsid_for_taxo.keys())
        ret = []
        for an_event_id, present_lsids in lsids_per_sample.items():
            present_taxa = {lsid_repr[a_lsid][0] for a_lsid in present_lsids}
            written_ids = occ_ids_per_sample[an_event_id]
            for a_missing_id in all_taxa.difference(present_taxa):
                occurrence_id = an_event_id + "_" + str(a_missing_id)
                if occurrence_id in written_ids:
                    # Should not happen, but never issue 2 records with the same ID
                    warnings.append(
                        "Absent occurrence %s not produced, its ID is already used"
                        % occurrence_id
                    )
                    continue
                worms = lsid_repr[lsid_for_taxo[a_missing_id]][1]
                ret.append((an_event_id, occurrence_id, worms))
        return ret

    def add_absent_occurrences(self, presence: PresenceT, arch: DwcArchive) -> None:
        """
        Second pass, occurrence creations for absent taxa.
        """
        # For what's missing, issue an 'absent' record
        for an_event_id, occurrence_id, worms in self.compute_absent_occurrences(
            presence, self.warnings
        ):
            occ = DwC_Occurrence(
                eventID=an_event_id,
                occurrenceID=occurrence_id,
                scientificName=worms.name,  # ETS stores scientificname as name,
                scientificNameID=get_scientific_name_id(worms),
                kingdom=worms.kingdom,
                occurrenceStatus=OccurrenceStatusEnum.absent,
                basisOfRecord=BasisOfRecordEnum.machineObservation,
            )
            arch.occurrences.add(occ)

    @staticmethod
    def organisation_to_eml_person(an_org: Organization) -> EMLPerson:
        # an_org name for the moment - then will be edmo data in directories field
        return EMLPerson(organizationName=an_org.name)

    @staticmethod
    def split_person_name(full_name: Optional[str]) -> Tuple[Optional[str], str]:
        """
        The given name and surname from a stored "given name surname", capitalized. A single word is the
        surname, EML individualName requires it, the given name is optional. "" surname for no name.
        e.g. "JEAN DUPONT" -> ("Jean", "Dupont"), "Jean de la Fontaine" -> ("Jean", "De La Fontaine"),
        "Dupont" -> (None, "Dupont")
        """
        words = (full_name or "").split()
        if len(words) == 0:
            return None, ""
        if len(words) == 1:
            return None, DarwinCoreExport.capitalize_name(words[0])
        return DarwinCoreExport.capitalize_name(
            words[0]
        ), DarwinCoreExport.capitalize_name(" ".join(words[1:]))

    @staticmethod
    def capitalize_name(name: str) -> str:
        """
        e.g. JEAN -> Jean
        but as well JEAN-MARC -> Jean-Marc
        and even FOo--BAR -> Foo--Bar
        """
        return "".join([a_word.capitalize() for a_word in re.split(r"(\W+)", name)])

    @staticmethod
    def user_to_eml_person(
        user: Optional[User], for_messages: str
    ) -> Tuple[Optional[EMLPerson], List[str], List[str]]:
        """
        Build & return an EMLPerson entity from a DB User one.
        """
        problems: List[str] = []
        warnings: List[str] = []
        ret = None

        if user is None:
            problems.append("No %s at all" % for_messages)
            return ret, problems, warnings

        if not user.organisation:
            problems.append(
                "%s user '%s' has no organization." % (for_messages, user.name)
            )
        else:
            orgacr = CollectionBO.acronym_in_name(user.organisation.strip())
            if orgacr is None:
                warnings.append(
                    "Cannot determine short organization from %s org: '%s' (need at least a - or () )."
                    % (for_messages, user.organisation)
                )

                # return ret, problems

            orgname = user.organisation.strip().split("-")[:-1]
            orgname = [o.strip() for o in orgname]
            organization = " - ".join(orgname)
            if orgacr is not None:
                organization += " (" + orgacr.strip() + ")"
        # TODO: Organization should fit from https://edmo.seadatanet.org/search

        name, sur_name = DarwinCoreExport.split_person_name(user.name)
        if sur_name == "":
            problems.append("No name for %s." % for_messages)
        try:
            country = countries_by_name[user.country]
        except KeyError:
            problems.append(
                "Unknown country name for %s: %s." % (for_messages, user.country)
            )
        else:
            country_name = country["alpha_2"]

        if len(problems) == 0:
            # noinspection PyUnboundLocalVariable
            ret = EMLPerson(
                organizationName=organization,
                givenName=name,
                surName=sur_name,
                country=country_name,
            )
            # Optional but useful field
            if "@" in user.email:
                ret.electronicMailAddress = user.email
        return ret, problems, warnings

    @staticmethod
    def eml_person_to_associated_person(
        in_model: EMLPerson, role: str
    ) -> EMLAssociatedPerson:
        return EMLAssociatedPerson(
            organizationName=in_model.organizationName,
            givenName=in_model.givenName,
            surName=in_model.surName,
            country=in_model.country,
            role=role,
        )

    MIN_ABSTRACT_CHARS = 256
    """ Minimum size of a 'quality' abstract """
    MIN_CITATION_CHARS = 128
    MAX_ABSTRACT_CHARS = 1000
    """ Maximum size of a 'quality' description """
    """ Minimum size of a 'quality' citation """
    OK_LICENSES = [LicenseEnum.CC0, LicenseEnum.CC_BY, LicenseEnum.CC_BY_NC]

    def build_meta(self) -> Tuple[Optional[EMLMeta], str]:
        """
        Various queries/copies on/from the projects for getting metadata.
        Also extract the institutionCode from the collection.
        """
        identifier = EMLIdentifier(
            packageId=self.the_collection.external_id,
            system=self.the_collection.external_id_system,
        )

        title = EMLTitle(title=self.the_collection.title)

        creators: List[EMLPerson] = []
        creators_by_id: Dict[str, Any] = {
            str(a_user.id) + "_u": a_user
            for a_user in self.the_collection.creator_users
        }
        creators_by_id.update(
            {
                str(an_org.id) + "_o": an_org
                for an_org in self.the_collection.creator_organisations
            }
        )
        for an_id in self.the_collection.display_order[creators_key]:
            a_creator = creators_by_id[an_id]
            if an_id[-1] == user_order_type:
                person, errs, wrns = self.user_to_eml_person(
                    a_creator, "creator '%s'" % a_creator.name
                )
                if len(wrns):
                    self.warnings.extend(errs)
                if len(errs):
                    self.warnings.extend(errs)
                else:
                    assert person is not None
                    creators.append(person)
            else:
                creators.append(self.organisation_to_eml_person(a_creator))

        associates: List[EMLAssociatedPerson] = []
        associates_by_id: Dict[str, Any] = {
            str(a_user.id) + "_u": a_user
            for a_user in self.the_collection.associate_users
        }
        associates_by_id.update(
            {
                str(an_org.id) + "_o": an_org
                for an_org in self.the_collection.associate_organisations
            }
        )
        for an_id in self.the_collection.display_order[associates_key]:
            an_associate = associates_by_id[an_id]
            if an_id[-1] == user_order_type:
                person, errs, wrns = self.user_to_eml_person(
                    an_associate, "associated person %d" % an_associate.id
                )
                if len(wrns):
                    self.warnings.extend(wrns)
                if len(errs):
                    self.warnings.extend(errs)
                else:
                    assert person is not None
                    associates.append(
                        self.eml_person_to_associated_person(person, ROLE_FOR_ASSOCIATE)
                    )
            else:
                person_from_org = self.organisation_to_eml_person(an_associate)
                role = ROLE_FOR_ASSOCIATE
                if an_associate == self.the_collection.code_provider_organization:
                    role = ROLE_FOR_CUSTODIAN
                associates.append(
                    self.eml_person_to_associated_person(person_from_org, role)
                )
        distributor = self.distributor()
        if distributor is not None:
            associates.append(distributor)
        if len(creators) == 0:
            self.errors.append(
                "No valid data creator (user or organisation) found for EML metadata."
            )
        contact, errs, wrns = self.user_to_eml_person(
            self.the_collection.contact_user, "contact"
        )
        if contact is None:
            self.errors.append("No valid contact user found for EML metadata.")
            self.warnings.extend(errs)
        if len(wrns):
            self.warnings.extend(wrns)
        provider, errs, wrns = self.user_to_eml_person(
            self.the_collection.provider_user, "provider"
        )
        if provider is None:
            self.errors.append(
                "No valid metadata provider user found for EML metadata."
            )
            self.warnings.extend(errs)
        if len(wrns):
            self.warnings.extend(wrns)

        publication_date = now_time().date().isoformat()
        # the abstract appears as description in the ITP but it is the abstract field of the collection
        abstract = self.the_collection.abstract
        if not abstract:
            self.errors.append("Collection 'abstract' field is empty")
        elif len(abstract) < self.MIN_ABSTRACT_CHARS:
            self.errors.append(
                "Collection 'abstract' field is too short (%d chars) to make a good EMLMeta abstract. Minimum is %d"
                % (len(abstract), self.MIN_ABSTRACT_CHARS)
            )
        elif len(abstract) > self.MAX_ABSTRACT_CHARS:
            self.errors.append(
                "Collection 'abstract' field is too long (%d chars) to make a good EMLMeta abstract. Maximum is %d"
                % (len(abstract), self.MAX_ABSTRACT_CHARS)
            )
        citation = self.the_collection.citation
        if not citation:
            self.errors.append("Collection 'citation' field is empty")
        # elif len(citation) < self.MIN_CITATION_CHARS:
        #    self.errors.append(
        #        "Collection 'citation' field is too short (%d chars) to make a good EMLMeta citation. Minimum is %d"
        #        % (len(citation), self.MIN_CITATION_CHARS)
        #    )
        # the description is the collection description field and is stored in EML additional_info
        description = self.the_collection.description
        # temporary add description in additional_info
        additional_info = description  # Just to see if it goes through QC
        # additional_info = """  marine, harvested by iOBIS.
        # The OOV supported the financial effort of the survey.
        # We are grateful to the crew of the research boat at OOV that collected plankton during the temporal survey."""

        coll_license: LicenseEnum = cast(LicenseEnum, self.the_collection.license)
        if coll_license not in self.OK_LICENSES:
            self.errors.append(
                "Collection license should be one of %s to be accepted, not %s."
                % (self.OK_LICENSES, coll_license)
            )
        else:
            lic_url = DataLicense.EXPORT_EXPLANATIONS[coll_license] + "legalcode"
            lic_txt = DataLicense.NAMES[coll_license]
            lic_txt = lic_txt.replace("International Public ", "")
            # ipt.gbif.org does not find the full license name, so adjust a bit
            version = "4.0"
            if version in lic_txt:
                lic_txt = lic_txt.replace(
                    version, "(%s) " % DataLicense.SHORT_NAMES[coll_license] + version
                )
            licence = (
                'This work is licensed under a <ulink url="%s"><citetitle>%s</citetitle></ulink>.'
                % (lic_url, lic_txt)
            )
        publisher = self.PUBLISHER_ECOTAXA
        # Preferably one of https://www.emodnet-biology.eu/contribute?page=list&subject=thestdas&SpColID=552&showall=1#P
        keywords = EMLKeywordSet(
            keywords=[
                "Plankton",
                "Imaging",
                "EcoTaxa",  # Not in list above
                # "Ligurian sea" TODO: Geo area?
                # TODO: ZooProcess (from projects)
            ],
            keywordThesaurus="GBIF Dataset Type Vocabulary: "
            "http://rs.gbif.org/vocabulary/gbif/dataset_type.xml",
        )

        now = now_time().replace(microsecond=0)
        meta_plus = EMLAdditionalMeta(dateStamp=now.isoformat(), citation=citation)

        coll_title = self.the_collection.title
        info_url = (
            "https://ecotaxa.obs-vlfr.fr/api/collections/by_title?q=%s"
            % quote_plus(coll_title)
        )

        if len(self.errors) != 0:
            # Exit early, in case of problem, before moving to long operations
            return None, "?"

        # TODO: a marine regions substitute
        # Note: below can be very long for big projects
        min_lat, max_lat, min_lon, max_lon = ProjectBO.get_bounding_geo(
            self.session, self.the_collection.project_ids
        )
        geo_cov = EMLGeoCoverage(
            geographicDescription="See coordinates",
            westBoundingCoordinate=self.geo_to_txt(min_lon),
            eastBoundingCoordinate=self.geo_to_txt(max_lon),
            northBoundingCoordinate=self.geo_to_txt(min_lat),
            southBoundingCoordinate=self.geo_to_txt(max_lat),
        )

        # Note: below can be very long for big projects
        min_date, max_date = ProjectBO.get_date_range(
            self.session, self.the_collection.project_ids
        )
        time_cov = EMLTemporalCoverage(
            beginDate=timestamp_to_str(min_date), endDate=timestamp_to_str(max_date)
        )

        taxo_cov = self.get_taxo_coverage()

        # The research project
        # noinspection PyUnboundLocalVariable
        # project = EMLProject(title=the_collection.title,
        #                      personnel=[])  # TODO: Unsure about duplicated information with metadata
        # noinspection PyUnboundLocalVariable
        ret = EMLMeta(
            identifier=identifier,
            titles=[title],
            creators=creators,
            contacts=[contact],
            metadataProviders=[provider],
            associatedParties=associates,
            pubDate=publication_date,
            abstract=[abstract],
            description=[description],
            keywordSet=keywords,
            additionalInfo=additional_info,
            geographicCoverage=geo_cov,
            temporalCoverage=time_cov,
            taxonomicCoverage=taxo_cov,
            intellectualRights=licence,
            publisher=publisher,
            # project=project,
            maintenance="periodic review of origin data",
            maintenanceUpdateFrequency="unknown",  # From XSD
            additionalMetadata=meta_plus,
            informationUrl=info_url,
        )
        return ret, self.institution_code()

    @staticmethod
    def distributor() -> Optional[EMLAssociatedPerson]:
        """The organization hosting this EcoTaxa instance, if configured, as distributor of the dataset."""
        config = Config()
        name = config.get_dwca_distributor()
        if name is None:
            return None
        return EMLAssociatedPerson(
            organizationName=name,
            onlineUrl=config.get_server_url(),
            role=ROLE_FOR_DISTRIBUTOR,
        )

    def institution_code(self) -> str:
        """
        The institutionCode of the events: of the collection organization providing it, see institution_code.
        """
        org = self.the_collection.code_provider_organization
        if org is None:
            self.warnings.append(
                "No organization provides the institutionCode, it is left empty."
            )
            return ""
        code, source = institution_code(org)
        if source == InstitutionCodeSource.full_name:
            self.warnings.append(
                "No acronym found for organization '%s' (EDMO, ROR, name), institutionCode is its full name."
                % org.name
            )
        return code

    def get_taxo_coverage(self) -> List[EMLTaxonomicClassification]:
        """
        Taxonomic coverage is the list of taxa which can be found in the projects, regardless
        of their validation state.
        """
        ret: List[EMLTaxonomicClassification] = []
        # Coverage is from recast "space", the biggest one
        worms_targets = list(self.coverage_taxa.values())
        # Error out if nothing at all
        if len(worms_targets) == 0:
            self.errors.append(
                "Could not match in WoRMS _any_ classification in this project"
            )
            return ret
        # Produce the coverage
        produced = set()
        for a_worms_entry in sorted(worms_targets, key=lambda t: t.name):
            rank = a_worms_entry.rank
            value = a_worms_entry.name
            assert rank is not None, "No rank for %s" % str(a_worms_entry)
            tracked = (rank, value)
            if tracked not in produced:
                ret.append(
                    EMLTaxonomicClassification(taxonRankName=rank, taxonRankValue=value)
                )
                produced.add(tracked)
        return ret

    @staticmethod
    def geo_to_txt(lat_or_lon: float) -> str:
        # Round coordinates to ~ 110mm
        return "%.6f" % lat_or_lon

    @classmethod
    def _sample_ref_for_message(cls, sample: Sample) -> str:
        """Always include project number for humans, it will allow location of sample"""
        return "'%s' (in #%d)" % (sample.orig_id, sample.projid)

    def fill_archive(self, arch: DwC_Archive, institution_code: str) -> None:
        """
        Add DwC files into the archive: events, occurrences, eMoFs
            We produce sample-type events.
        """
        dataset_name = self.sanitize_title(self.the_collection.title)
        samples_in_several_prjs = self.the_collection.homonym_samples(self.ro_session)
        if len(samples_in_several_prjs) > 0:
            logger.info("Homonym samples: %s", samples_in_several_prjs)
        # What was written as 'present', per sample and per WoRMS taxon, for the absent pass
        presence: PresenceT = ({}, {}, {})
        nb_sample = 0
        sample_count = self._get_fast_count(self.the_collection.project_ids)
        progress_range = 99
        for a_prj_id in self.the_collection.project_ids:
            samples = Sample.get_orig_id_and_model(self.ro_session, prj_id=a_prj_id)
            a_sample: Sample
            events = arch.events
            for _unused, a_sample in samples.items():
                assert a_sample.latitude is not None and a_sample.longitude is not None
                prfx = (
                    str(a_prj_id) + "_"
                    if a_sample.orig_id in samples_in_several_prjs
                    else ""
                )
                event_id = prfx + a_sample.orig_id
                evt_type = RecordTypeEnum.sample
                summ = Sample.get_sample_summary(self.session, a_sample.sampleid)
                if summ[0] is None or summ[1] is None:
                    self.empty_samples.append(self._sample_ref_for_message(a_sample))
                    continue
                assert a_sample.latitude is not None and a_sample.longitude is not None
                evt_date = self.event_date(summ[0], summ[1])
                latitude = self.geo_to_txt(float(a_sample.latitude))
                longitude = self.geo_to_txt(float(a_sample.longitude))
                evt = DwC_Event(
                    eventID=event_id,
                    type=evt_type,
                    institutionCode=institution_code,
                    datasetName=dataset_name,
                    eventDate=evt_date,
                    decimalLatitude=latitude,
                    decimalLongitude=longitude,
                    minimumDepthInMeters=str(summ[2]),
                    maximumDepthInMeters=str(summ[3]),
                )
                events.add(evt)
                self.add_eMoFs_about_sample(
                    sample=a_sample, arch=arch, event_id=event_id
                )
                # Humans first :)
                added_occurences = self.add_occurrences_for_sample(
                    sample=a_sample, arch=arch, event_id=event_id, predicted=False
                )
                nb_added = len(added_occurences)
                by_ml_added_occurences: WoRMSAggregT = {}
                if self.include_predicted:
                    by_ml_added_occurences = self.add_occurrences_for_sample(
                        sample=a_sample, arch=arch, event_id=event_id, predicted=True
                    )
                    nb_added += len(by_ml_added_occurences)
                if nb_added == 0:
                    self.warnings.append(
                        "No occurrence added for sample %s"
                        % self._sample_ref_for_message(a_sample)
                    )
                nb_sample += 1

                if nb_sample % self.OCCURENCE_REPORT_EVERY == 0:
                    msg = "Occurences %d of max %d" % (nb_sample, sample_count)
                    logger.info(msg)
                    self.update_progress(
                        int(1 + progress_range / sample_count * nb_sample), msg
                    )
                # Taxa-level eMoFs
                added_emofs = self.add_occurrence_eMoFs_for_sample(
                    sample=a_sample,
                    arch=arch,
                    event_id=event_id,
                    predicted=False,
                    occurrences=added_occurences,
                )
                if self.include_predicted:
                    _ = self.add_occurrence_eMoFs_for_sample(
                        sample=a_sample,
                        arch=arch,
                        event_id=event_id,
                        predicted=True,
                        occurrences=by_ml_added_occurences,
                    )
                # Ensure EMOFs (in recast space) are also covered in occurrences (so far in raw space)
                self.cover_EMOF_in_occurrences(
                    arch, event_id, added_occurences, added_emofs
                )
                self.note_present_occurrences(
                    event_id,
                    (added_occurences, by_ml_added_occurences, added_emofs),
                    presence,
                )
                # Sample-level eMoFs
                self.add_instrument_eMoFs_about_sample(
                    sample=a_sample, arch=arch, event_id=event_id
                )

        # Loop over _absent_ data
        # For https://github.com/ecotaxa/ecotaxa_dev/issues/603
        # Loop over taxa which are in the collection but not in present sample
        if self.with_absent:
            self.add_absent_occurrences(presence, arch)

    nine_nine_re = re.compile("999+.0$")

    # noinspection PyPep8Naming
    def add_eMoFs_about_sample(
        self, sample: Sample, arch: DwC_Archive, event_id: str
    ) -> None:
        """
        Add eMoF instances, for given sample, i.e. event, into the archive.
        """
        # emof = SamplingSpeed(event_id, "2")
        # arch.emofs.add(emof)
        try:
            total_water_volume = SampleBO.get_computed_var(
                sample, DefaultVars.volume_sampled
            )
        except (TypeError, ValueError) as _e:
            pass
        else:
            if self.nine_nine_re.match(str(total_water_volume)):
                self.suspicious_vals.setdefault("total_water_volume", []).append(
                    str(total_water_volume)
                    + " in "
                    + self._sample_ref_for_message(sample)
                )
            # Add sampled water volume
            # 13/04/2021: Removed as it might give the impression that the individual count is
            # the number found inside the volume, when there is subsampling involved.
            # if total_water_volume > 0:
            #     arch.emofs.add(SampleVolumeInCubicMeters(event_id, str(total_water_volume)))

        # Get the net features from the sample
        try:
            net_type, net_mesh, net_surf = SampleBO.get_free_fields(
                sample,
                ["net_type", "net_mesh", "net_surf"],
                [str, float, float],
                ["", -1, -1],
            )
        except TypeError as e:
            self.warnings.append(
                "Could not extract sampling net name and features from sample %s: %s."
                % (self._sample_ref_for_message(sample), str(e))
            )
        else:
            ins = self.instrument_from_sample_fields(
                net_type, net_mesh, net_surf, event_id
            )
            if ins is None:
                self.unknown_nets.setdefault(net_type, []).append(
                    self._sample_ref_for_message(sample)
                )
            else:
                arch.emofs.add(ins)
            # Produce net traits even if no net
            arch.emofs.add(SamplingNetMeshSizeInMicrons(event_id, str(net_mesh)))
            arch.emofs.add(
                SampleDeviceApertureAreaInSquareMeters(event_id, str(net_surf))
            )

    # The nets in dataset but no official BODC definition
    bodc_unknown_nets = {
        "jb": "Juday-Bogorov net",
        "regent": "Regent net",
        "rg": "Regent net",
    }

    @staticmethod
    def instrument_from_sample_fields(
        net_type: Any, net_mesh: Any, net_surf: Any, event_id: str
    ) -> SamplingInstrumentName | None:
        if net_type == "bongo":
            # TODO: There could be more specific, a dozen of bongos are there:
            #  http://vocab.nerc.ac.uk/collection/L22/current/
            return SamplingInstrumentName(
                event_id,
                "Bongo net",
                "http://vocab.nerc.ac.uk/collection/L22/current/NETT0176/",
            )
        elif net_type == "wp2":
            if net_mesh == 200 and net_surf == 0.25:  # 0.2 mm
                return SamplingInstrumentName(
                    event_id,
                    "WP-2 net",
                    "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0979/",
                )
            else:
                return SamplingInstrumentName(
                    event_id,
                    "WP-2-style net",
                    "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0980/",
                )
        elif net_type == "multinet":
            return SamplingInstrumentName(
                event_id,
                "multinet",
                "http://vocab.nerc.ac.uk/collection/L05/current/68/",
            )
        elif net_type in DarwinCoreExport.bodc_unknown_nets:
            # Quoting RP from VLIZ: "In case you can’t find a term in BODC, we recommend to leave
            # the measurementValueID field empty until BODC has created that term, instead of populating it
            # with more generic terms such as “plankton nets” in order to not mask the “issue (lack a suitable term)”.
            # Also measurementValue would be “Regent net” and “Juday-Bogorov net” respectively
            value = DarwinCoreExport.bodc_unknown_nets[net_type]
            return SamplingInstrumentName(event_id, value, "")
        return None

    def _get_fast_count(self, project_ids: ProjectIDListT) -> int:
        # Get a fast count of the maximum of what to do
        count_sql = text(
            "SELECT COUNT(*) FROM samples WHERE projid IN :prjs"
        ).bindparams(bindparam("prjs", expanding=True))
        res = self.ro_session.execute(
            count_sql,
            {"prjs": tuple(project_ids)},
        )
        sample_count = res.one()[0]
        return sample_count

    @lru_cache(maxsize=50)
    def _get_instrument_url_and_label(
        self, project: Project
    ) -> Optional[Tuple[str, str]]:
        """Cache projects' instrument URL, and looked up label"""
        url = project.instrument.bodc_url
        if url is None:
            self.warnings.append(
                "Project %s instrument does not have an associated BODC term."
                % (project.projid,)
            )
            return None
        label = NERCFetcher.get_preferred_name(url)
        return url, label

    def add_instrument_eMoFs_about_sample(
        self, sample: Sample, arch: DwC_Archive, event_id: str
    ) -> None:
        """
        Add imaging instrument eMoF. Unsure at which level the event should be, so kept separated.
        """
        instrument_url_and_label = self._get_instrument_url_and_label(sample.project)
        if instrument_url_and_label is not None:
            ins = AnalyticalInstrumentName(
                event_id=event_id,
                value_id=instrument_url_and_label[0],
                value=instrument_url_and_label[1],
            )
            arch.emofs.add(ins)

    @classmethod
    def _aggregate_for_sample(
        cls,
        ro_session: Session,
        sample: Sample,
        recast_occurrences: TaxoRemappingT,
        with_computations: List[SciExportTypeEnum],
        formulae: Dict[str, str],
        predicted: bool,
        warnings: List[str],
    ) -> Dict[ClassifIDT, SampleAggregForTaxon]:
        """
        :param sample: The Sample for which computations needs to be done.
        :param with_computations: Computations to do.
        :param morpho2phylo: The Morpho taxa to their nearest Phylo parent.

        Do the aggregations for the given sample for each taxon and return them.
        They will become emofs if used from DWC:
            - 'Abundance' -> CountOfBiologicalEntity -> count of objects group by taxon
            - 'Concentration' -> AbundancePerUnitVolumeOfTheWaterBody
                -> sum(individual_concentration) group by taxon
                    with individual_concentration = 1 / subsample_coef / total_water_volume
            - 'Biovolume' -> BiovolumeOfBiologicalEntity -> sum(individual_biovolume) group by taxon
                with individual_biovolume = individual_volume / subsample_coef / total_water_volume
        The abundance can always be computed. The 2 other ones depend on availability of values
            for the project and the configuration variable.
        """
        # We return all _per taxon_.
        ret: Dict[ClassifIDT, SampleAggregForTaxon] = {}

        # The source data. Note: I know it could be simplified by passing the 'P' or 'V' filter.
        if predicted:
            object_set = CommonObjectSets.predictedInSample(ro_session, sample)
        else:
            object_set = CommonObjectSets.validatedInSample(ro_session, sample)

        # Abundances, 'simple' count but eventually with remapping
        counts = cls.abundances_for_sample(
            ro_session, object_set, recast_occurrences, warnings
        )

        for a_count in counts:
            txo_id, count = a_count["txo_id"], a_count["count"]
            ret[txo_id] = SampleAggregForTaxon(txo_id, count, None, None)

        if SciExportTypeEnum.concentrations in with_computations:
            # Enrich with concentrations
            concentrations = cls.concentrations_for_sample(
                ro_session,
                formulae,
                object_set,
                recast_occurrences,
                warnings,
            )
            conc_wrn_txos = []
            for a_conc in concentrations:
                txo_id, conc = a_conc["txo_id"], a_conc["conc"]
                if conc == conc:  # not-a-NaN test
                    ret[txo_id].concentration = conc
                else:
                    conc_wrn_txos.append(txo_id)
            if len(conc_wrn_txos) > 0:
                wrn = "Sample {} taxo(s) #{}: Computed concentration is NaN, input data is missing or incorrect"
                wrn = wrn.format(cls._sample_ref_for_message(sample), conc_wrn_txos)
                warnings.append(wrn)

        if SciExportTypeEnum.biovols in with_computations:
            # Enrich with biovolumes, note that we need previous formulae for scaling
            biovolumes = cls.biovolumes_for_sample(
                ro_session,
                formulae,
                object_set,
                recast_occurrences,
                warnings,
            )
            biovol_wrn_txos = []
            for a_biovol in biovolumes:
                txo_id, biovol = a_biovol["txo_id"], a_biovol["biovol"]
                if biovol == biovol:  # NaN test
                    ret[txo_id].biovolume = biovol
                else:
                    biovol_wrn_txos.append(txo_id)
            if len(biovol_wrn_txos) > 0:
                wrn = "Sample {} taxo(s) #{}: Computed biovolume is NaN, input data is missing or incorrect"
                wrn = wrn.format(cls._sample_ref_for_message(sample), biovol_wrn_txos)
                warnings.append(wrn)

        return ret

    @classmethod
    def abundances_for_sample(
        cls,
        ro_session: Session,
        obj_set: DescribedObjectSet,
        morpho2phylo: TaxoRemappingT,
        warnings: List[str],
    ) -> List[Dict[str, Any]]:
        """
        Compute abundances (count) for given sample.
        No zero count is produced, so this also acts like a "present" filter.
        """
        aug_qry = ObjectSetQueryPlus(obj_set)
        aug_qry.remap_categories(morpho2phylo)
        aug_qry.add_selects(["txo.id", aug_qry.COUNT_STAR])
        aug_qry.set_aliases(
            {"txo.id": "txo_id", aug_qry.COUNT_STAR: "count"}
        ).set_grouping(ResultGrouping.BY_TAXO)
        return aug_qry.get_result(ro_session, lambda e: warnings.append(e))

    @classmethod
    def concentrations_for_sample(
        cls,
        ro_session: Session,
        formulae: Dict[str, str],
        obj_set: DescribedObjectSet,
        morpho2phylo: TaxoRemappingT,
        warnings: List[str],
    ) -> List[Dict[str, Any]]:
        """
        Compute concentration of each taxon for given sample.
        """
        aug_qry = ObjectSetQueryPlus(obj_set)
        aug_qry.remap_categories(morpho2phylo)
        aug_qry.set_formulae(formulae)
        sum_formula = "sql_count/subsample_coef/total_water_volume"
        aug_qry.set_aliases(
            {
                "txo.id": "txo_id",
                "acq.acquisid": "acq_id",
                aug_qry.COUNT_STAR: "sql_count",
                sum_formula: "conc",
            }
        )
        aug_qry.add_selects(["txo.id", "acq.acquisid"]).set_grouping(
            ResultGrouping.BY_SUBSAMPLE_AND_TAXO
        )
        aug_qry.aggregate_with_computed_sum(
            sum_formula, Vocabulary.concentrations, Units.number_per_cubic_metre
        )
        return aug_qry.get_result(ro_session, lambda e: warnings.append(e))

    @classmethod
    def biovolumes_for_sample(
        cls,
        ro_session: Session,
        formulae: Dict[str, str],
        obj_set: DescribedObjectSet,
        morpho2phylo: TaxoRemappingT,
        warnings: List[str],
    ) -> List[Dict[str, Any]]:
        """
        Compute biovolume of each taxon for given sample.
        """
        aug_qry = ObjectSetQueryPlus(obj_set)
        aug_qry.remap_categories(morpho2phylo)
        aug_qry.set_formulae(formulae)
        sum_formula = "individual_volume/subsample_coef/total_water_volume"
        aug_qry.set_aliases({"txo.id": "txo_id", sum_formula: "biovol"})
        aug_qry.add_selects(["txo.id"]).aggregate_with_computed_sum(
            sum_formula, Vocabulary.biovolume, Units.cubic_millimetres_per_cubic_metre
        )
        aug_qry.set_grouping(ResultGrouping.BY_TAXO)
        return aug_qry.get_result(ro_session, lambda e: warnings.append(e))

    def add_occurrences_for_sample(
        self, sample: Sample, arch: DwC_Archive, event_id: str, predicted: bool
    ) -> WoRMSAggregT:
        """
        Add DwC occurrences, for given sample, into the archive.
        A single line per WoRMS taxon, for each taxon having at least one object.
        If 'predicted' is set, do the counts on predicted (but not validated) objects.
            Otherwise, use human-validated objects.
        """
        aggregs = self._aggregate_for_sample(
            ro_session=self.ro_session,
            sample=sample,
            recast_occurrences=self.computations_occurrence,
            with_computations=[SciExportTypeEnum.abundances],
            # SciExportTypeEnum.abundances is needed for production of per aphia_id in present def.
            formulae=dict(),  # Nothing to compute
            predicted=predicted,
            warnings=self.warnings,
        )
        mapping: Dict[ClassifIDT, WoRMSBO] = {}
        for k, v in self.computations_occurrence.items():
            if v is not None:
                mapping.update({int(k): self.coverage_taxa[v]})

        by_abundance_desc, not_found = self._occurrences_from_aggregations(
            aggregs, mapping, event_id, predicted, self.warnings
        )
        for an_id in not_found:
            # Mapping failed, count how many of them
            if an_id in self.ignored_count:
                self.ignored_count[an_id] += aggregs[an_id].abundance
            else:
                # Sanity check, there should be no morpho left
                # TODO: Not relevant anymore, find another sanity check (e.g. no dest is a source?)
                # if self.auto_morpho:
                #     assert an_id not in self.morpho2phylo
                self.ignored_morpho += aggregs[an_id].abundance

        # Loop over WoRMS taxa
        for a_lsid, for_lsid in by_abundance_desc.items():
            occurrence_id, aggreg_for_lsid, worms = for_lsid
            self.produced_count += aggreg_for_lsid.abundance
            occ = DwC_Occurrence(
                eventID=event_id,
                occurrenceID=occurrence_id,
                # Below is better as an EMOF @see CountOfBiologicalEntity
                # individualCount=individual_count,
                scientificName=worms.name,  # scientificname,
                scientificNameID=get_scientific_name_id(worms),
                kingdom=worms.kingdom,
                occurrenceStatus=OccurrenceStatusEnum.present,
                basisOfRecord=BasisOfRecordEnum.machineObservation,
            )
            if self.include_predicted:
                # TODO: More in record depends on the status (validated or just predicted),
                #  not just identificationVerificationStatus
                # @see https://github.com/ecotaxa/ecotaxa_front/issues/764#issuecomment-1420324532
                verif_status = (
                    IdentificationVerificationEnum.predictedByMachine
                    if predicted
                    else IdentificationVerificationEnum.validatedByHuman
                )
                occ.identificationVerificationStatus = verif_status
            arch.occurrences.add(occ)
        return by_abundance_desc

    @staticmethod
    def _occurrences_from_aggregations(
        aggregs: Dict[ClassifIDT, SampleAggregForTaxon],
        phylo2worms: Dict[ClassifIDT, WoRMSBO],
        event_id: str,
        predicted: bool,
        warnings: List[str],
    ) -> Tuple[WoRMSAggregT, ClassifIDSetT]:
        """Mix aggregations from a set of EcoTaxa taxa and produce data for the equivalent DwCA record."""
        # Group by lsid, which is mostly an aphia_id, in order to have a single occurrence line even if several taxa
        # map to same WoRMS.
        by_lsid: WoRMSAggregT = {}
        not_found: ClassifIDSetT = set()
        for an_id, an_aggreg in sorted(
            aggregs.items(), reverse=True
        ):  # The order influences composition output
            assert an_aggreg is not None, "Unexpected None aggreg' in %s" % str(aggregs)
            worms = phylo2worms.get(an_id)
            if worms is None:
                not_found.add(an_id)
                continue
            worms_lsid = str(worms.aphia_id)
            assert worms_lsid is not None
            if worms_lsid not in by_lsid:
                # Take the original taxo ID to build an occurrence ID
                # It's unique because it's based on the sample ID, and we append the taxon EcoTaxa ID
                occurrence_id = (
                    event_id + ("_P" if predicted else "") + "_" + str(an_id)
                )
                by_lsid[worms_lsid] = (occurrence_id, an_aggreg, worms)
            else:
                # Manage here the grouping, i.e. the mapping of _several_ EcoTaxa taxa to a _single_ Worms entry.
                # e.g. in jb20140319_72396_92230
                #      both 72396 (Diphyidae) and 92230 (Diphyidae>bract)
                #      become Diphyidae 135338 (https://www.marinespecies.org/aphia.php?p=taxdetails&id=135338)
                occurrence_id, aggreg_for_lsid, _worms = by_lsid[worms_lsid]
                # Accumulate aggregation
                try:
                    aggreg_for_lsid = aggreg_for_lsid + an_aggreg
                except AssertionError:
                    warnings.append(
                        "Cannot accumulate %s into %s for lsid %s"
                        % (str(an_aggreg), str(aggreg_for_lsid), worms_lsid)
                    )
                # Add the new taxon ID to complete the occurrence ID
                occurrence_id += "_" + str(an_id)
                by_lsid[worms_lsid] = (occurrence_id, aggreg_for_lsid, worms)

        # Sort for order predictability
        by_lsid_sorted = sorted(
            by_lsid.items(),
            key=lambda itm: (
                -itm[1][1].abundance,  # Aggreg abundance, desc
                itm[1][2].aphia_id,  # To disambiguate
            ),
        )
        ret = OrderedDict(by_lsid_sorted)
        # if "urn:lsid:marinespecies.org:taxname:104081" in ret:
        #     logger.info("ret:", ret)
        return ret, not_found

    def add_occurrence_eMoFs_for_sample(
        self,
        sample: Sample,
        arch: DwC_Archive,
        event_id: str,
        predicted: bool,
        occurrences: WoRMSAggregT,
    ) -> WoRMSAggregT:
        """
        Add DwC occurrence eMoFs, for given sample, into the archive. A single line per WoRMS taxon.
        Note: We're in recast-ed taxo "space".
        :param occurrences: The occurrences already produced for this sample & predicted flag.
            eMoFs for a WoRMS taxon present there reuse its occurrenceID, as the EcoTaxa IDs
            used for building the occurrenceID can differ b/w occurrence & eMoF recasts.
        If 'predicted' is set, do the computations on predicted (but not validated) objects.
        Otherwise, use human-validated objects.
        """
        aggregs = self._aggregate_for_sample(
            ro_session=self.ro_session,
            sample=sample,
            recast_occurrences=self.computations_emof,
            with_computations=self.with_computations,
            formulae=self.formulae_by_project[sample.projid],
            predicted=predicted,
            warnings=self.warnings,
        )

        mapping: Dict[ClassifIDT, WoRMSBO] = {}
        for k, v in self.computations_occurrence.items():
            if v is not None:
                mapping.update({int(k): self.coverage_taxa[v]})

        by_abundance_desc, not_found = self._occurrences_from_aggregations(
            aggregs,
            mapping,
            event_id,
            predicted,
            self.warnings,
        )

        # Loop over WoRMS taxa
        for a_lsid, for_lsid in by_abundance_desc.items():
            occurrence_id, aggreg_for_lsid, worms = for_lsid
            same_taxon_occ = occurrences.get(a_lsid)
            if same_taxon_occ is not None and same_taxon_occ[0] != occurrence_id:
                occurrence_id = same_taxon_occ[0]
                by_abundance_desc[a_lsid] = (occurrence_id, aggreg_for_lsid, worms)
            self.add_eMoFs_for_occurrence(
                arch=arch,
                event_id=event_id,
                occurrence_id=occurrence_id,
                values=aggreg_for_lsid,
            )
        return by_abundance_desc

    @staticmethod
    def round_but_no_zero(number: float, ndigits: int) -> float:
        while (ret := round(number, ndigits)) == 0:
            ndigits += 1
        return ret

    @staticmethod
    def add_eMoFs_for_occurrence(
        arch: DwC_Archive,
        event_id: str,
        occurrence_id: OccIDT,
        values: SampleAggregForTaxon,
    ) -> None:
        """
        Add eMoF instances, for given occurrence and existing values, into the archive.
        """
        cnt_emof = CountOfBiologicalEntity(
            event_id, occurrence_id, str(values.abundance)
        )
        arch.emofs.add(cnt_emof)
        if values.concentration is not None:
            value = DarwinCoreExport.round_but_no_zero(values.concentration, 6)
            emof = AbundancePerUnitVolumeOfTheWaterBody(
                event_id, occurrence_id, str(value)
            )
            arch.emofs.add(emof)
        if values.biovolume is not None:
            value = DarwinCoreExport.round_but_no_zero(values.biovolume, 6)
            emof2 = BiovolumeOfBiologicalEntity(event_id, occurrence_id, str(value))
            arch.emofs.add(emof2)

    @staticmethod
    def cover_EMOF_in_occurrences(
        arch: DwC_Archive,
        event_id: str,
        raw_occurrences: WoRMSAggregT,
        recast_occurrences: WoRMSAggregT,
    ):
        present_occ_ids = set([t[0] for t in raw_occurrences.values()])
        for a_lsid, for_lsid in recast_occurrences.items():
            occurrence_id, aggreg_for_lsid, worms = for_lsid
            if occurrence_id in present_occ_ids:
                continue
            occ = DwC_Occurrence(
                eventID=event_id,
                occurrenceID=occurrence_id,
                scientificName=worms.name,
                scientificNameID=get_scientific_name_id(worms),
                kingdom=worms.kingdom,
                occurrenceStatus=OccurrenceStatusEnum.present,
                basisOfRecord=BasisOfRecordEnum.machineObservation,
            )
            arch.occurrences.add(occ)

    @staticmethod
    def event_date(min_date: datetime.datetime, max_date: datetime.datetime) -> str:
        """
        Return a date range if dates are different, otherwise the date. Separator is "/"
        """
        if min_date != max_date:
            return timestamp_to_str(min_date) + "/" + timestamp_to_str(max_date)
        else:
            return timestamp_to_str(min_date)

    @staticmethod
    def sanitize_title(title: str) -> str:
        """
        So far, nothing.
        """
        return title

    def keep_stats(self, taxon_info: WoRMSBO, count: int) -> None:
        """
        Keep statistics per various entries.
        """
        assert taxon_info.rank is not None
        stats = self.stats_per_rank.setdefault(
            taxon_info.rank, {"cnt": 0, "nms": set()}
        )
        stats["cnt"] += count
        stats["nms"].add(taxon_info.name)

    def log_stats(self) -> None:
        not_produced = sum(self.ignored_count.values())
        self.warnings.append(
            "Stats: predicted:%d validated:%d produced to zip:%d not produced (M):%d not produced (P):%d"
            % (
                self.predicted_count,
                self.validated_count,
                self.produced_count,
                self.ignored_morpho,
                not_produced,
            )
        )
        if len(self.ignored_count) > 0:
            unmatched = []
            ids = list(self.ignored_count.keys())
            ids.sort(key=lambda i: self.ignored_count[i], reverse=True)
            for an_id in ids:
                unmatched.append(
                    str({self.ignored_count[an_id]: self.ignored_taxa[an_id]})
                )
            self.warnings.append(
                "Not produced due to non-match in WoRMS, format is {number:taxon}: %s"
                % ", ".join(unmatched)
            )
        if len(self.unknown_nets) > 0:
            for a_net, sample_ids in self.unknown_nets.items():
                self.warnings.append(
                    "Net type '%s' is not mapped to a BODC term. It is used in %s"
                    % (a_net, str(sample_ids))
                )
        if len(self.empty_samples) > 0:
            self.warnings.append("Empty samples found: %s" % str(self.empty_samples))
        if len(self.suspicious_vals) > 0:
            self.warnings.append(
                "Suspicious values found, format is (variable, values): %s"
                % str(self.suspicious_vals)
            )
        ranks_asc = sorted(self.stats_per_rank.keys())
        for a_rank in ranks_asc:
            logger.info(
                "rank '%s' stats %s", str(a_rank), self.stats_per_rank.get(a_rank)
            )

    def update_db_stats(self) -> None:
        """
        Refresh the database for aggregates.
        """
        project_ids = [a_project.projid for a_project in self.collection.projects]
        for a_project_id in project_ids:
            # Ensure the taxo stats are OK
            ProjectBO.update_taxo_stats(self.session, projid=a_project_id)
            # Ensure that the geography is OK propagated upwards from objects, for all projects inside the collection
            Sample.propagate_geo(self.session, prj_id=a_project_id)
            self.session.commit()
        a_stat: ProjectTaxoStats
        for a_stat in ProjectBO.read_taxo_stats(self.session, project_ids, []):
            self.validated_count += a_stat.nb_validated
            self.predicted_count += a_stat.nb_predicted

    def compute_taxo_spaces(self):
        """
        We have occurrence and emof  "spaces"
        """
        res = self.query_taxo_mapping(RecastOperation.dwca_export_occurrence)
        if res is None:
            msg = "Taxonomy renames is required. see Taxonomy recast"
            logger.error(msg)
            raise ValidationException(msg)
        full_renames_occurrence = res

        res = self.query_taxo_mapping(RecastOperation.dwca_export_emof)
        if res is None:
            full_renames_emof = full_renames_occurrence
        else:
            full_renames_emof = res
        # verify if new taxa where added to the collection
        keys = full_renames_occurrence.keys()
        self.validate_taxa_list_throw([int(k) for k in keys])
        emofkeys = full_renames_emof.keys()
        # complete list with id of values missing in occurrences and remove if not wanted in occurrence and not wanted in emof
        renames_occurrence = {
            k: v
            for k, v in full_renames_occurrence.items()
            if (v != 0 or not (k in emofkeys and full_renames_emof[k] == 0))
        }
        renames_emof = {
            k: v
            for k, v in full_renames_emof.items()
            if (v != 0 or not (k in keys and full_renames_occurrence[k] == 0))
        }
        # Args are serialized in JSON -> keys have become str and 0 val becomes None
        self.computations_occurrence = {
            int(k): v if v != 0 else None for k, v in renames_occurrence.items()
        }
        keys = self.computations_occurrence.keys()
        for v in renames_occurrence.values():
            if v != 0 and v not in keys:
                self.computations_occurrence.update({int(v): v})
        # complete list with id of values missing in occurrences keys
        self.computations_emof = {
            int(k): v if v != 0 else None for k, v in renames_emof.items()
        }
        emofkeys = self.computations_emof.keys()
        for v in renames_emof.values():
            if v != 0 and v not in emofkeys:
                self.computations_emof.update({int(v): v})
        coverage_taxa = list(self.computations_occurrence.copy().values())
        coverage_taxa.extend(list(self.computations_emof.copy().values()))

        self.coverage_taxa = WoRMSifier.do_wormsify(
            self.ro_session, list(set(coverage_taxa).difference({None}))
        )
        # Prepare warnings for non-matches

        for an_id in self.unreferenced_ids(
            list(set(self.coverage_taxa.keys())), list(set(coverage_taxa))
        ):
            taxon = self.session.get(Taxonomy, an_id)
            assert taxon is not None
            self.ignored_taxa[an_id] = (an_id, taxon.name)
            self.ignored_count[an_id] = 0

    def query_taxo_mapping(
        self,
        operation: RecastOperation,
    ) -> Optional[TaxoRemappingT]:
        res = TaxoRecastBO.query_recast(
            self.ro_session,
            self.current_user_id,
            self.collection.id,
            operation,
            True,
            for_update=False,
        ).all()
        if res is None or len(res) != 1:
            return None
        the_one: TaxoRecast = res[0]
        return json.loads(str(the_one.transforms))

    def get_worms_targets(self, recastids: List[int]) -> List[WoRMSBO]:
        taxa = TaxonBOSet(self.ro_session, recastids)
        targets: List[WoRMSBO] = [
            TaxoRecastBO.create_worms_bo(taxon) for taxon in taxa.as_list()
        ]
        return targets

    @staticmethod
    def unreferenced_ids(
        ids: Iterable[ClassifIDT], refids: Iterable[ClassifIDT]
    ) -> ClassifIDListT:
        """Return the taxa from ids, not known in self"""
        return [an_id for an_id in ids if an_id not in refids]

    def validate_taxa_list_throw(self, taxakeys: ClassifIDListT):
        usedtaxa = self._get_used_taxa()
        newtaxa = list(set(usedtaxa).difference(set(taxakeys)))
        if len(newtaxa) > 0:
            msg = (
                "Taxonomy renames is required. New taxa added since previous taxa renaming. %s "
                % " , ".join([str(k) for k in newtaxa])
            )
            logger.error(msg)
            raise ValidationException(msg)

    def _get_used_taxa(self) -> List[ClassifIDT]:
        # TODO: This could be expressed directly in a join in below query
        project_ids = [a_project.projid for a_project in self.collection.projects]
        # Fetch the used taxa in the projects
        taxo_qry = self.session.query(ProjectTaxoStat.id).distinct()
        taxo_qry = taxo_qry.filter(ProjectTaxoStat.nbr > 0)
        taxo_qry = taxo_qry.filter(ProjectTaxoStat.id > 0)  # Exclude unclassified
        taxo_qry = taxo_qry.filter(ProjectTaxoStat.projid.in_(project_ids))
        used_taxa = [an_id for an_id, in taxo_qry]
        return used_taxa
