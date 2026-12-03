# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
from typing import Optional, ContextManager, TYPE_CHECKING

from sqlalchemy import event
from sqlalchemy.orm import Session

from DB.helpers.Connection import (
    Connection,
    check_sqlalchemy_version,
    DatabaseConnectionException,
    turn_localhost_for_docker,
)
from helpers.AppConfig import Config

if TYPE_CHECKING:
    from DB.Project import Project
    from DB.User import User


class BaseService(object):
    """
    A service, i.e. a stateless object which lives only for the time it does its job.
    """


class Service(BaseService, ContextManager):
    """
    A service for EcoTaxa. Supplies common useful features like:
        a DB session
        filesystem conventions
        logs redirection
    """

    the_config: Optional[Config] = None
    the_connection: Optional[Connection] = None
    the_readonly_connection: Optional[Connection] = None

    __slots__ = ["session", "ro_session", "config"]

    def __init__(self) -> None:
        # Use a single configuration
        if not Service.the_config:
            config: Config = Config()
            Service.the_config = config
        else:
            config = Service.the_config
        self.config: Config = config
        # Use a single r/w connection
        if not Service.the_connection:
            check_sqlalchemy_version()
            conn = self.build_connection(config)
            Service.the_connection = conn
        else:
            conn = Service.the_connection
        # Use a single read-only connection, mandatory for separating workloads
        if not Service.the_readonly_connection:
            ro_conn = self.build_connection(config, True)
            Service.the_readonly_connection = ro_conn
        else:
            ro_conn = Service.the_readonly_connection
        # Finally feed the subclass
        try:
            self.session: Session = conn.get_session()
            self.ro_session: Session = ro_conn.get_session()
            # When r/w session commits, ensure the ro is clean.
            setattr(self.session, "ro", self.ro_session)
            event.listen(self.session, "before_commit", self.abort_ro)
        except DatabaseConnectionException:
            self.close_db_sessions()  # both or none
            raise
        self._in_with: int = 0  # For debugging session leaks

    @staticmethod
    def build_connection(config: Config, read_only: bool = False):
        """
        Read a connection from the configuration.
        """
        host, port, db = config.get_db_address(read_only)
        host = turn_localhost_for_docker(host)
        user, password = config.get_db_credentials(read_only)
        conn = Connection(
            host=host,
            port=port,
            db=db,
            user=user,
            password=password,
            read_only=read_only,
        )
        return conn

    @staticmethod
    def build_super_connection(config: Config, user: str, password: str):
        """
        Build a super-user connection from the configuration, directly to the DB server.
        """
        host, port, _db = config.get_db_address(False)
        host = turn_localhost_for_docker(host)
        conn = Connection(
            host=host,
            port=port,
            db="postgres",
            user=user,
            password=password,
            read_only=False,
        )
        return conn

    @staticmethod
    def abort_ro(rw_session):
        """
        Raise if SQLAlchemy tries to flush(write) a readonly session.
        "Should not" happen in production if tests are covering OK.
        This does not manage plain SQL writing queries, which should be caught as the RO user has no
        relevant right on the tables.
        """
        try:
            ro_session = rw_session.ro
        except AttributeError:
            return
        # noinspection PyProtectedMember
        if ro_session._is_clean():
            return
        assert False, "Trying to ORM-write to a read-only session: %s" % str(
            ro_session.dirty
        )

    @classmethod
    def close_connections(cls, close: bool = True) -> None:
        """
        Dispose and clear the static DB connections cached on Service.
        Set close=False after fork to detach inherited sockets without closing them.
        """
        conn = cls.the_connection
        ro_conn = cls.the_readonly_connection
        cls.the_connection = None
        cls.the_readonly_connection = None
        try:
            if conn is not None:
                conn.dispose(close=close)
        finally:
            if ro_conn is not None:
                ro_conn.dispose(close=close)

    @classmethod
    def reset(cls, close: bool = True) -> None:
        """
        Dispose static connections and clear cached configuration on Service. Used in test fixtures.
        """
        cls.close_connections(close=close)
        cls.the_config = None

    def close_db_sessions(self):
        # Release DB sessions
        if getattr(self, "session", None) is None:
            return
        # noinspection PyBroadException
        try:
            self.session.close()
        except Exception:
            # In this context we want no stack trace.
            pass
        if hasattr(self.session, "ro"):
            delattr(self.session, "ro")
        self.session = None
        if getattr(self, "ro_session", None) is None:
            return
        # noinspection PyBroadException
        try:
            self.ro_session.close()
        except Exception:
            # In this context we want no stack trace.
            pass
        self.ro_session = None

    def __del__(self):
        # DB session should have been released during __exit__
        if getattr(self, "session", None) is None:
            return
        try:
            self.close_db_sessions()
        except:
            pass
        assert (
            False
        ), "%s: Please use Service-derived classes in a with() context" % str(self)

    @property
    def acl(self):
        """
        The access-control routine (BO.AccessControl) on this service's read-only session.
        Decides the job checks (CRUD/Jobs.py) and, with rw_acl, the exports
        (exports/ForProject.py), the project sets (collections, object sets) and
        the objects' parents (CRUD/ObjectParents.py), the projects
        (CRUD/Projects.py) and the objects (ObjectManager.py);
        elsewhere RightsBO still decides and AccessControl is only asked in shadow
        mode (BO.AccessShadow).
        """
        from BO.AccessControl import AccessControl  # local: BO imports services' helpers

        return AccessControl(self.ro_session)

    @property
    def rw_acl(self):
        """
        The access-control routine on this service's read-write session, for checks
        followed by a recent-projects update (AccessControl.mark_recent commits).
        """
        from BO.AccessControl import AccessControl  # local: BO imports services' helpers

        return AccessControl(self.session)

    def active_user(self, current_user_id: int) -> "User":
        """
        The caller's active account, from the read-only session, else AccessDenied
        (403). No other right is checked.
        """
        from BO.AccessControl import Subject  # local: BO imports services' helpers

        current_user = self.acl.require_user(Subject(current_user_id)).user
        assert current_user is not None  # for mypy
        return current_user

    def require_app_admin(self, current_user_id: Optional[int]) -> "User":
        """
        The caller's account if an active application administrator, else
        AccessDenied (403).
        """
        from BO.AccessControl import Action, Resource, Subject

        current_user = self.acl.enforce(
            Subject(current_user_id), Action.ADMINISTRATE_APP, Resource.global_()
        ).user
        assert current_user is not None  # for mypy
        return current_user

    def read_project(self, current_user_id: Optional[int], prj_id: int) -> "Project":
        """
        READ on the project, for anonymous and logged-in callers alike, else
        AccessDenied (403) or ResourceNotFound (404). For a user, the project becomes
        a recent one.
        """
        from BO.AccessControl import Action, Resource, Subject

        project = self.rw_acl.enforce(
            Subject(current_user_id), Action.READ, Resource.project(prj_id)
        ).project
        assert project is not None  # for mypy
        return project

    def __enter__(self):
        self._in_with += 1
        return self

    def get_session(self):
        """Getter for having a session outside a with(),
        to use only in __init__() where there is no choice"""
        return self.session

    def __exit__(self, exc_type, exc_val, exc_tb):
        # Release DB session
        self._in_with -= 1
        # assert self._in_with == 0  # To track issues
        self.close_db_sessions()
