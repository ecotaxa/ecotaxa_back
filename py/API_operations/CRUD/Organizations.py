# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2025  Picheral, Colin, Irisson (UPMC-CNRS)
#

from enum import Enum
from typing import Optional, List, Sequence, Tuple

from fastapi import HTTPException
from sqlalchemy import exists

from API_models.crud import OrganizationModel
from BO.Collection import CollectionBO, CollectionIDListT
from BO.Rights import RightsBO, NOT_AUTHORIZED, NOT_FOUND
from DB.Collection import CollectionOrgaRole, CollectionUserRole
from DB.User import (
    Organization,
    OrganizationIDListT,
    OrganizationIDT,
    PeopleOrganizationDirectory,
    Person,
    User,
    UserIDT,
)
from helpers.DynamicLogs import get_logger
from helpers.httpexception import (
    DETAIL_ALREADY_EXISTS,
    DETAIL_CANT_CHECK_VALIDITY,
)
from providers.EDMO import EDMOFetcher, EDMOOrganization
from providers.ROR import RORFetcher, ROROrganization
from .Users import UserService
from ..helpers.Service import Service
from ..helpers.UserValidation import ActivationType

logger = get_logger(__name__)

# Organization directories are comma-separated "<directory>:<code>", e.g. "edmo:1278"
DIRECTORIES_SEP = ","
EDMO_PREFIX = PeopleOrganizationDirectory.edmo.name + ":"
ROR_PREFIX = PeopleOrganizationDirectory.ror.name + ":"


def code_from_directories(directories: Optional[str], prefix: str) -> Optional[str]:
    """The code of the directory with this prefix, e.g. "edmo:", in directories, if any"""
    for an_entry in (directories or "").split(DIRECTORIES_SEP):
        an_entry = an_entry.strip()
        if an_entry.startswith(prefix) and an_entry[len(prefix) :] != "":
            return an_entry[len(prefix) :]
    return None


def directories_with(directories: Optional[str], prefix: str, code: str) -> str:
    """Directories with the reference of the directory with this prefix replaced or added,
    after the EDMO one if any, other ones kept"""
    entries = [
        an_entry.strip()
        for an_entry in (directories or "").split(DIRECTORIES_SEP)
        if an_entry.strip() and not an_entry.strip().startswith(prefix)
    ]
    pos = 1 if entries and entries[0].startswith(EDMO_PREFIX) else 0
    entries.insert(pos, prefix + code)
    return DIRECTORIES_SEP.join(entries)


def edmo_code_from_directories(directories: Optional[str]) -> Optional[int]:
    """The EDMO code in directories, if any"""
    code = code_from_directories(directories, EDMO_PREFIX)
    return int(code) if code is not None and code.isdigit() else None


def directories_with_edmo(directories: Optional[str], code: int) -> str:
    """Directories with the EDMO reference replaced or added, first, other ones kept"""
    return directories_with(directories, EDMO_PREFIX, str(code))


class InstitutionCodeSource(str, Enum):
    """Where the institution code of an organization comes from, see institution_code"""

    edmo = "EDMO acronym"
    ror = "ROR acronym"
    name = "acronym in the name"
    full_name = "full name"


def institution_code(org: Organization) -> Tuple[str, InstitutionCodeSource]:
    """
    The Darwin Core institutionCode of an organization: "A name (or acronym) in use by an institution".
    Its acronym from the directories it is referenced in (EDMO, then ROR), else an acronym at the end of its
    name, e.g. "... (IMEV)" or "... - IMEV", else its full name. Directories unavailable: as if they had none.
    """
    edmo_code = edmo_code_from_directories(org.directories)
    if edmo_code is not None:
        acronym = EDMOFetcher.get_acronym(edmo_code)
        if acronym:
            return acronym, InstitutionCodeSource.edmo
    ror_id = code_from_directories(org.directories, ROR_PREFIX)
    if ror_id is not None:
        acronym = RORFetcher.get_acronym(ror_id)
        if acronym:
            return acronym, InstitutionCodeSource.ror
    acronym = CollectionBO.acronym_in_name(org.name)
    if acronym is not None:
        return acronym, InstitutionCodeSource.name
    return org.name.strip(), InstitutionCodeSource.full_name


class OrganizationService(Service):
    """
    Basic CRUD API_operations on Guest
    """

    UPDATABLE_COLS = [
        Organization.name,
        Organization.directories,
    ]

    # check context to know if the email has to be verified

    def create_organization(
        self,
        current_user_id: Optional[UserIDT],
        new_org: OrganizationModel,
        token: Optional[str] = None,
    ) -> OrganizationIDT:
        # Must be a valid user, e.g. choosing one's organization in one's profile, or creating an account
        if current_user_id is not None:
            current_user: User = RightsBO.get_user_throw(
                self.ro_session, current_user_id
            )
            creator_email = current_user.email.lower()
            is_limited = not current_user.is_manager()
        else:
            creator_email = self._is_registering_throw(token).lower()
            is_limited = True
        # One new organization per account form: the ones created before and still unused are replaced
        unused = self._unused_orgs_of(creator_email) if is_limited else []
        # official name & code from EDMO when found there, else from ROR (for the moment)
        new_org, in_edmo = self._with_edmo(new_org)
        if not in_edmo:
            new_org = self._with_ror(new_org)
        # check valid org
        self._is_valid_org_throw(
            new_org,
            new_org.id,
            replaced_names=[an_org.name.lower() for an_org in unused],
        )
        for an_org in unused:
            logger.info("Unused organization replaced: '%s'", an_org.name)
            self.session.delete(an_org)
        # before the insert, which could reuse the name
        self.session.flush()
        organization = Organization()
        organization.creator_email = creator_email
        self.session.add(organization)
        cols_to_upd = self.UPDATABLE_COLS
        self._set_organization_row(
            new_org,
            organization,
            cols_to_upd=cols_to_upd,
        )
        return organization.id

    def update_organization(
        self,
        current_user_id: UserIDT,
        organization: OrganizationIDT,
        update_src: OrganizationModel,
    ) -> None:
        """
        Update an organization, who can be any organization of one of my collections if I'm an app manager.
        """
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        self._is_manager_throw(current_user)
        self._can_manage_organization_throw(current_user, organization)
        org_to_update: Optional[Organization] = self.session.get(
            Organization, organization
        )
        if org_to_update is None:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        self._is_valid_org_throw(update_src, org_to_update.id)
        cols_to_upd = self.UPDATABLE_COLS
        self._set_organization_row(
            update_src,
            org_to_update,
            cols_to_upd=cols_to_upd,
        )

    @staticmethod
    def _with_edmo(new_org: OrganizationModel) -> Tuple[OrganizationModel, bool]:
        """
        Look the organization up in EDMO: by its code if an EDMO reference is in its directories,
        else by its name. When found, use the official name and set the EDMO reference.
        If not found or EDMO is not reachable, the organization is left as is.
        Also returns whether it was found.
        """
        code = edmo_code_from_directories(new_org.directories)
        if code is not None:
            found = EDMOFetcher.get_by_code(code)
        else:
            by_name = EDMOFetcher.find_by_name(new_org.name)
            # Ambiguous names are left to the user
            found = by_name[0] if len(by_name) == 1 else None
        if found is None:
            return new_org, False
        logger.info(
            "Organization '%s' found in EDMO: %d '%s'",
            new_org.name,
            found.code,
            found.name,
        )
        return (
            new_org.model_copy(
                update={
                    "name": found.name,
                    "directories": directories_with_edmo(
                        new_org.directories, found.code
                    ),
                }
            ),
            True,
        )

    @staticmethod
    def _with_ror(new_org: OrganizationModel) -> OrganizationModel:
        """
        Look the organization up in ROR: by its id if a ROR reference is in its directories,
        else by its name. When found, use the official name and set the ROR reference.
        If not found or ROR is not reachable, the organization is left as is.
        """
        ror_id = code_from_directories(new_org.directories, ROR_PREFIX)
        found: Optional[ROROrganization]
        if ror_id is not None:
            found = RORFetcher.get_by_id(ror_id)
        else:
            by_name = RORFetcher.find_by_name(new_org.name)
            # Ambiguous names are left to the user
            found = by_name[0] if len(by_name) == 1 else None
        if found is None:
            return new_org
        logger.info(
            "Organization '%s' found in ROR: %s '%s'",
            new_org.name,
            found.ror_id,
            found.name,
        )
        return new_org.model_copy(
            update={
                "name": found.name,
                "directories": directories_with(
                    new_org.directories, ROR_PREFIX, found.ror_id
                ),
            }
        )

    def _limit_qry(self, current_user: User, qry):
        if not current_user.is_manager():
            collection_ids = CollectionBO.projects_managed_by(
                self.ro_session, current_user
            )
            qry = qry.join(CollectionUserRole.collection).filter(
                CollectionUserRole.collection_id.in_(collection_ids)
            )
        return qry

    def search(self, by_name: Optional[str]) -> List[Organization]:
        qry = self.ro_session.query(Organization)
        if by_name is not None:
            qry = qry.filter(Organization.name.ilike(by_name))
        else:
            return []
        return [a_rec for a_rec in qry]

    def search_edmo(
        self,
        current_user_id: Optional[UserIDT],
        name_part: str,
        token: Optional[str] = None,
    ) -> List[EDMOOrganization]:
        """
        Organizations in EDMO with a name containing name_part, for suggesting official ones.
        Needs a logged user, or the registration token of an unlogged user creating an account.
        """
        if current_user_id is not None:
            RightsBO.get_user_throw(self.ro_session, current_user_id)
        else:
            self._is_registering_throw(token)
        return EDMOFetcher.search(name_part)

    def search_ror(
        self,
        current_user_id: Optional[UserIDT],
        name_part: str,
        token: Optional[str] = None,
    ) -> List[ROROrganization]:
        """
        Organizations in ROR matching name_part, for suggesting official ones.
        Needs a logged user, or the registration token of an unlogged user creating an account.
        """
        if current_user_id is not None:
            RightsBO.get_user_throw(self.ro_session, current_user_id)
        else:
            self._is_registering_throw(token)
        return RORFetcher.search(name_part)

    def _is_registering_throw(self, token: Optional[str]) -> str:
        """
        check if unlogged user is creating an account, with the token received by email, return the email
        """
        if not token:
            raise HTTPException(status_code=403, detail=[NOT_AUTHORIZED])
        return UserService.registration_email_from_token_for(self.config, token)

    def _unused_orgs_of(self, creator_email: str) -> List[Organization]:
        """
        Organizations created by creator_email, which no person nor collection uses
        """
        qry = self.session.query(Organization).filter(
            Organization.creator_email == creator_email,
            ~exists().where(Person.organization_id == Organization.id),
            ~exists().where(CollectionOrgaRole.organization_id == Organization.id),
        )
        return qry.all()

    def list(
        self,
        current_user_id: UserIDT,
        ids: OrganizationIDListT,
        fields: str = "*summary",
    ) -> List[OrganizationModel]:
        """
        List all organizations, or some of them by their ids, if requester is manager.
        """
        # TODO use fields params
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        self._is_manager_throw(current_user)
        ret = []
        # for faster display in test
        # TODO query with a join on collection manager and current user plus collectionusersroles
        qry = self.ro_session.query(Organization)
        qry = self._limit_qry(current_user, qry)
        if len(ids) > 0:
            qry = qry.filter(Organization.id.in_(ids))
        for db_org in qry:
            org = OrganizationModel(
                id=db_org.id, name=db_org.name, directories=db_org.directories
            )
            ret.append(org)
        ret = sorted(ret, key=lambda d: d.name, reverse=True)
        return ret

    def _has_ident_org(self, organization: str) -> bool:
        """
        Check if the organization name exists
        """
        is_other: Optional[Organization] = (
            self.ro_session.query(Organization.name)
            .filter(Organization.name.ilike(organization))
            .scalar()
        )
        return is_other is not None

    def _set_organization_row(
        self,
        update_src: OrganizationModel,
        org_to_update: Organization,
        cols_to_upd: List,
    ):
        """
        common to add or update an organization
        """
        if len(cols_to_upd) == 0:
            return None
        for col in cols_to_upd:
            value = getattr(update_src, col.name)
            setattr(org_to_update, col.name, value)
        self.session.commit()
        if org_to_update.id != "":
            action = ActivationType.update.name
        else:
            action = ActivationType.create.name
        logger.info("Organization %s :  '%s'" % (action, update_src.name))

    def _is_valid_org_throw(
        self,
        mod_src: OrganizationModel,
        _id: int,
        replaced_names: Sequence[str] = (),
    ):
        # check if it's a valid name
        if mod_src.name.strip() == "":
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_CANT_CHECK_VALIDITY],
            )
        # check if another organization exists with the same name, apart from the ones being replaced
        has_same_name = self._has_ident_org(mod_src.name)
        if (
            has_same_name
            and _id != mod_src.name
            and mod_src.name.lower() not in replaced_names
        ):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_ALREADY_EXISTS],
            )

    def _is_manager_throw(self, user: User) -> CollectionIDListT:
        """
        check if current_user can admin guest
        """
        if not user.is_manager():
            collection_ids = CollectionBO.projects_managed_by(self.ro_session, user)
            if len(collection_ids) == 0:
                raise HTTPException(
                    status_code=403,
                    detail=[NOT_AUTHORIZED],
                )
            return collection_ids
        return []

    def _can_manage_organization_throw(self, user: User, organization: OrganizationIDT):
        """
        check if user can update organization name and directories (has to be creator_organizations or associates_organizations  in a collection managed by the user)
        """
        can_manage = CollectionBO.can_manage_organization(
            self.ro_session, user, organization
        )
        if not can_manage:
            raise HTTPException(
                status_code=403,
                detail=[NOT_AUTHORIZED],
            )
