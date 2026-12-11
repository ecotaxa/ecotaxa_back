# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Roles and privileges as data: which global actions a user's roles allow, how to set the
roles for a list of actions, and how to grant a privilege on a project.
Access decisions are taken by BO.AccessControl, which this module re-exports
Action, NOT_AUTHORIZED and NOT_FOUND from.
"""
from typing import Optional, List, Dict

from BO.AccessControl import Action, NOT_AUTHORIZED, NOT_FOUND
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import User, Role
from DB.helpers.ORM import Session
from .ProjectPrivilege import ProjectPrivilegeBO

__all__ = ["Action", "NOT_AUTHORIZED", "NOT_FOUND", "RightsBO", "ACTION_TO_PRIV"]

ACTION_TO_PRIV = {Action.ADMINISTRATE: ProjectPrivilegeBO.MANAGE}


class RightsBO(object):
    """
    Role and privilege data. Access decisions: BO.AccessControl.
    """

    @staticmethod
    def get_allowed_actions(user: User) -> List[Action]:
        ret = []
        if user.has_role(Role.APP_ADMINISTRATOR):
            # King of the world
            ret.extend(
                [
                    Action.CREATE_PROJECT,
                    Action.ADMINISTRATE_APP,
                    Action.ADMINISTRATE_USERS,
                    Action.CREATE_TAXON,
                ]
            )
        else:
            # Any user can create a project
            ret.append(Action.CREATE_PROJECT)
            if user.has_role(Role.USERS_ADMINISTRATOR):
                ret.append(Action.ADMINISTRATE_USERS)
            a_priv: ProjectPrivilege
            for a_priv in user.privs_on_projects:
                if a_priv.privilege == ProjectPrivilegeBO.MANAGE:
                    # If any is managed, OK for managing a bit of taxo
                    ret.append(Action.CREATE_TAXON)
                    break
        return ret

    @staticmethod
    def set_allowed_actions(user: User, actions: List[Action], all_roles: Dict):
        """Set roles so that list of actions is possible"""
        roles = set()
        for an_action in actions:
            if an_action == Action.ADMINISTRATE_USERS:
                roles.add(all_roles[Role.USERS_ADMINISTRATOR])
            elif an_action == Action.ADMINISTRATE_APP:
                roles.add(all_roles[Role.APP_ADMINISTRATOR])
        user.roles.clear()
        user.roles.extend(roles)

    @staticmethod
    def grant(
        session: Session,
        user: User,
        action: Action,
        prj: Project,
        extra: Optional[str] = None,
    ):
        """
        Grant the possibility to do this action on this project to this user.
        """
        privilege = ProjectPrivilege()
        privilege.privilege = ACTION_TO_PRIV[action]
        privilege.projid = prj.projid
        privilege.member = user.id
        privilege.extra = extra
        session.add(privilege)
