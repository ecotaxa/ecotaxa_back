# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
from datetime import timedelta, timezone
from typing import Optional, List, Any, Tuple
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute

from API_models.crud import (
    UserModelWithRights,
    ProjectSummaryModel,
    ResetPasswordReq,
    UserActivateReq,
)
from API_operations.Tokens import RefreshTokenService
from BO.Classification import ClassifIDListT
from BO.Preferences import Preferences
from BO.AccessControl import Subject
from BO.Rights import RightsBO, NOT_AUTHORIZED, NOT_FOUND
from BO.User import (
    UserBO,
    SHORT_TOKEN_AGE,
    PROFILE_TOKEN_AGE,
)
from DB.Project import ProjectIDT
from DB.User import (
    Guest,
    Person,
    Role,
    TempPasswordReset,
    User,
    UserIDListT,
    UserIDT,
    UserOIDC,
    UserRole,
    UserStatus,
    UserType,
)
from helpers import DateTime
from helpers.AppConfig import Config
from helpers.DynamicLogs import get_logger
from helpers.httpexception import (
    DETAIL_VALIDATION_NOT_ACTIVE,
    DETAIL_INVALID_PARAMETER,
    DETAIL_PASSWORD_STRENGTH_ERROR,
    DETAIL_CANT_CHECK_VALIDITY,
    DETAIL_INVALID_EMAIL,
    DETAIL_INVALID_STATUS,
    DETAIL_NO_USERS_ADMIN,
    DETAIL_EMAIL_OWNED_BY_OTHER,
    DETAIL_NOTHING_DONE,
    DETAIL_NOT_FOUND,
    DETAIL_OPENID_AMBIGUOUS_EMAIL,
    DETAIL_OPENID_IDENTITY_CONFLICT,
    DETAIL_OPENID_LINK_REQUIRED,
    DETAIL_OPENID_ACCOUNT_INACTIVE,
    DETAIL_OPENID_ACCOUNT_PENDING,
    DETAIL_OPENID_ACCOUNT_BLOCKED,
    DETAIL_OPENID_ACCOUNT_NOT_ACTIVE,
)
from helpers.login import PasswordHasher
from helpers.pydantic import BaseModel, Field
from providers.HomeCaptcha import HomeCaptcha
from ..helpers.Service import Service
from ..helpers.UserValidation import UserValidation, ActivationType

logger = get_logger(__name__)


class TempPasswordModel(BaseModel):
    user_id: int = Field(
        title="User Id", description="Internal, numeric id of the user.", examples=[1]
    )
    temp_password: str = Field(
        title="Temporary password",
    )


class OpenIDAccountConflict(Exception):
    """
    Raised when an OpenID identity cannot be safely paired with a local account.
    The detail is meant to be returned to the caller. A non-active local account
    is reported as 403, an ownership conflict as 409.
    """

    def __init__(self, detail: str, status_code: int = 409) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class UserService(Service):
    """
    Basic CRUD API_operations on User
    """

    _validation_emails: List[str] = []

    def __init__(self) -> None:
        super().__init__()
        self._uservalidation: Optional[UserValidation] = None
        self.verify_email = self.config.get_user_email_verification() == "on"
        self.account_validation = self.config.get_account_validation() == "on"
        if self.verify_email or self.account_validation:
            self._uservalidation = UserValidation()
        self._pw_hasher = PasswordHasher(self.config)

    COMMON_UPDATABLE_COLS = [
        User.email,
        User.password,
        User.name,
        User.organisation,
        User.country,
        User.orcid,
        User.usercreationreason,
    ]
    ADMIN_UPDATABLE_COLS = COMMON_UPDATABLE_COLS + [
        User.status,
    ]

    # check context to know if the email has to be verified

    def find_by_oidc(self, issuer: str, subject: str) -> Optional[User]:
        """
        Find the local account linked to an external (issuer, subject) identity.
        """
        link: Optional[UserOIDC] = self.session.scalars(
            select(UserOIDC).where(
                UserOIDC.issuer == issuer,
                UserOIDC.subject == subject,
            )
        ).one_or_none()
        if link is None:
            return None
        return self.session.get(User, link.user_id)

    def _has_oidc_link(self, user_id: UserIDT) -> bool:
        return (
            self.session.scalars(
                select(UserOIDC.id).where(UserOIDC.user_id == user_id).limit(1)
            ).first()
            is not None
        )

    def _person_by_email(self, email: str) -> Optional[Person]:
        """
        Exact, case-insensitive lookup of a person (user or guest) by email.
        Unlike with ilike(), '%' and '_' are not interpreted as wildcards.
        """
        matches = self.session.scalars(
            select(Person)
            .where(func.lower(Person.email) == email.strip().lower())
            .limit(2)
        ).all()
        if len(matches) > 1:
            raise OpenIDAccountConflict(DETAIL_OPENID_AMBIGUOUS_EMAIL)
        return matches[0] if matches else None

    def _link_oidc(self, user_id: UserIDT, issuer: str, subject: str) -> None:
        now = DateTime.now_time()
        self.session.add(
            UserOIDC(
                user_id=user_id,
                issuer=issuer,
                subject=subject,
                created_on=now,
                last_login=now,
            )
        )
        self.session.flush()

    def _mark_oidc_login(self, issuer: str, subject: str) -> None:
        self.session.execute(
            update(UserOIDC)
            .where(
                UserOIDC.issuer == issuer,
                UserOIDC.subject == subject,
            )
            .values(last_login=DateTime.now_time())
        )
        self.session.commit()

    @staticmethod
    def openid_account_status_detail(status: Optional[int]) -> str:
        """User-facing explanation for a local account which is not active."""
        if status is None:
            return DETAIL_OPENID_ACCOUNT_NOT_ACTIVE
        return {
            UserStatus.inactive.value: DETAIL_OPENID_ACCOUNT_INACTIVE,
            UserStatus.pending.value: DETAIL_OPENID_ACCOUNT_PENDING,
            UserStatus.blocked.value: DETAIL_OPENID_ACCOUNT_BLOCKED,
        }.get(status, DETAIL_OPENID_ACCOUNT_NOT_ACTIVE)

    def _resolve_or_create_openid_user(
        self, new_user: UserModelWithRights
    ) -> Tuple[User, Optional[ActivationType]]:
        """
        Map an OpenID identity to a local account: adopt a guest or a passwordless
        account with the same email, or create a new user.

        The returned action is None when an existing account is adopted, otherwise
        it tells which kind of account creation happened, so that the caller can
        start the normal administrator-validation workflow.
        """
        existing_person = self._person_by_email(new_user.email)
        if isinstance(existing_person, User):
            # Only passwordless accounts, e.g. created by a previous OpenID login
            # before identities were persisted, can be adopted. An account with a
            # password must be linked by its owner: an email at the provider does
            # not prove ownership of the local account.
            if existing_person.password:
                if existing_person.status != UserStatus.active.value:
                    # Approval is an account state, not an authentication method.
                    # Do not hide it behind a "link required" conflict.
                    raise OpenIDAccountConflict(
                        self.openid_account_status_detail(existing_person.status),
                        status_code=403,
                    )
                raise OpenIDAccountConflict(DETAIL_OPENID_LINK_REQUIRED)
            if self._has_oidc_link(existing_person.id):
                raise OpenIDAccountConflict(DETAIL_OPENID_IDENTITY_CONFLICT)
            logger.info("OpenID: adopting passwordless user %d", existing_person.id)
            return existing_person, None

        if isinstance(existing_person, Guest):
            usr = existing_person.to_user()
            self.session.delete(existing_person)
            self.session.flush()
            self.session.add(usr)
            new_user.id = usr.id
            action_type = ActivationType.convert
        else:
            usr = User()
            self.session.add(usr)
            action_type = ActivationType.create

        # OpenID users follow the same validation policy as registered ones.
        new_user.status = (
            UserStatus.inactive.value
            if self.account_validation
            else UserStatus.active.value
        )
        # OpenID users are considered to have a verified email.
        new_user.mail_status = True

        cols_to_upd: List = [
            User.email,
            User.mail_status,
            User.status,
            User.name,
            User.organisation,
            User.country,
            User.orcid,
            User.usercreationreason,
            User.usercreationdate,
        ]
        self._model_to_db(usr, new_user, cols_to_upd=cols_to_upd)
        logger.info("OpenID user %s: %d", action_type.name, usr.id)
        return usr, action_type

    def add_openid_user(
        self, new_user: UserModelWithRights, issuer: str, subject: str
    ) -> User:
        """
        Resolve the local account for a verified OpenID identity, creating it when
        needed. (issuer, subject) is the identity; the email is only used on first
        login, to eventually adopt a passwordless account or a guest.

        :raises OpenIDAccountConflict: When the email already belongs to an account
                which cannot be safely adopted.
        """
        db_user = self.find_by_oidc(issuer, subject)
        if db_user is not None:
            self._mark_oidc_login(issuer, subject)
            return db_user
        try:
            db_user, creation_action = self._resolve_or_create_openid_user(new_user)
            self._link_oidc(db_user.id, issuer, subject)
            self.session.commit()
            if db_user.status == UserStatus.inactive.value:
                # Same administrator-validation pipeline as an ordinary
                # registration, otherwise an OpenID account would wait forever.
                try:
                    self._conditional_validation(
                        db_user,
                        ask_activate=True,
                        inform_about_status=False,
                        action_type=creation_action or ActivationType.update,
                    )
                except Exception:
                    logger.exception(
                        "OpenID: could not request validation for user %d",
                        db_user.id,
                    )
            return db_user
        except IntegrityError:
            # Another callback created the same account/identity in between.
            self.session.rollback()
            db_user = self.find_by_oidc(issuer, subject)
            if db_user is not None:
                return db_user
            existing_person = self._person_by_email(new_user.email)
            if isinstance(existing_person, User):
                # Never return an unlinked account here: the caller would issue
                # a token without proof that this identity owns the account.
                raise OpenIDAccountConflict(
                    DETAIL_OPENID_LINK_REQUIRED
                    if existing_person.password
                    else DETAIL_OPENID_IDENTITY_CONFLICT
                )
            raise

    def create_user(
        self,
        current_user_id: Optional[UserIDT],
        new_user: UserModelWithRights,
        no_bot: Optional[List[str]],
        token: Optional[str],
    ) -> UserIDT:
        """
        Create a new user or handle account creation / email verification workflow.

        :param current_user_id: ID of the currently logged-in user, if any (must be admin if creating directly without token).
        :param new_user: User model containing user details and rights to create.
        :param no_bot: Captcha answers for unauthenticated user registration.
        :param token: Verification token when confirming or modifying registration via an email link.
        :return: Created or modified user ID, or -1 if email verification was initiated.
        """
        cols_to_upd: List = []
        if new_user.id is None:
            new_user.id = -1
        if token is not None or current_user_id is None:
            # Unauthenticated user tries to create an account
            # Verify not a robot
            self._verify_captcha_throw(no_bot)
            # request email verification if validation is on
            admin_user = None
            # check valid user
            if self.verify_email:
                if token:
                    if new_user.id > 0:
                        # update a profile with information requested - status to 0
                        user_id = self._modify_new_user(new_user, token)
                        return user_id
                    else:
                        self._verify_token_throw(
                            new_user.id, token, short=False, email=new_user.email
                        )
                        new_user.mail_status = True
                        cols_to_upd.extend([User.mail_status])
                else:
                    # request email verification
                    self._is_valid_user_throw(new_user, new_user.id)
                    new_user, _ = self._set_mail_status(new_user, False)
                    return -1
        else:
            # Must be admin to create an account
            current_user: User = self._active_user(current_user_id)
            if not self._current_is_admin(current_user):
                raise HTTPException(status_code=403, detail=[NOT_AUTHORIZED])
            admin_user = current_user
        self._is_valid_user_throw(new_user, new_user.id)
        usr, new_user = self._new_user(new_user)
        cols_to_upd.extend(self.ADMIN_UPDATABLE_COLS)
        self._set_user_row(
            new_user,
            usr,
            action_type=ActivationType.create,
            cols_to_upd=cols_to_upd,
            current_user=admin_user,
        )
        return usr.id

    def _new_user(
        self, new_user: UserModelWithRights
    ) -> Tuple[User, UserModelWithRights]:
        guest: Optional[Guest] = (
            self.session.query(Guest.id)
            .filter(Guest.email.ilike(new_user.email))
            .scalar()
        )
        if guest is None:
            usr = User()
            # usr.name=new_user.name
            # usr.email=new_user.email
            # usr.organisation=new_user.organisation
            self.session.add(usr)
        else:
            usr = guest.to_user()
            new_user.id = usr.id
        usr.mail_status = False
        usr.status = 0

        return usr, new_user

    def _is_validation_active_throw(self) -> UserValidation:
        if not self._uservalidation:
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_VALIDATION_NOT_ACTIVE],
            )
        return self._uservalidation

    def _verify_token_throw(
        self, user_id: int, token: str, short: bool = True, email: Optional[str] = None
    ) -> int:
        self._uservalidation = self._is_validation_active_throw()
        token_email = self._uservalidation.get_email_from_token(token, short)
        token_user_id = self._uservalidation.get_id_from_token(token, short)
        if (
            email is not None
            and (token_email is None or token_email.lower() != email.lower())
        ) or token_user_id != user_id:
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_INVALID_PARAMETER],
            )
        return user_id

    def verify_registration_token_throw(self, token: str) -> None:
        """
        Check the token sent by email to an unlogged user creating an account, which is not yet in DB.
        """
        self._verify_token_throw(-1, token, short=False)
        # only a token sent for creating an account, not one for another action without user id
        if (
            self._is_validation_active_throw().get_email_from_token(
                token, short=False, action=ActivationType.create.value
            )
            is None
        ):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_INVALID_PARAMETER],
            )

    def registration_email_from_token(self, token: str) -> str:
        """
        The email of an unlogged user creating an account, from the token sent by email.
        """
        self.verify_registration_token_throw(token)
        return str(
            self._is_validation_active_throw().get_email_from_token(
                token, short=False, action=ActivationType.create.value
            )
        )

    @staticmethod
    def registration_email_from_token_for(config: Config, token: str) -> str:
        """
        The email of an unlogged user creating an account, from the token sent by email,
        without opening a DB session.
        """
        verify_email = config.get_user_email_verification() == "on"
        account_validation = config.get_account_validation() == "on"
        if not (verify_email or account_validation):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_VALIDATION_NOT_ACTIVE],
            )
        uservalidation = UserValidation()
        token_email = uservalidation.get_email_from_token(token, False)
        token_user_id = uservalidation.get_id_from_token(token, False)
        if token_user_id != -1 or (
            uservalidation.get_email_from_token(
                token, short=False, action=ActivationType.create.value
            )
            is None
        ):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_INVALID_PARAMETER],
            )
        return str(token_email)

    def _verify_and_update_password_throw(self, new_password: str, usr: User):
        verified = self._pw_hasher.verify_and_update_password(
            new_password, usr, self.session
        )
        if not verified:
            raise HTTPException(
                status_code=403,
                detail=[NOT_AUTHORIZED],
            )

    def _modify_new_user(self, new_user: UserModelWithRights, token: str) -> UserIDT:
        """
        user can modify major information before activation
        """
        self._uservalidation = self._is_validation_active_throw()
        user_id = self._verify_token_throw(new_user.id, token, short=False)
        # token verified, user found and access verified by email and password - now check compatibility with other users in DB
        self._is_valid_user_throw(new_user, user_id)
        usr: Optional[User] = self.session.get(User, user_id)
        if usr is None:
            raise HTTPException(
                status_code=422,
                detail=[NOT_FOUND],
            )
        if usr.status != UserStatus.pending.value:
            detail = ["an active or valid or not checked profile cannot be replaced"]
            raise HTTPException(
                status_code=422,
                detail=detail,
            )
        else:
            assert new_user.password is not None, "Modify new user needs a password"
            self._verify_and_update_password_throw(new_user.password, usr)
        # update a profile with information requested by the main user admin - status to 0
        cols_to_upd = self.COMMON_UPDATABLE_COLS.copy()
        self._set_user_row(
            new_user,
            usr,
            action_type=ActivationType.update,
            cols_to_upd=cols_to_upd,
            current_user=None,
        )
        logger.info("User profile modified %s :  '%s'" % (new_user.email, user_id))
        return user_id

    def update_user(
        self,
        current_user_id: UserIDT,
        user_id: UserIDT,
        update_src: UserModelWithRights,
    ) -> None:
        """
        Update a user, who can be myself or anybody if I'm an app admin.
        """
        current_user: User = self._active_user(current_user_id)
        user_to_update: Optional[User] = self.session.get(User, user_id)
        if user_to_update is None:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        self._is_valid_user_throw(update_src, user_to_update.id)
        if self._current_is_admin(current_user):
            if current_user.id == user_to_update.id and update_src.status is None:
                cols_to_upd = self.COMMON_UPDATABLE_COLS.copy()
            else:
                cols_to_upd = self.ADMIN_UPDATABLE_COLS.copy()
        elif (
            current_user.id == user_id
            and current_user.status == UserStatus.active.value
            and update_src.id == user_id
        ):
            cols_to_upd = self.COMMON_UPDATABLE_COLS.copy()
        else:
            raise HTTPException(
                status_code=403,
                detail=[NOT_AUTHORIZED],
            )
        self._set_user_row(
            update_src,
            user_to_update,
            action_type=ActivationType.update,
            cols_to_upd=cols_to_upd,
            current_user=current_user,
        )
        logger.info("User profile update %s :  '%s'" % (update_src.email, user_id))

    def resend_verification_mail(
        self, current_user_id: UserIDT, user_id: UserIDT
    ) -> None:
        """
        A users administrator sends again the email verification mail, once the previous one expired.
        """
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        if not self._current_is_admin(current_user, True):
            raise HTTPException(status_code=403, detail=[NOT_AUTHORIZED])
        self._uservalidation = self._is_validation_active_throw()
        if self.verify_email is not True:
            raise HTTPException(status_code=422, detail=[DETAIL_VALIDATION_NOT_ACTIVE])
        user: Optional[User] = self.session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        if (
            user.status == UserStatus.blocked.value
            or user.mail_status is True
            or not self._verification_mail_due(user)
        ):
            raise HTTPException(status_code=422, detail=[DETAIL_NOTHING_DONE])
        self._send_verification_mail(user)

    # Margin between the status and mail dates written by one email-rule deactivation
    EMAIL_RULE_DATES_MARGIN = timedelta(seconds=5)

    def auto_verification_mail(self, user_id: UserIDT) -> Optional[bool]:
        """
        At login with the right password, an account deactivated because its email is not
        verified gets the verification mail again, at most once per SHORT_TOKEN_AGE hour.
        An inactive account with an unknown email status (NULL, legacy) gets it as well: its
        email status becomes not verified, then the same rule applies.
        :return: None if the rule does not apply, True if the mail was sent now,
            False if the previous one is too recent.
        """
        if self.verify_email is not True or self._uservalidation is None:
            return None
        user: Optional[User] = self.session.get(User, user_id)
        if user is None or user.status != UserStatus.inactive.value:
            return None
        if user.mail_status is None:
            # unknown email status: why the account is inactive can't be told, it is verified now
            user.mail_status = False
            self._send_verification_mail(user)
            return True
        if user.mail_status is not False or not self._deactivated_by_email_rule(user):
            return None
        if not self._verification_mail_due(user):
            return False
        self._send_verification_mail(user)
        return True

    def _deactivated_by_email_rule(self, user: User) -> bool:
        """
        The registration and the email rule deactivate and send the verification mail at
        once, so the status did not change after the last verification mail. A users
        administrator deactivating the account later is not undone by a verification mail.
        """
        if user.status_date is None or user.mail_status_date is None:
            return False
        return user.status_date <= user.mail_status_date + self.EMAIL_RULE_DATES_MARGIN

    @staticmethod
    def _verification_mail_due(user: User) -> bool:
        return user.mail_status_date is None or DateTime.now_time() - user.mail_status_date.replace(
            tzinfo=timezone.utc
        ) >= timedelta(hours=SHORT_TOKEN_AGE)

    def _send_verification_mail(self, user: User) -> None:
        assert self._uservalidation is not None
        self._uservalidation.request_email_verification(
            user.email,
            self._get_assistance_email(),
            ActivationType.update,
            user.id,
            user.email,
        )
        # date of the last verification mail
        user.mail_status_date = DateTime.now_time()
        self.session.commit()
        logger.info("User [%s] : verification mail sent again", user.id)

    def set_status_state_user(
        self,
        user_id: UserIDT,
        status_name: Optional[str],
        current_user_id: Optional[UserIDT],
        no_bot: Optional[List[str]],
        activate_req: Optional[UserActivateReq] = None,
    ) -> None:
        """
        Either change the status of the user if current_user is not None and is admin
            or confirm mail_status and start validation process if account_validation is True.
        """
        if current_user_id is None:
            self._verify_captcha_throw(no_bot)
            if activate_req is not None and user_id != -1:
                self._refresh_any_status(
                    user_id, token=activate_req.token, password=activate_req.password
                )
            else:
                raise HTTPException(
                    status_code=422,
                    detail=[DETAIL_INVALID_PARAMETER],
                )
        elif status_name is not None:
            try:
                status = UserStatus[status_name]
            except KeyError:
                status = None
            if status is None:
                raise HTTPException(
                    status_code=422,
                    detail=[DETAIL_INVALID_STATUS + ":" + status_name],
                )
            current_user: User = self._active_user(current_user_id)
            if activate_req is not None:
                comment = activate_req.reason
            else:
                comment = None
            self._set_user_status(
                current_user=current_user,
                user_id=user_id,
                status=UserStatus(status),
                comment=comment,
            )

    def search_by_id(self, user_id: UserIDT) -> Optional[User]:
        # TODO: Not consistent with others e.g. project.query()
        ret = self.ro_session.get(User, user_id)
        return ret

    def find_by_email(self, email: str) -> Optional[User]:
        """
        Find a user by their email address.
        """
        qry = self.ro_session.query(User).filter(
            func.lower(User.email) == func.lower(email)
        )
        return qry.first()

    def get_full_by_id(
        self, current_user_id: UserIDT, user_id: UserIDT
    ) -> UserModelWithRights:
        _: User = self._active_user(current_user_id)
        db_usr = self.ro_session.get(User, user_id)
        if db_usr is None:
            raise HTTPException(status_code=404, detail=DETAIL_NOT_FOUND)
        else:
            ret = self._get_full_user(db_usr)
        ret.password = "?"
        return ret

    def _get_full_user(self, db_usr: User) -> UserModelWithRights:
        ret = UserModelWithRights.model_validate(db_usr)
        mru_projs = Preferences(db_usr).recent_projects(session=self.ro_session)
        ret.last_used_projects = [
            ProjectSummaryModel(projid=prj_id, title=prj_title)
            for prj_id, prj_title in mru_projs
        ]
        ret.can_do = [act.value for act in RightsBO.get_allowed_actions(db_usr)]
        ret.password = "?"
        return ret

    @staticmethod
    def _get_user_with_rights(db_usr: User) -> UserModelWithRights:
        ret = UserModelWithRights.model_validate(db_usr)
        ret.can_do = [act.value for act in RightsBO.get_allowed_actions(db_usr)]
        ret.password = "?"
        return ret

    @staticmethod
    def _get_user_profile(db_usr: User) -> UserModelWithRights:
        ret = UserModelWithRights.model_validate(db_usr)
        ret.password = "?"
        return ret

    def search(self, current_user_id: UserIDT, by_name: Optional[str]) -> List[User]:
        _: User = self._active_user(current_user_id)
        qry = (
            self.ro_session.query(User)
            .filter(User.status == UserStatus.active.value)
            .order_by(User.id)
        )
        if by_name is not None:
            qry = qry.filter(User.name.ilike(by_name))
        else:
            return []
        return [a_rec for a_rec in qry]

    def _get_users_with_role(self, role: str) -> List[User]:
        qry = self.ro_session.query(User)
        qry = qry.join(UserRole)
        qry = qry.join(Role)
        qry = qry.filter(User.status == UserStatus.active.value)
        qry = qry.filter(Role.name == role)
        return [a_rec for a_rec in qry]

    def get_users_admins(self) -> List[User]:
        """
        List persons with the USERS_ADMINISTRATOR role.
        """
        return self._get_users_with_role(Role.USERS_ADMINISTRATOR)

    def get_admin_users(self) -> List[User]:
        """
        List persons with the APP_ADMINISTRATOR role.
        """
        return self._get_users_with_role(Role.APP_ADMINISTRATOR)

    def list(
        self,
        current_user_id: UserIDT,
        user_ids: UserIDListT,
        fields: str = "*summary",
    ) -> List[UserModelWithRights]:
        """
        List all users, or some of them by their ids, if requester is admin.
        """
        current_user: User = self._active_user(current_user_id)
        ret = []
        if self._current_is_admin(current_user):
            # for faster display in test
            # get_user_details = self._get_full_user
            if fields == "*summary":
                get_user_details = self._get_user_with_rights
            else:
                get_user_details = self._get_user_profile
            qry = select(User)
            if len(user_ids) > 0:
                qry = qry.filter(User.id.in_(user_ids))
            for db_usr in self.session.execute(qry).scalars():
                ret.append(get_user_details(db_usr))
        ret = sorted(ret, key=lambda d: d.id, reverse=True)
        return ret

    def get_preferences_per_project(
        self, user_id: UserIDT, project_id: ProjectIDT, key: str
    ) -> Any:
        """
        Get a preference, for given project and user. Keys are not standardized (for now).
        """
        return UserBO.get_preferences_per_project(
            self.ro_session, user_id, project_id, key
        )

    def set_preferences_per_project(
        self, user_id: UserIDT, project_id: ProjectIDT, key: str, value: Any
    ) -> None:
        """
        Set preference for a key, for given project and user. The key disappears if set to empty string.
        """
        UserBO.set_preferences_per_project(
            self.session, user_id, project_id, key, value
        )

    def update_classif_mru(
        self, user_id: UserIDT, project_id: ProjectIDT, last_used: ClassifIDListT
    ) -> None:
        """
        Update recently used list for the user+project.
        :param user_id:
        :param project_id:
        :param last_used: The used classif_id, in time order, i.e. recents are in last. No guarantee
                of uniqueness inside the list.
        """
        mru = UserBO.get_mru(self.session, user_id, project_id)
        mru = UserBO.merge_mru(mru, last_used)
        UserBO.set_mru(self.session, user_id, project_id, mru)

    def _model_to_db(
        self,
        user_to_update: User,
        update_src: UserModelWithRights,
        cols_to_upd: List,
        actions: Optional[List] = None,
    ) -> None:
        """
        Transfer model values into the DB record.
        """
        self._validate_user_throw(
            update_src, user_to_update, (User.password in cols_to_upd)
        )
        # A new password or a lost active status kills all refresh tokens
        revoke_tokens = user_to_update.id is not None and (
            (User.password in cols_to_upd and update_src.password not in ("", None))
            or (
                User.status in cols_to_upd
                and update_src.status != user_to_update.status
                and update_src.status != UserStatus.active.value
            )
        )
        # change status_date and mail_status_date if values were modified
        now = DateTime.now_time()
        if update_src.status != user_to_update.status:
            update_src.status_date = now
            cols_to_upd.append(User.status_date)
        if update_src.mail_status != user_to_update.mail_status:
            update_src.mail_status_date = now
            cols_to_upd.append(User.mail_status_date)
        if len(cols_to_upd) == 0:
            return None
        errors: List[str] = UserBO.check_fields(update_src.__dict__, UserBO.to_check)
        if len(errors) > 0:
            raise HTTPException(
                status_code=422,
                detail=errors,
            )
        for col in cols_to_upd:
            if col == User.organisation:
                org_id = UserBO.get_organization_id(
                    self.session, update_src.organisation
                )
                setattr(user_to_update, "organization_id", org_id)
            else:
                value: Any
                if update_src.id == -1 and col == User.usercreationdate:
                    value = DateTime.now_time()
                elif col == User.password:
                    value = getattr(update_src, User.password.name)
                    if value not in ("", None):
                        value = self._pw_hasher.hash_password(value)
                else:
                    value = getattr(update_src, col.name)
                if (
                    update_src.id == -1
                    and col == User.usercreationreason
                    and value is None
                ):
                    value = ""
                if update_src.id == -1 or value is not None:
                    setattr(user_to_update, col.name, value)
        if actions is not None:
            # Set roles so that requested actions will be possible
            all_roles = {a_role.name: a_role for a_role in self.session.query(Role)}
            RightsBO.set_allowed_actions(user_to_update, actions, all_roles)
        if revoke_tokens:
            RefreshTokenService.revoke_all_for_user(self.session, user_to_update.id)
        self.session.commit()
        return None

    def _has_identical_user_throw(
        self, user_data: dict, valid: bool, _id: int = -1
    ) -> None:
        """
        Exception if the mail exists and valid is False or the mail does not exist and valid is True
        """
        detail = []
        if "email" not in user_data.keys():
            detail = [DETAIL_CANT_CHECK_VALIDITY]
        else:
            is_other: Optional[Person] = UserBO.has_identical_person(
                self.ro_session, user_data, _id
            )
            if valid:
                # if guest found it is like user not found
                if is_other is not None and is_other.type != UserType.user:
                    detail = [NOT_FOUND]
            elif is_other is not None:
                if is_other.type == UserType.user:
                    detail = [DETAIL_EMAIL_OWNED_BY_OTHER]
                else:
                    # a case that can happen  when the same person is registered as guest and user with different email
                    # TODO case to be evaluated
                    detail = [DETAIL_EMAIL_OWNED_BY_OTHER]

        if len(detail):
            raise HTTPException(
                status_code=422,
                detail=detail,
            )

    def _pending_email(
        self,
        update_src: UserModelWithRights,
        user_to_update: User,
        current_user: Optional[User],
    ) -> Optional[str]:
        """
        The new email of an active user changing their own email, when emails are verified.
        It replaces the current one only once confirmed, so a typo does not lock the account.
        """
        if (
            self.verify_email is not True
            or self._uservalidation is None
            or current_user is None
            or current_user.id != user_to_update.id
            or user_to_update.status != UserStatus.active.value
            or str(update_src.email or "").lower()
            == str(user_to_update.email or "").lower()
        ):
            return None
        return update_src.email

    def _mail_status_on(
        self, update_src: UserModelWithRights, user_to_update: User
    ) -> bool:
        return (
            self.verify_email is False
            or (update_src.id == -1)
            or (
                update_src.email.lower() == user_to_update.email.lower()
                and user_to_update.mail_status is True
            )
        )

    def _ask_activate_on(
        self,
        update_src: UserModelWithRights,
        user_to_update: User,
        cols_to_upd: List,
        mail_status: bool,
    ) -> bool:
        if not self.account_validation:
            return False
        # user confirmed email
        confirmed = self.verify_email is not True or mail_status is True
        # email confirmation if email_verification is on
        just_confirmed = (
            (
                update_src.id == -1
                or (user_to_update.status == UserStatus.inactive.value)
            )
            and confirmed
        ) and User.mail_status in cols_to_upd
        # TODO add "and confirmed"  for current_status_on when batch mail to modifiy email has been sent
        current_status_on = user_to_update.status in [
            UserStatus.active.value,
            UserStatus.pending.value,
        ]
        # data modified have to be verified
        major_update = (
            User.status in cols_to_upd
            and update_src.status == UserStatus.inactive.value
        ) and user_to_update.email == update_src.email

        return (major_update and current_status_on) or just_confirmed

    @staticmethod
    def _validate_user_throw(
        update_src: UserModelWithRights, user_to_update: User, add_condition=True
    ) -> None:
        verify_password = add_condition and (
            update_src.password != user_to_update.password
        )
        UserBO.validate_usr(update_src, verify_password)

    def _set_user_row(
        self,
        update_src: UserModelWithRights,
        user_to_update: User,
        action_type: ActivationType,
        cols_to_upd: List,
        current_user: Optional[User],
    ):
        """
        common to add or update a user
        """
        inform_about_status = False
        actions = None
        is_admin = current_user is not None and self._current_is_admin(current_user)
        # check if the account needs validation or re-validation
        ask_activate = None
        # new email of the user, written only once confirmed
        pending_email: Optional[str] = None
        if is_admin:
            # only update actions from admin - not from profile
            if current_user is not None and current_user.id != user_to_update.id:
                actions = update_src.can_do
                inform_about_status = (
                    update_src.status != user_to_update.status and update_src.id != -1
                )
            # only modify the comment with the status  -
            if update_src.status_admin_comment != user_to_update.status_admin_comment:
                cols_to_upd.append(User.status_admin_comment)
            ask_activate = False
        else:
            pending_email = self._pending_email(
                update_src, user_to_update, current_user
            )
            if pending_email is not None:
                # the current email stays valid until the new one is confirmed
                update_src.email = user_to_update.email
                cols_to_upd[:] = [col for col in cols_to_upd if col is not User.email]
        if not is_admin and self._is_major_data_change(update_src, user_to_update):
            # validate and throw error if needed
            self._validate_user_throw(update_src, user_to_update)
            # condition for mail_status==True
            mail_status: bool = self._mail_status_on(update_src, user_to_update)
            # email is checked if the user is new
            if mail_status != user_to_update.mail_status:
                update_src, add_cols = self._set_mail_status(
                    update_src,
                    mail_status,
                    user=user_to_update,
                    action=action_type,
                )
                cols_to_upd.extend(add_cols)
            else:
                # ordinary user cannot modify major data if external validation is on
                keep_active = self._keep_active(current_user)
                update_src.status = int(keep_active and mail_status is True)
                cols_to_upd.append(User.status)
                # unverified email: the deactivated user gets the confirmation mail
                self._conditional_email_verification(
                    update_src, user_to_update, action_type
                )
                update_src.mail_status_date = DateTime.now_time()
                cols_to_upd.append(User.mail_status_date)
            ask_activate = self._ask_activate_on(
                update_src, user_to_update, cols_to_upd, mail_status
            )
        if ask_activate is None and len(cols_to_upd) == 0:
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_NOTHING_DONE],
            )
        self._model_to_db(
            user_to_update,
            update_src,
            cols_to_upd=cols_to_upd,
            actions=actions,
        )
        logger.info("User %s :  '%s'" % (action_type.name, user_to_update.email))
        if pending_email is not None and self._uservalidation is not None:
            # the user is disconnected until the new email is confirmed or logs in again with the previous one
            RefreshTokenService.revoke_all_for_user(self.session, user_to_update.id)
            self.session.commit()
            # the token carries the new email, the previous one is informed
            self._uservalidation.request_email_verification(
                pending_email,
                self._get_assistance_email(),
                action=ActivationType.update,
                id=user_to_update.id,
                previous_email=user_to_update.email,
            )
        # condition send validation request email only if not is_admin and account_validation is "on"
        self._conditional_validation(
            user_to_update,
            ask_activate,
            inform_about_status,
            action_type,
        )

    def _get_assistance_email(self) -> str:
        return self.config.get_app_manager()[1]

    def _get_validation_emails(self) -> List[str]:
        if len(self._validation_emails) == 0:
            users_admins = self.get_users_admins()
            if len(users_admins) > 0:
                self._validation_emails = [u.email for u in users_admins]
            else:
                raise HTTPException(
                    status_code=422,
                    detail=[DETAIL_NO_USERS_ADMIN],
                )
        return self._validation_emails

    def _conditional_email_verification(
        self,
        update_src: UserModelWithRights,
        user_to_update: User,
        action_type: ActivationType,
    ) -> None:
        if self._uservalidation:
            if (
                self.verify_email
                and update_src.status == UserStatus.inactive
                and user_to_update.mail_status is False
            ):
                assistance_email = self._get_assistance_email()
                self._uservalidation.request_email_verification(
                    update_src.email,
                    assistance_email,
                    action_type,
                    user_to_update.id,
                    user_to_update.email,
                )

    def _conditional_validation(
        self,
        user_to_update: User,
        ask_activate: Optional[bool],
        inform_about_status: bool,
        action_type: ActivationType,
    ) -> None:
        # check if we have to send activation request email
        if self._uservalidation:
            if ask_activate:
                validation_emails = self._get_validation_emails()
                self._uservalidation.request_activate_user(
                    UserModelWithRights.model_validate(user_to_update),
                    validation_emails=validation_emails,
                    action=action_type.value,
                )
            elif inform_about_status:
                if user_to_update.status is None:
                    raise HTTPException(
                        status_code=422,
                        detail=[DETAIL_INVALID_STATUS],
                    )
                status_name = UserStatus(user_to_update.status).name
                assistance_email = self._get_assistance_email()
                self._uservalidation.inform_user_status(
                    UserModelWithRights.model_validate(user_to_update),
                    assistance_email,
                    status_name=status_name,
                )

    @staticmethod
    def _is_major_data_change(
        update_src: UserModelWithRights,
        user_to_update: User,
    ):
        major_fields = [
            "name",
            "email",
            "organisation",
            "usercreationreason",
            "country",
            # "orcid",
        ]
        for f in major_fields:
            new_val = getattr(update_src, f)
            if (
                f == "usercreationreason"
                and user_to_update.id is not None
                and new_val is None
            ):
                continue
            if new_val != getattr(user_to_update, f):
                return True
        return False

    def _is_valid_user_throw(self, mod_src: UserModelWithRights, user_id: int) -> None:
        # check if another user exists with the same new name or new email
        self._has_identical_user_throw(
            mod_src.__dict__,
            False,
            user_id,
        )
        # check if it's a valid email - check should be done before exists but has to be compatible with data history
        if self._uservalidation is None:
            if mod_src.name == "":
                raise HTTPException(
                    status_code=422,
                    detail=[DETAIL_CANT_CHECK_VALIDITY],
                )
        elif not self._uservalidation.is_valid_email(mod_src.email):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_INVALID_EMAIL],
            )

    def _keep_active(self, current_user: Optional[User] = None) -> bool:
        # check if required to change active state of user for revalidation
        if not self.account_validation:
            return True
        if current_user is None:
            return not self.account_validation
        else:
            is_admin = self._current_is_admin(current_user)
            return is_admin or not self.account_validation

    def _get_active_user_by_email(self, email: str) -> Optional[User]:
        qry = (
            self.ro_session.query(User)
            .filter(func.lower(User.email) == func.lower(email))
            .filter(User.status == UserStatus.active.value)
        )
        users = qry.all()
        if len(users) == 1:
            return users[0]
        return None

    def _verify_captcha_throw(self, no_bot: Optional[List[str]]) -> None:
        recaptcha = HomeCaptcha(str(self.config.get_mailservice_secret_key() or ""))
        # verify_captcha throws exception
        recaptcha.verify_captcha(no_bot)

    def _set_mail_status(
        self,
        update_src: UserModelWithRights,
        mail_status: bool,
        user: Optional[User] = None,
        action: Optional[ActivationType] = None,
    ) -> Tuple[UserModelWithRights, List[Any]]:
        """
        modify user mail_status
        """
        status_cols: List[Any] = []
        has_to_refresh = action == ActivationType.refresh
        if (
            has_to_refresh is False
            and user is not None
            and str(user.email or "").lower() == str(update_src.email or "").lower()
            and mail_status == update_src.mail_status
        ) or self.verify_email is False:
            return update_src, status_cols
        if action is None:
            action = ActivationType.create
        if (
            (mail_status is False or has_to_refresh is True)
            and self._uservalidation is not None
            and (user is None or not self._current_is_admin(user))
        ):
            if user is None:
                previous_email = None
            else:
                previous_email = user.email
            assistance_email = self._get_assistance_email()
            self._uservalidation.request_email_verification(
                update_src.email,
                assistance_email,
                action=action,
                id=update_src.id,
                previous_email=previous_email,
            )
            logger.info(
                "User email [%s] '%s' : requested verification '%s'"
                % (str(update_src.id), action, update_src.email)
            )
        if has_to_refresh:
            update_src.mail_status_date = DateTime.now_time()
            status_cols = [User.mail_status_date]
        else:
            update_src.mail_status = mail_status
            status_cols.append(User.mail_status)
            # confirming the email does not deactivate an active user
            keep_active = self._keep_active() or (
                user is not None and user.status == UserStatus.active.value
            )
            update_src.status = int(keep_active and mail_status is True)
            if user is None or update_src.status != user.status:
                status_cols.append(User.status)
        return update_src, status_cols

    @staticmethod
    # https://support.orcid.org/hc/en-us/articles/360006897674-Structure-of-the-ORCID-Identifier
    # TODO use to verify orcid
    def generate_check_digit(base_digits: str):
        total = 0
        for i in range(0, len(base_digits)):
            digit = int(base_digits[i])
            total = (total + digit) * 2
        remainder = total % 11
        result = (12 - remainder) % 11
        if result == 10:
            return "X"
        return str(result)

    # user activation after validation
    def _set_user_status(
        self,
        current_user: User,
        user_id: UserIDT,
        status: UserStatus,
        comment: Optional[str] = None,
    ) -> None:
        """
        admin modify user status, status_admin_comment and status_date
        """
        if status is None:
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_INVALID_STATUS],
            )

        if not self._current_is_admin(current_user, True):
            raise HTTPException(status_code=403, detail=[NOT_AUTHORIZED])
        inactive_user: Optional[User] = self.session.get(User, user_id)
        if inactive_user is None:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        cols_to_upd: List[InstrumentedAttribute] = []
        update_src = UserModelWithRights.model_validate(inactive_user)
        if inactive_user.status != status.value:
            update_src.status = status.value
            update_src.status_date = DateTime.now_time()
            cols_to_upd = [User.status, User.status_date]
        if comment != inactive_user.status_admin_comment:
            update_src.status_admin_comment = str(comment or "")
            cols_to_upd.append(User.status_admin_comment)
        if len(cols_to_upd):
            self._model_to_db(
                inactive_user,
                update_src,
                cols_to_upd=cols_to_upd,
            )
        if self._uservalidation:
            user_profile = UserModelWithRights.model_validate(inactive_user)
            assistance_email = self._get_assistance_email()
            if self.account_validation is True and status == UserStatus.pending:
                # reason can be empty when all validation dialog is made via email -
                # if requested : add an admin_comment field to the user account and send it to explain what needs to be modified in the reminder to the user. ticket number can be included
                self._uservalidation.request_user_to_modify_profile(
                    user_profile,
                    assistance_email,
                    reason=str(comment or ""),
                    action=ActivationType.update,
                )
            else:
                status_name = status.name
                self._uservalidation.inform_user_status(
                    user_profile,
                    assistance_email,
                    status_name=status_name,
                )

    def _refresh_mail_status_throw(
        self,
        user: User,
        update_src: UserModelWithRights,
        token: Optional[str] = None,
        password: Optional[str] = None,
    ) -> Tuple[UserModelWithRights, List]:
        if (
            self.verify_email is not True
            or user.mail_status is True
            or self._uservalidation is None
        ):
            return update_src, []
        mail_status: bool = user.mail_status is True
        if token is not None:
            email = self._uservalidation.get_email_from_token(token)
            user_id = self._uservalidation.get_id_from_token(token)
            mail_status = True
            if (
                str(email or "").lower() == str(user.email or "").lower()
                and user_id == user.id
            ):
                self._verify_and_update_password_throw(str(password), user)
            if user.id == -1:
                action = ActivationType.create
            else:
                # update status
                action = ActivationType.update
        else:
            action = ActivationType.refresh
        update_src, add_cols = self._set_mail_status(
            update_src, mail_status, user=user, action=action
        )
        return update_src, add_cols

    def _pending_email_from_token(
        self, user: User, token: Optional[str]
    ) -> Optional[str]:
        """
        The new email requested by the user, when the token was sent to confirm an email change.
        """
        if not token or self.verify_email is not True or self._uservalidation is None:
            return None
        email = self._uservalidation.get_email_from_token(token)
        user_id = self._uservalidation.get_id_from_token(token)
        if (
            email is None
            or user_id != user.id
            or email.lower() == str(user.email or "").lower()
        ):
            return None
        return email

    def _confirm_pending_email_throw(
        self,
        user: User,
        update_src: UserModelWithRights,
        pending_email: str,
        password: Optional[str],
    ) -> Tuple[UserModelWithRights, List]:
        """
        The user confirmed the new email: it replaces the current one.
        With account validation, the account then waits for the users admins validation.
        """
        # the link alone must not move the account to another email
        self._verify_and_update_password_throw(str(password), user)
        # the email may have been taken since the request
        self._has_identical_user_throw({"email": pending_email}, False, user.id)
        update_src.email = pending_email
        update_src.mail_status = True
        update_src.mail_status_date = DateTime.now_time()
        cols: List[Any] = [User.email, User.mail_status, User.mail_status_date]
        if self.account_validation is True:
            update_src.status = UserStatus.inactive.value
            cols.append(User.status)
        return update_src, cols

    def _refresh_any_status(
        self,
        user_id: UserIDT,
        token: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        self._uservalidation = self._is_validation_active_throw()
        user: Optional[User] = self.session.get(User, user_id)
        if user is None or user.status == UserStatus.blocked.value:
            # no action if wrong id or user is blocked
            raise HTTPException(status_code=403, detail=[NOT_AUTHORIZED])
        cols_to_upd = []
        now = DateTime.now_time()
        update_src = UserModelWithRights.model_validate(user)
        # delay between emails is too short
        token_age = [SHORT_TOKEN_AGE, PROFILE_TOKEN_AGE]
        if user.status_date is not None:
            datenow = now - user.status_date.replace(tzinfo=timezone.utc)
        else:
            datenow = now - (now - timedelta(days=2))
        if token is None and (
            user.status == UserStatus.active.value
            or (
                user.status_date
                and datenow
                < timedelta(
                    hours=token_age[
                        int(user.mail_status is not None and user.mail_status is True)
                    ]
                )
            )
        ):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_NOTHING_DONE],
            )
        pending_email = self._pending_email_from_token(user, token)
        # the link verified the email of an account left inactive
        confirmed_inactive = False
        if pending_email is not None:
            update_src, add_cols = self._confirm_pending_email_throw(
                user, update_src, pending_email, password
            )
            cols_to_upd.extend(add_cols)
        elif self.verify_email is True and user.mail_status is not True and token:
            update_src, add_cols = self._refresh_mail_status_throw(
                user, update_src, token, password
            )
            cols_to_upd.extend(add_cols)
            confirmed_inactive = (
                update_src.mail_status is True
                and update_src.status == UserStatus.inactive.value
            )
        elif self.account_validation is True and user.mail_status is True:
            # mail_status is True and account_validation is True
            if user.status == UserStatus.pending.value:
                self._uservalidation.request_user_to_modify_profile(
                    UserModelWithRights.model_validate(user),
                    self._get_assistance_email(),
                    reason=user.status_admin_comment or "? no reason",
                    action=ActivationType.update,
                )
                update_src.status_date = now
                cols_to_upd.append(User.status_date)
            elif token and user.status == UserStatus.inactive.value:
                # send activation request to users administrators
                self._conditional_validation(
                    user,
                    ask_activate=True,
                    inform_about_status=False,
                    action_type=ActivationType.update,
                )
        else:
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_NOTHING_DONE],
            )
        if len(cols_to_upd):
            self._model_to_db(
                user,
                update_src,
                cols_to_upd=cols_to_upd,
            )
        if (
            pending_email is not None or confirmed_inactive
        ) and self.account_validation is True:
            # send activation request to users administrators: the email is confirmed
            self._conditional_validation(
                user,
                ask_activate=True,
                inform_about_status=False,
                action_type=ActivationType.update,
            )

    def _active_user(self, current_user_id: UserIDT) -> User:
        """
        The caller's active account, from the read-only session, else AccessDenied.
        """
        current_user = self.acl.require_user(Subject(current_user_id)).user
        assert current_user is not None  # for mypy
        return current_user

    def _current_is_admin(
        self, current_user: User, is_main_admin: bool = False
    ) -> bool:
        """
        check if current_user can admin users
        """
        is_admin = (
            current_user.status == UserStatus.active.value
            and current_user.has_role(Role.APP_ADMINISTRATOR)
            or current_user.has_role(Role.USERS_ADMINISTRATOR)
        )
        if is_admin and is_main_admin and self._uservalidation is not None:
            return current_user.has_role(Role.USERS_ADMINISTRATOR)
        return is_admin

    def _verify_temp_password(
        self, temp_password: str, temp: Optional[TempPasswordReset]
    ) -> bool:
        """
        Returns ``True`` if the temporary password is valid for the specified user id.
        :param temp_password: A plaintext password to verify
        """
        if temp is None:
            return False
        if self._pw_hasher.use_double_hash(temp.temp_password):
            verified = self._pw_hasher.pwd_context.verify(
                self._pw_hasher.get_hmac(temp_password), temp.temp_password
            )
        else:
            # Try with plaintext password.
            verified = self._pw_hasher.pwd_context.verify(
                temp_password, temp.temp_password
            )
        if not verified:
            raise HTTPException(
                status_code=401,
                detail=[NOT_AUTHORIZED],
            )
        return verified

    def reset_password(
        self,
        current_user_id: Optional[UserIDT],
        reset_req: ResetPasswordReq,
        no_bot: Optional[List[str]],
        token: Optional[str],
    ) -> UserIDT:
        """
        Reset a user password by creating a token and temporary password then sending the information and update the modified password.
        TODO : move to _uservalidation when Users model and "crud ops" are normalized

        :return: ID of the user whose password was reset (when token is provided)
                 or for whom a temporary reset password was set (when requesting reset email).
        """
        # active only when validation is on
        self._uservalidation = self._is_validation_active_throw()
        if current_user_id is not None:
            # TODO: Maybe Admin reset password of another user here. But need to care about token life and sent mail text.
            # reset only if not connected
            raise HTTPException(status_code=422, detail=[DETAIL_NOTHING_DONE])
        # Unauthenticated user asks to reset his password
        # Verify not a robot
        self._verify_captcha_throw(no_bot)
        if token:
            user_id = self._reset_password_with_token_throw(reset_req, token)
        else:
            # verify if the email exists in the db
            self._has_identical_user_throw(dict({"email": reset_req.email}), True)
            # store a temporary unique password in the db for the user_id
            user_id = self._set_temporary_password_throw(reset_req)

        return user_id

    def _reset_password_with_token_throw(
        self, reset_req: ResetPasswordReq, token: str
    ) -> UserIDT:
        self._uservalidation = self._is_validation_active_throw()
        if reset_req.password is None or not UserBO.is_strong_password(
            reset_req.password
        ):
            raise HTTPException(
                status_code=422,
                detail=[DETAIL_PASSWORD_STRENGTH_ERROR],
            )

        self._uservalidation.get_email_from_token(token)
        temp_password = self._uservalidation.get_reset_from_token(token)
        user_id = self._uservalidation.get_id_from_token(token)
        err = True
        if temp_password is not None and user_id != -1:
            user_to_reset: Optional[User] = self.session.get(User, user_id)
            if user_to_reset is not None:
                # find temporary password
                temp = self.ro_session.get(TempPasswordReset, user_id)
                if temp is not None:
                    verified = self._verify_temp_password(str(temp_password), temp)
                    if verified:
                        update_src = UserModelWithRights.model_validate(user_to_reset)
                        update_src.password = reset_req.password
                        self._model_to_db(
                            user_to_reset,
                            update_src,
                            [User.password],
                        )
                        # remove temp_user_reset row
                        temp_pw: Optional[TempPasswordReset] = self.session.query(
                            TempPasswordReset
                        ).get(user_to_reset.id)
                        self.session.delete(temp_pw)
                        self.session.commit()
                        err = False
        if err:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        return user_id

    def _set_temporary_password_throw(self, reset_req: ResetPasswordReq) -> UserIDT:
        # store a temporary unique password in the db for the user_id
        self._uservalidation = self._is_validation_active_throw()
        err = True
        email = str(reset_req.email or "")
        user_id = -1
        if email != "":
            user_ask_reset: Optional[User] = self._get_active_user_by_email(email)
            if user_ask_reset is not None:
                user_id = user_ask_reset.id
                temp_password = uuid4().hex
                hash_temp_password = self._pw_hasher.hash_password(temp_password)
                temp_rs: Optional[TempPasswordReset] = self.session.get(
                    TempPasswordReset, user_id
                )
                if temp_rs is None:
                    temp_rs = TempPasswordReset()
                    temp_rs.user_id = user_id
                    self.session.add(temp_rs)
                temp_rs.temp_password = hash_temp_password
                self.session.commit()
                user_profile = UserModelWithRights.model_validate(user_ask_reset)
                assistance_email = self._get_assistance_email()
                self._uservalidation.request_reset_password(
                    user_profile,
                    assistance_email,
                    temp_password=temp_password,
                )
                err = False
        if err:
            raise HTTPException(status_code=422, detail=[NOT_FOUND])
        return user_id
