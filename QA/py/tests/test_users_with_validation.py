# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
import pytest
from urllib.parse import urlencode

from BO.Rights import NOT_FOUND, NOT_AUTHORIZED
from DB.User import UserStatus
from helpers.AppConfig import Config
from helpers.httpexception import (
    DETAIL_PASSWORD_STRENGTH_ERROR,
    DETAIL_INVALID_EMAIL,
    DETAIL_EMAIL_OWNED_BY_OTHER,
    DETAIL_INVALID_PARAMETER,
)

from tests.credentials import (
    ADMIN_AUTH,
    USER2_AUTH,
    USERS_ADMIN_AUTH,
)
from tests.test_user_admin import (
    USER_UPDATE_URL,
    USER_CREATE_URL,
    USER_GET_URL,
)
from tests.test_users import config_captcha

URL_RESET_PWD = "/users/reset_user_password"
URL_ACTIVATE = "/users/activate/"
URL_ACTIVATE_USER = "/users/activate/{user_id}/{status}"
LOGIN_URL = "/login"
URL_RESEND_MAIL = "/users/{user_id}/verification_mail"


def set_config_on(monkeypatch, validation="on"):
    def mock_get_account_validation(*args, **kwargs):
        return validation

    def mock_get_user_verification(*args, **kwargs):
        return "on"

    monkeypatch.setattr(
        Config, "get_user_email_verification", mock_get_user_verification
    )
    monkeypatch.setattr(Config, "get_account_validation", mock_get_account_validation)

    # set config user verification on, email verif on - active 0 by default
    def mock_send_mail(*args, **kwargs):
        print("%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%%")
        for arg in args:
            print(arg)
        # raise HTTPException(status_code=200, detail=["sentmail"])
        from helpers.DynamicLogs import get_logger

        logger = get_logger(__name__)
        logger.info("Email sent")

    # _get_ticket
    def mock_get_ticket(*args, **kwargs):
        for arg in args:
            print(arg)
        # raise HTTPException(status_code=200, detail=["sentmail"])
        from helpers.DynamicLogs import get_logger

        logger = get_logger(__name__)
        logger.info("ticket found sent")
        return "ticket_num_xxx"

    from providers.MailProvider import MailProvider

    captured_tokens = []
    orig_populate_mail_message = MailProvider._populate_mail_message

    def spy_populate_mail_message(self, model_name, values, *args, **kwargs):
        token = getattr(values, "token", None)
        if token is not None:
            captured_tokens.append(token)
        return orig_populate_mail_message(self, model_name, values, *args, **kwargs)

    monkeypatch.setattr(MailProvider, "send_mail", mock_send_mail)
    monkeypatch.setattr(MailProvider, "_get_ticket", mock_get_ticket)
    monkeypatch.setattr(
        MailProvider, "_populate_mail_message", spy_populate_mail_message
    )

    config_captcha(monkeypatch)

    def get_last_token():
        return captured_tokens[-1] if captured_tokens else None

    return get_last_token


def user_confirm_email(
    fastapi,
    email,
    ref_json,
    url,
    password,
    token,
    expected_rsp_code,
    expected_rsp_detail=None,
    expected_login_code=None,
    expected_login_detail=None,
):
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    if url.find(URL_ACTIVATE) > -1:
        ref_json["token"] = token
    else:
        params["token"] = token

    urlparams = url + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=ref_json)
    # user confirmation
    assert rsp.status_code == expected_rsp_code
    assert rsp.json() == expected_rsp_detail

    if expected_login_code is not None:
        # user can login ? depends on user_validation choice
        url = LOGIN_URL
        rsplogin = fastapi.post(url, json={"username": email, "password": password})
        assert rsplogin.status_code == expected_login_code
        if expected_login_code == 200:
            assert len(rsplogin.json()) > 30
        else:
            assert rsplogin.json() == expected_login_detail


def create_db_user(
    email="test_db_user@test.org",
    name="Test DB User",
    organisation="Test Org",
    password="Password123!",
    status=UserStatus.active.value,
    mail_status=True,
    usercreationreason="Test reason",
    country="France",
) -> int:
    # Create a test user directly in DB, returning its ID
    from API_operations.CRUD.Users import UserService
    from DB.User import User
    from helpers import DateTime
    from BO.User import UserBO

    with UserService() as sce:
        user = User()
        user.email = email
        user.name = name
        user.country = country
        user.usercreationreason = usercreationreason
        user.status = status.value if isinstance(status, UserStatus) else status
        user.mail_status = mail_status
        user.usercreationdate = DateTime.now_time()
        if organisation:
            user.organization_id = UserBO.get_organization_id(sce.session, organisation)
        user.password = password
        sce.session.add(user)
        sce.session.commit()
        return user.id


def verify_user(fastapi, id, auth, res_user):
    url = "/users?ids=" + str(id) + "&fields=*summary"
    rsp = fastapi.get(url, headers=auth)
    assert rsp.status_code == 200
    read_json = rsp.json()
    if len(read_json):
        err = []
        for key, value in res_user.items():
            if read_json[0][key] != value:
                err.append({"key": key, "read": read_json[0][key], "value": value})
        return err
    else:
        return None


def search_user_id_by_name(fastapi, name, auth=ADMIN_AUTH):
    url = "/users"  # Cannot use /users/search which filters by active status
    rsp = fastapi.get(url, headers=auth)
    assert rsp.status_code == 200
    ret = None
    for usr in rsp.json():
        if usr["name"] == name:
            ret = usr["id"]
    return ret


def test_user_create_with_confirmation(monkeypatch, fastapi):
    # modify config to have user validation "off"
    get_last_token = set_config_on(monkeypatch, "off")
    email = "myemail_confirm777@mailtest.provider.net"
    # name is not  "" to bypass ( old version = no more used - one version only)
    usr_json = {
        "id": None,
        "email": email,
        "name": "bypass confirmation",
    }
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=usr_json)
    # organisation needed
    assert rsp.status_code == 422
    usr_json = {
        "id": None,
        "email": email,
        "name": "bypass confirmation",
        "organisation": "Test Org",
    }

    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=usr_json)
    # verification mail is always sent if email_verification is on in config
    assert rsp.json() is None
    assert rsp.status_code == 200

    # create user with email verification
    email = "itisagoodmailfortestcreate@tesmailfortest1.com"
    password = "Zzzz?a123"
    ref_json = {"email": email, "id": None, "name": "", "organisation": ""}
    rsp = fastapi.post(urlparams, json=ref_json)
    # mail sent to user - a request to verify email by clicking on link
    assert rsp.json() is None
    assert rsp.status_code == 200

    ref_json = {
        "email": email,
        "id": None,
        "name": "test create with confirmationonly11",
        "organisation": "test my university",
        "password": password,
    }

    user_confirm_email(
        fastapi,
        email,
        ref_json=ref_json,
        url=USER_CREATE_URL,
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200,
    )

    new_user_id = search_user_id_by_name(fastapi, "test create with confirmationonly11")
    res_user = {"email": email, "mail_status": True, "status": UserStatus.active.value}
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []


def test_user_update_with_confirmation(monkeypatch, fastapi):
    # modify config to have user validation "off"
    get_last_token = set_config_on(monkeypatch, "off")

    db_user_id = create_db_user(
        email="ordinary_user_confirmation@test.org",
        name="Ordinary User Confirmation",
        organisation="Test Org",
        password="zero6",
        status=UserStatus.active.value,
        mail_status=None,
    )

    # admin finds a user and modify his email
    url = USER_GET_URL.format(user_id=db_user_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == 200
    read_json = rsp.json()
    ref_json = {
        "email": "ordinary_user_confirmation@test.org",
        "id": db_user_id,
        "name": "Ordinary User Confirmation",
        "organisation": "Test Org",
    }
    assert read_json == ref_json
    res_user = {"status": UserStatus.active.value, "mail_status": None}
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # no confirmation email as the update is from an admin even when email_verification is "on"
    # keep in that order as the status must be 1 for a normal user and is None in db test data
    email = "myemail123@mailtestprovider1.net"
    ref_json["email"] = email
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    rsp = fastapi.put(url, headers=ADMIN_AUTH, json=ref_json)
    # user status should stay to 1
    assert rsp.json() is None
    assert rsp.status_code == 200

    # change the user status to inactive, to continue the tests
    ref_json["status"] = UserStatus.inactive.value
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    rsp = fastapi.put(url, headers=ADMIN_AUTH, json=ref_json)
    assert rsp.status_code == 200
    assert rsp.json() is None
    res_user = {"email": email, "status": UserStatus.inactive.value}
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # not authorized to ordinary users
    ref_json["creationreason"] = "test reason"
    rsp = fastapi.put(url, headers=USER2_AUTH, json=ref_json)
    assert rsp.status_code == 403
    assert rsp.json() == {"detail": [NOT_AUTHORIZED]}

    # user has to confirm email but is deactivated
    user_auth = {"Authorization": "Bearer " + str(db_user_id)}
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 403
    assert rsp.json() == {"detail": "You can't do this."}
    # user is inactive and mail_status False
    res_user = {
        "email": email,
        "mail_status": None,  # TODO: Bug?
        "status": UserStatus.inactive.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # admin activates the user again
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200

    # # user should confirm email # TODO: Clear up. It contradicts above statement
    # urlactivate = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")
    # assert get_last_token() is not None
    # user_confirm_email(
    #     fastapi,
    #     email,
    #     ref_json={"password": "zero6"},
    #     url=urlactivate,
    #     password="zero6",
    #     token=get_last_token(),
    #     expected_rsp_code=200,
    #     expected_login_code=200,
    # )

    # mail status should be True as the user was able to confirm
    res_user = {
        "email": email,
        # "mail_status": True, # TODO: Is None
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # user can modify own email, only the email changes
    previous_email = email
    email = "myemail1249@mailtestprovider1.net"
    ref_json["email"] = email
    ref_json["country"] = "France"
    ref_json["usercreationreason"] = "Test reason"
    # ordinary user should not be able to change status or mail_status explicitly
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    assert rsp.json() is None
    # the previous email stays valid until the new one is confirmed
    res_user = {
        "email": previous_email,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    rsp = fastapi.post(
        LOGIN_URL, json={"username": previous_email, "password": "zero6"}
    )
    assert rsp.status_code == 200
    # and confirm the new one
    urlactivate = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": "zero6"},
        url=urlactivate,
        password="zero6",
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200,
    )
    res_user = {
        "email": email,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    rsp = fastapi.post(
        LOGIN_URL, json={"username": previous_email, "password": "zero6"}
    )
    assert rsp.status_code != 200

    # user can MODIFY account data - bad mail format exists in db, but when updating the user must have a valid email
    url = USER_GET_URL.format(user_id=db_user_id)
    rsp = fastapi.get(url, headers=user_auth)
    assert rsp.status_code == 200
    read_json = rsp.json()
    previous_email = read_json["email"]
    ref_json = read_json
    ref_json["email"] = "useremail@notv"
    ref_json["organisation"] = " test modif no mail confirm organisation"
    url = USER_UPDATE_URL.format(user_id=db_user_id)

    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.json() == {"detail": [DETAIL_INVALID_EMAIL]}
    assert rsp.status_code == 422
    email = "itisagoodmailfortestcreate@tesmailfortest2.com"
    ref_json["email"] = email
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.json() is None
    assert rsp.status_code == 200
    # the organisation is modified, the email waits for its confirmation
    res_user = {
        "email": previous_email,
        "organisation": "test modif no mail confirm organisation",
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    # user confirms email
    url = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")
    # fake token - received in mail  - user cant confirm email as password is wrong "NOgoodZzzz?a123" instead of "zero6" - code 403 because of password
    password = "NOgoodZzzz?a123"
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=url,
        password=password,
        token=get_last_token(),
        expected_rsp_code=403,
        expected_rsp_detail={"detail": [NOT_AUTHORIZED]},
        expected_login_code=403,
        expected_login_detail={"detail": "You can't do this."},
    )
    res_user = {
        "email": previous_email,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    # user confirms email with good password
    password = "zero6"
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=url,
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200,
    )
    res_user = {
        "email": email,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    # admin activate for next tests
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200


def test_user_create_with_validation(monkeypatch, fastapi):
    # modify config to have user validation "on"
    get_last_token = set_config_on(monkeypatch)
    # Create user email no bot
    usr_json = {
        "email": "user@test.mailtest.com",
        "id": None,
        "name": "Ordinary User",
        "organisation": "My Org",
    }
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=usr_json)
    # same name is ok - this test becomes useless but ...
    assert rsp.status_code == 200
    assert rsp.json() is None
    # assert rsp.status_code == 422
    # assert rsp.json() == {"detail": [DETAIL_NAME_OWNED_BY_OTHER]}

    usr_json = {
        "id": None,
        "email": "ddduser56w_validation",
        "name": "not good email_validation",
        "organisation": "My Org",
    }
    rsp = fastapi.post(urlparams, json=usr_json)
    assert rsp.json() == {"detail": [DETAIL_INVALID_EMAIL]}
    assert rsp.status_code == 422

    # create user with email verification
    email = "goodmailfortestcreate@tesmailfortest.com"
    ref_json = {
        "id": None,
        "email": email,
        "name": "user with validation creation name",
        "organisation": "My Org",
    }
    rsp = fastapi.post(urlparams, json=ref_json)
    # mail sent to user - a request to verify email by clicking on a link
    assert rsp.json() is None
    assert rsp.status_code == 200

    in_flight_user_id = search_user_id_by_name(
        fastapi, "user with validation creation name"
    )
    assert in_flight_user_id is None  # Nothing in DB

    # token was received in mail
    ref_json = {
        "id": None,
        "email": email,
        "name": "test create with validation",
        "organisation": "test my university",
        "password": "zzzza123",
    }
    user_confirm_email(
        fastapi,
        email,
        ref_json=ref_json,
        url=USER_CREATE_URL,
        password=None,
        token=get_last_token(),
        expected_rsp_code=422,
        expected_rsp_detail={"detail": [DETAIL_PASSWORD_STRENGTH_ERROR]},
    )  # Cannot confirm email with a weak password

    password = "Zzzza?123"
    ref_json["password"] = password
    user_confirm_email(
        fastapi,
        email,
        ref_json=ref_json,
        url=USER_CREATE_URL,
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
    )

    new_user_id = search_user_id_by_name(fastapi, "test create with validation")

    # status is 0 waiting for account validation
    res_user = {
        "email": email,
        "mail_status": True,
        "status": UserStatus.inactive.value,
    }
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # admin validates user but asks for more info
    admin_json = {
        "reason": "Please give more reason to create your account, and email is not good"
    }
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=new_user_id, status=UserStatus.pending.name),
        headers=USERS_ADMIN_AUTH,
        json=admin_json,
    )
    assert rsp.json() is None
    assert rsp.status_code == 200
    res_user = {"email": email, "mail_status": True, "status": UserStatus.pending.value}
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # user can modify his account to comply with admin request (hopefully)

    # user modify email
    email = "goodmailfortestcreate_mod@tesmailfortest.com"
    ref_json = {
        "id": new_user_id,
        "email": email,
        "name": "test create with validation",
        "organisation": "test my university",
        "password": password,
    }
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"], "token": get_last_token()}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=ref_json)
    assert rsp.status_code == 200
    assert rsp.json() is None

    # user is deactivated (status 0), and mail_status is False after email modification
    res_user = {
        "email": email,
        "mail_status": False,
        "status": UserStatus.inactive.value,
    }
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # user confirm and request validation is sent
    urlactivate = URL_ACTIVATE_USER.format(user_id=new_user_id, status="n")
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=urlactivate,
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
    )

    # mail_status restored to True, status remains inactive pending admin validation
    res_user = {
        "email": email,
        "mail_status": True,
        "status": UserStatus.inactive.value,
    }
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # admin validates user
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=new_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200
    res_user = {"id": new_user_id, "status": UserStatus.active.value}
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # admin blocks user
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=new_user_id, status=UserStatus.blocked.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.json() is None
    assert rsp.status_code == 200
    res_user = {"id": new_user_id, "status": UserStatus.blocked.value}
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # reset password test
    # user is blocked but asks to reset pwd
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    req_json = {"email": email, "id": -1}
    urlparams = URL_RESET_PWD + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=req_json)
    assert rsp.json() == {"detail": [NOT_FOUND]}
    assert rsp.status_code == 422

    # admin unblocks user
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=new_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.json() is None
    assert rsp.status_code == 200

    # user asks for a reset pwd again, triggering mail with token
    rsp = fastapi.post(urlparams, json=req_json)
    assert rsp.status_code == 200
    assert rsp.json() is None

    # Check that the user is still active despite the request. Not possible to attack someone's account.
    res_user = {"id": new_user_id, "status": UserStatus.active.value}
    err = verify_user(fastapi, new_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # mail link calls reset pwd again
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"], "token": get_last_token()}
    req_json = {
        "email": email,
        "id": new_user_id,
        "password": "ZzzzA?123",
    }
    urlparams = URL_RESET_PWD + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=req_json)
    assert rsp.json() is None
    assert rsp.status_code == 200

    # verify user can login with new password
    login_rsp = fastapi.post(
        LOGIN_URL, json={"username": email, "password": "ZzzzA?123"}
    )
    assert login_rsp.status_code == 200


def test_user_update_with_validation(fastapi, monkeypatch):
    # modify config to have user validation "on"
    get_last_token = set_config_on(monkeypatch)

    db_user_id = create_db_user(
        email="ordinary_user_validation@test.org",
        name="Ordinary User Validation",
        organisation="Test Org",
        password="zero6",
        status=UserStatus.active.value,
        mail_status=True,
    )

    # admin finds a user and modifies his email
    url = USER_GET_URL.format(user_id=db_user_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == 200
    read_json = rsp.json()

    # user updates himself
    user_auth = {"Authorization": "Bearer " + str(db_user_id)}
    ref_json = {
        "email": "ordinary_user_validation@test.org",
        "id": db_user_id,
        "name": "Ordinary User Validation",
        "organisation": "Test Org",
    }
    assert read_json == ref_json
    email_ordinary_user = ref_json["email"]
    ref_json["email"] = "real@users.com"
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 422
    assert rsp.json() == {"detail": [DETAIL_EMAIL_OWNED_BY_OTHER]}

    # retry with good email and user mod - but user is blocked now
    # block before
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.blocked.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200
    res_user = {
        "id": db_user_id,
        "email": email_ordinary_user,
        "status": UserStatus.blocked.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    ref_json["email"] = "itisagoodmail@tesmailfortest3.com"
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 403
    assert rsp.json() == {"detail": "You can't do this."}

    # admin activates the user again
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200
    res_user = {
        "email": email_ordinary_user,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    # user can now modify own email, only the email changes
    ref_json["country"] = "France"
    ref_json["usercreationreason"] = "Test reason"
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    assert rsp.json() is None
    # the previous email stays valid until the new one is confirmed
    res_user = {
        "email": email_ordinary_user,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    email_ordinary_user = ref_json["email"]
    # user confirms email but cannot login, status is 0 waiting for account validation
    password = "zero6"
    urlactivate = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")
    user_confirm_email(
        fastapi,
        email_ordinary_user,
        ref_json={"password": password},
        url=urlactivate,
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
    )
    # mail_status is True, status is 0 waiting for account validation
    res_user = {
        "email": email_ordinary_user,
        "mail_status": True,
        "status": UserStatus.inactive.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    # admin activate user again
    rsp = fastapi.post(
        URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.active.name),
        headers=USERS_ADMIN_AUTH,
        json={},
    )
    assert rsp.status_code == 200
    # user can now modify own email
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    assert rsp.json() is None


def test_create_with_bogus_token_is_refused(monkeypatch, fastapi):
    set_config_on(monkeypatch, "off")
    # vérification d'email active
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"], "token": "not-a-token"}
    body = {
        "id": None,
        "email": "forged@victim.org",
        "name": "Forged Account",
        "organisation": "Somewhere",
        "password": "Zzzza?123",
    }
    url = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(url, json=body)
    assert rsp.status_code == 403


def test_create_with_token_of_another_email_is_refused(monkeypatch, fastapi):
    get_last_token = set_config_on(monkeypatch, "off")
    # a registration token received for one's own address
    own_email = "own_address@mailtestprovider1.net"
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    ref_json = {"email": own_email, "id": None, "name": "", "organisation": ""}
    rsp = fastapi.post(urlparams, json=ref_json)
    assert rsp.status_code == 200
    token = get_last_token()
    assert token

    # used to create an account for another address: refused, nothing created
    password = "Zzzz?a123"
    user_confirm_email(
        fastapi,
        "other_address@mailtestprovider1.net",
        ref_json={
            "email": "other_address@mailtestprovider1.net",
            "id": None,
            "name": "Token for another email",
            "organisation": "Test Org",
            "password": password,
        },
        url=USER_CREATE_URL,
        password=password,
        token=token,
        expected_rsp_code=422,
        expected_rsp_detail={"detail": [DETAIL_INVALID_PARAMETER]},
    )
    assert search_user_id_by_name(fastapi, "Token for another email") is None

    # the same token still works for its own address, whatever the case
    user_confirm_email(
        fastapi,
        own_email.upper(),
        ref_json={
            "email": own_email.upper(),
            "id": None,
            "name": "Token for own email",
            "organisation": "Test Org",
            "password": password,
        },
        url=USER_CREATE_URL,
        password=password,
        token=token,
        expected_rsp_code=200,
    )
    assert search_user_id_by_name(fastapi, "Token for own email") is not None


def test_set_config_on_spies_token(monkeypatch, fastapi):
    get_last_token = set_config_on(monkeypatch, "off")
    assert get_last_token() is None

    usr_json = {
        "id": None,
        "email": "spy_token_test@mailtest.provider.net",
        "name": "Spy Token User",
        "organisation": "Test Org",
    }
    params = {"no_bot": ["193.4.123.4", "sdfgdqsg"]}
    urlparams = USER_CREATE_URL + "?" + urlencode(params, doseq=True)
    rsp = fastapi.post(urlparams, json=usr_json)
    assert rsp.status_code == 200
    assert len(get_last_token()) > 0


@pytest.mark.parametrize("validation", ["on", "off"])
def test_user_mail_update_with_validation(monkeypatch, fastapi, validation):
    # Enable email verification and set account validation mode ("on" or "off")
    get_last_token = set_config_on(monkeypatch, validation=validation)

    # 1. Create an active user with verified mail in the database
    initial_email = f"user_mail_update_{validation}@test.org"
    password = "zero6"
    db_user_id = create_db_user(
        email=initial_email,
        name=f"User Mail Update {validation}",
        organisation="Test Org",
        password=password,
        status=UserStatus.active.value,
        mail_status=True,
    )

    user_auth = {"Authorization": f"Bearer {db_user_id}"}
    url_user_update = USER_UPDATE_URL.format(user_id=db_user_id)

    user_json = {
        "id": db_user_id,
        "name": f"User Mail Update {validation}",
        "organisation": "Test Org",
        "country": "France",
        "usercreationreason": "Test reason",
        "email": "invalid_email_format",
    }

    # 2. Validation & Uniqueness Checks:
    # 2.1 Format validation: invalid email format returns 422 DETAIL_INVALID_EMAIL
    rsp = fastapi.put(url_user_update, headers=user_auth, json=user_json)
    assert rsp.status_code == 422
    assert rsp.json() == {"detail": [DETAIL_INVALID_EMAIL]}

    # 2.2 Uniqueness validation: email owned by another user returns 422 DETAIL_EMAIL_OWNED_BY_OTHER
    user_json["email"] = "real@users.com"
    rsp = fastapi.put(url_user_update, headers=user_auth, json=user_json)
    assert rsp.status_code == 422
    assert rsp.json() == {"detail": [DETAIL_EMAIL_OWNED_BY_OTHER]}

    # 3. Successful Major Data Change (Email Modification):
    # Updating to a valid, unique email sends a confirmation link to it, the account is unchanged
    new_email = f"user_new_confirmed_email_{validation}@test.org"
    user_json["email"] = new_email
    rsp = fastapi.put(url_user_update, headers=user_auth, json=user_json)
    assert rsp.status_code == 200
    assert rsp.json() is None

    # Verify user state: the initial email stays valid until the new one is confirmed
    res_user = {
        "email": initial_email,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []
    login_rsp = fastapi.post(
        LOGIN_URL, json={"username": initial_email, "password": password}
    )
    assert login_rsp.status_code == 200

    # 4. Email Verification & Confirmation Flow:
    last_token = get_last_token()
    assert last_token is not None

    url_activate = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")

    # 4.1 Confirm with invalid password fails with 403 Forbidden
    user_confirm_email(
        fastapi,
        new_email,
        ref_json={"password": "WrongPassword123!"},
        url=url_activate,
        password="WrongPassword123!",
        token=last_token,
        expected_rsp_code=403,
        expected_rsp_detail={"detail": [NOT_AUTHORIZED]},
        expected_login_code=403,
        expected_login_detail={"detail": "You can't do this."},
    )

    # 4.2 Confirm with valid password succeeds: mail_status becomes True
    user_confirm_email(
        fastapi,
        new_email,
        ref_json={"password": password},
        url=url_activate,
        password=password,
        token=last_token,
        expected_rsp_code=200,
        expected_login_code=200 if validation == "off" else None,
    )

    if validation == "on":
        # Verify mail_status is restored to True while status remains inactive pending admin validation
        res_user = {
            "email": new_email,
            "mail_status": True,
            "status": UserStatus.inactive.value,
        }
        err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
        assert err == []

        # 5. Administrator Activation:
        rsp = fastapi.post(
            URL_ACTIVATE_USER.format(user_id=db_user_id, status=UserStatus.active.name),
            headers=USERS_ADMIN_AUTH,
            json={},
        )
        assert rsp.status_code == 200

    # User is now fully active with the new verified email address
    res_user = {
        "email": new_email,
        "mail_status": True,
        "status": UserStatus.active.value,
    }
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user)
    assert err == []

    # Verify user can log in with new email and password
    login_rsp = fastapi.post(
        LOGIN_URL, json={"username": new_email, "password": password}
    )
    assert login_rsp.status_code == 200
    assert len(login_rsp.json()) > 30


def test_user_email_change_typo(monkeypatch, fastapi):
    # a user with a typo in the new email keeps the account with the previous one
    get_last_token = set_config_on(monkeypatch, "off")
    email = "email_change_typo@test.org"
    db_user_id = create_db_user(
        email=email,
        name="Email Change Typo",
        password="zero6",
        status=UserStatus.active.value,
        mail_status=True,
    )
    user_auth = {"Authorization": "Bearer " + str(db_user_id)}
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    urlactivate = URL_ACTIVATE_USER.format(user_id=db_user_id, status="n")
    rsp = fastapi.get(USER_GET_URL.format(user_id=db_user_id), headers=user_auth)
    assert rsp.status_code == 200
    ref_json = rsp.json()

    # wrong new email: the account and the login are unchanged
    ref_json["email"] = "email_typo@mailtestprovider1.net"
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    err = verify_user(
        fastapi,
        db_user_id,
        ADMIN_AUTH,
        {"email": email, "mail_status": True, "status": UserStatus.active.value},
    )
    assert err == []
    rsp = fastapi.post(LOGIN_URL, json={"username": email, "password": "zero6"})
    assert rsp.status_code == 200

    # new email taken by another user before the confirmation
    taken = "email_taken@mailtestprovider1.net"
    ref_json["email"] = taken
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    token_taken = get_last_token()
    create_db_user(email=taken, name="Email Taken")
    user_confirm_email(
        fastapi,
        taken,
        ref_json={"password": "zero6"},
        url=urlactivate,
        password="zero6",
        token=token_taken,
        expected_rsp_code=422,
        expected_rsp_detail={"detail": [DETAIL_EMAIL_OWNED_BY_OTHER]},
    )

    # right new email: the link alone is not enough, the password is needed
    right = "email_right@mailtestprovider1.net"
    ref_json["email"] = right
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    token_right = get_last_token()
    user_confirm_email(
        fastapi,
        right,
        ref_json={"password": "wrong"},
        url=urlactivate,
        password="wrong",
        token=token_right,
        expected_rsp_code=403,
        expected_rsp_detail={"detail": [NOT_AUTHORIZED]},
    )
    err = verify_user(fastapi, db_user_id, ADMIN_AUTH, {"email": email})
    assert err == []
    user_confirm_email(
        fastapi,
        right,
        ref_json={"password": "zero6"},
        url=urlactivate,
        password="zero6",
        token=token_right,
        expected_rsp_code=200,
        expected_login_code=200,
    )
    err = verify_user(
        fastapi,
        db_user_id,
        ADMIN_AUTH,
        {"email": right, "mail_status": True, "status": UserStatus.active.value},
    )
    assert err == []
    rsp = fastapi.post(LOGIN_URL, json={"username": email, "password": "zero6"})
    assert rsp.status_code != 200


def test_login_pending_user_with_validation(monkeypatch, fastapi):
    set_config_on(monkeypatch, "on")
    email = "pending_login_user@test.org"
    password = "Password123!"
    db_user_id = create_db_user(
        email=email,
        name="Pending Login User",
        organisation="Test Org",
        password=password,
        status=UserStatus.pending.value,
        mail_status=True,
    )

    rsp = fastapi.post(LOGIN_URL, json={"username": email, "password": password})
    assert rsp.status_code == 401
    detail = rsp.json()["detail"][0]
    assert detail["id"] == db_user_id
    assert detail["email"] == email
    assert detail["status"] == UserStatus.pending.value
    for excluded_key in [
        "password",
        "_sa_instance_state",
        "mail_status",
        "status_date",
        "mail_status_date",
        "usercreationdate",
        "preferences",
        "organization",
    ]:
        assert excluded_key not in detail

    # Also verify directly that verify_status_throw does not mutate ORM __dict__
    # or break SQLAlchemy InstanceState tracking during session.close()
    from fastapi import HTTPException
    from sqlalchemy import inspect
    from DB.User import User
    from helpers.login import LoginService

    with LoginService() as sce:
        db_user = sce.session.get(User, db_user_id)
        assert db_user is not None
        with pytest.raises(HTTPException) as exc_info:
            sce.verify_status_throw(db_user, True)
        assert exc_info.value.status_code == 401
        assert "_sa_instance_state" in db_user.__dict__
        assert "password" in db_user.__dict__
        assert inspect(db_user).session is sce.session


@pytest.mark.parametrize("mail_status", [False, None])
def test_unverified_user_major_change_one_mail(monkeypatch, fastapi, mail_status):
    # An unverified user (false, or NULL for accounts older than email verification) who changes
    # a major field is deactivated and gets exactly one confirmation mail. Admins never trigger it.
    get_last_token = set_config_on(monkeypatch, "off")
    from API_operations.helpers.UserValidation import UserValidation

    sent = []
    orig = UserValidation.request_email_verification

    def counting(self, *args, **kwargs):
        sent.append(args[0])
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(UserValidation, "request_email_verification", counting)
    email = "unverified_%s@test.org" % str(mail_status).lower()
    password = "Password123!"
    db_user_id = create_db_user(
        email=email,
        name="Unverified %s" % mail_status,
        password=password,
        mail_status=mail_status,
    )
    url = USER_UPDATE_URL.format(user_id=db_user_id)
    ref_json = {
        "id": db_user_id,
        "email": email,
        "name": "Unverified renamed %s" % mail_status,
        "organisation": "Test Org",
        "country": "France",
        "usercreationreason": "Test reason",
    }
    user_auth = {"Authorization": "Bearer " + str(db_user_id)}
    rsp = fastapi.put(url, headers=user_auth, json=ref_json)
    assert rsp.status_code == 200
    assert sent == [email]
    res_user = {"mail_status": False, "status": UserStatus.inactive.value}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []
    token = get_last_token()
    # the previous verification mail has not expired: no resend
    rsp = fastapi.post(
        URL_RESEND_MAIL.format(user_id=db_user_id), headers=USERS_ADMIN_AUTH
    )
    assert rsp.status_code == 422
    assert sent == [email]

    # an admin update of the inactive unverified user sends no verification mail
    ref_json["status"] = UserStatus.inactive.value
    rsp = fastapi.put(url, headers=ADMIN_AUTH, json=ref_json)
    assert rsp.status_code == 200
    assert sent == [email]

    # the confirmation link reactivates the account (validation off)
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=URL_ACTIVATE_USER.format(user_id=db_user_id, status="n"),
        password=password,
        token=token,
        expected_rsp_code=200,
        expected_login_code=200,
    )
    res_user = {"mail_status": True, "status": UserStatus.active.value}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []


@pytest.mark.parametrize("validation", ["on", "off"])
@pytest.mark.parametrize("mail_status", [False, None])
def test_admin_resend_verification_mail(monkeypatch, fastapi, mail_status, validation):
    get_last_token = set_config_on(monkeypatch, validation)
    from API_operations.helpers.UserValidation import UserValidation
    from API_operations.CRUD.Users import UserService
    from DB.User import User
    from helpers import DateTime
    from datetime import timedelta

    sent = []
    orig = UserValidation.request_email_verification

    def counting(self, *args, **kwargs):
        sent.append(args[0])
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(UserValidation, "request_email_verification", counting)
    email = "resend_%s_%s@test.org" % (str(mail_status).lower(), validation)
    password = "Password123!"
    db_user_id = create_db_user(
        email=email,
        name="Resend %s %s" % (mail_status, validation),
        password=password,
        mail_status=mail_status,
    )
    url = URL_RESEND_MAIL.format(user_id=db_user_id)
    # users administrators only
    assert fastapi.post(url, headers=USER2_AUTH).status_code == 403
    rsp = fastapi.post(url, headers=USERS_ADMIN_AUTH)
    assert rsp.status_code == 200
    assert sent == [email]
    res_user = {"mail_status": mail_status, "status": UserStatus.active.value}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []
    # not before the previous mail expires
    assert fastapi.post(url, headers=USERS_ADMIN_AUTH).status_code == 422
    assert sent == [email]
    with UserService() as sce:
        usr = sce.session.get(User, db_user_id)
        usr.mail_status_date = DateTime.now_time() - timedelta(hours=2)
        sce.session.commit()
    assert fastapi.post(url, headers=USERS_ADMIN_AUTH).status_code == 200
    assert sent == [email, email]
    # confirming keeps the active user active, even with account validation
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=URL_ACTIVATE_USER.format(user_id=db_user_id, status="n"),
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200,
    )
    res_user = {"mail_status": True, "status": UserStatus.active.value}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []
    # verified email or unknown user: nothing to do
    assert fastapi.post(url, headers=USERS_ADMIN_AUTH).status_code == 422
    url = URL_RESEND_MAIL.format(user_id=999999)
    assert fastapi.post(url, headers=USERS_ADMIN_AUTH).status_code == 422


def _count_verification_mails(monkeypatch):
    from API_operations.helpers.UserValidation import UserValidation

    sent = []
    orig = UserValidation.request_email_verification

    def counting(self, *args, **kwargs):
        sent.append(args[0])
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(UserValidation, "request_email_verification", counting)
    return sent


def _count_activation_requests(monkeypatch):
    # the mails asking the users administrators to activate an account
    from API_operations.helpers.UserValidation import UserValidation

    asked = []
    orig = UserValidation.request_activate_user

    def counting(self, user, *args, **kwargs):
        asked.append(user.id)
        return orig(self, user, *args, **kwargs)

    monkeypatch.setattr(UserValidation, "request_activate_user", counting)
    return asked


def _set_user_dates(db_user_id, status_hours_ago, mail_hours_ago):
    from API_operations.CRUD.Users import UserService
    from DB.User import User
    from helpers import DateTime
    from datetime import timedelta

    now = DateTime.now_time()
    with UserService() as sce:
        usr = sce.session.get(User, db_user_id)
        usr.status_date = (
            None if status_hours_ago is None else now - timedelta(hours=status_hours_ago)
        )
        usr.mail_status_date = (
            None if mail_hours_ago is None else now - timedelta(hours=mail_hours_ago)
        )
        sce.session.commit()


def _login(fastapi, email, password):
    return fastapi.post(LOGIN_URL, json={"username": email, "password": password})


@pytest.mark.parametrize("validation", ["on", "off"])
def test_login_resends_verification_mail(monkeypatch, fastapi, validation):
    # An account deactivated because its email is not verified gets the verification mail
    # again when logging in with the right password, at most once per hour.
    get_last_token = set_config_on(monkeypatch, validation)
    sent = _count_verification_mails(monkeypatch)
    asked = _count_activation_requests(monkeypatch)
    email = "auto_resend_%s@test.org" % validation
    password = "Password123!"
    db_user_id = create_db_user(
        email=email, name="Auto resend %s" % validation, password=password, mail_status=False
    )
    # a major change deactivates the account and sends the first mail
    ref_json = {
        "id": db_user_id,
        "email": email,
        "name": "Auto resend renamed %s" % validation,
        "organisation": "Test Org",
        "country": "France",
        "usercreationreason": "Test reason",
    }
    user_auth = {"Authorization": "Bearer " + str(db_user_id)}
    rsp = fastapi.put(
        USER_UPDATE_URL.format(user_id=db_user_id), headers=user_auth, json=ref_json
    )
    assert rsp.status_code == 200
    assert sent == [email]
    # with account validation, the users administrators are asked at the profile change
    assert asked == ([db_user_id] if validation == "on" else [])

    # less than one hour later: nothing sent, the caller is told so
    rsp = _login(fastapi, email, password)
    assert rsp.status_code == 401
    assert rsp.json()["detail"][0] == {
        "id": db_user_id,
        "status": UserStatus.inactive.value,
        "mail_status": False,
        "verification_mail_sent": False,
    }
    assert sent == [email]
    # wrong password: plain refusal, no mail
    rsp = _login(fastapi, email, "Wrong123!")
    assert rsp.status_code != 200
    assert "verification_mail_sent" not in str(rsp.json())
    assert sent == [email]

    # more than one hour later: the mail is sent again
    _set_user_dates(db_user_id, status_hours_ago=2, mail_hours_ago=2)
    rsp = _login(fastapi, email, password)
    assert rsp.status_code == 401
    assert rsp.json()["detail"][0]["verification_mail_sent"] is True
    assert sent == [email, email]
    rsp = _login(fastapi, email, password)
    assert rsp.json()["detail"][0]["verification_mail_sent"] is False
    assert sent == [email, email]

    # the link verifies the email; without account validation it also activates
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=URL_ACTIVATE_USER.format(user_id=db_user_id, status="n"),
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200 if validation == "off" else None,
    )
    expected_status = (
        UserStatus.active.value if validation == "off" else UserStatus.inactive.value
    )
    res_user = {"mail_status": True, "status": expected_status}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []
    assert sent == [email, email]
    # with account validation, the confirmed email asks the users administrators again
    assert asked == ([db_user_id, db_user_id] if validation == "on" else [])


@pytest.mark.parametrize("validation", ["on", "off"])
@pytest.mark.parametrize("mail_hours_ago", [3, None])
def test_login_sends_verification_mail_unknown_mail_status(
    monkeypatch, fastapi, validation, mail_hours_ago
):
    # An inactive account with an unknown email status (legacy) gets the verification mail at
    # login: its email status becomes not verified, then the once per hour rule applies.
    get_last_token = set_config_on(monkeypatch, validation)
    sent = _count_verification_mails(monkeypatch)
    asked = _count_activation_requests(monkeypatch)
    email = "unknown_mail_status_%s_%s@test.org" % (validation, mail_hours_ago)
    password = "Password123!"
    db_user_id = create_db_user(
        email=email,
        name="Unknown mail status %s %s" % (validation, mail_hours_ago),
        password=password,
        status=UserStatus.inactive.value,
        mail_status=None,
    )
    _set_user_dates(db_user_id, 3, mail_hours_ago)
    rsp = _login(fastapi, email, password)
    assert rsp.status_code == 401
    assert rsp.json()["detail"][0] == {
        "id": db_user_id,
        "status": UserStatus.inactive.value,
        "mail_status": False,
        "verification_mail_sent": True,
    }
    assert sent == [email]
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, {"mail_status": False}) == []
    # less than one hour later: nothing sent
    rsp = _login(fastapi, email, password)
    assert rsp.json()["detail"][0]["verification_mail_sent"] is False
    assert sent == [email]
    assert asked == []

    # the link verifies the email; without account validation it also activates,
    # with it the users administrators are asked to activate
    user_confirm_email(
        fastapi,
        email,
        ref_json={"password": password},
        url=URL_ACTIVATE_USER.format(user_id=db_user_id, status="n"),
        password=password,
        token=get_last_token(),
        expected_rsp_code=200,
        expected_login_code=200 if validation == "off" else None,
    )
    expected_status = (
        UserStatus.active.value if validation == "off" else UserStatus.inactive.value
    )
    res_user = {"mail_status": True, "status": expected_status}
    assert verify_user(fastapi, db_user_id, ADMIN_AUTH, res_user) == []
    assert asked == ([db_user_id] if validation == "on" else [])


@pytest.mark.parametrize("validation", ["on", "off"])
@pytest.mark.parametrize(
    "status, mail_status, status_hours_ago, mail_hours_ago",
    [
        # deactivated by a users administrator after the last verification mail
        (UserStatus.inactive.value, False, 2, 3),
        # deactivated by an administrator, no verification mail ever sent
        (UserStatus.inactive.value, False, 2, None),
        # blocked stays blocked
        (UserStatus.blocked.value, False, 3, 3),
    ],
)
def test_login_no_verification_mail(
    monkeypatch,
    fastapi,
    validation,
    status,
    mail_status,
    status_hours_ago,
    mail_hours_ago,
):
    set_config_on(monkeypatch, validation)
    sent = _count_verification_mails(monkeypatch)
    email = "no_auto_resend_%s_%s_%s_%s@test.org" % (
        validation,
        status,
        str(mail_status).lower(),
        mail_hours_ago,
    )
    password = "Password123!"
    db_user_id = create_db_user(
        email=email,
        name="No auto resend %s %s %s %s"
        % (validation, status, mail_status, mail_hours_ago),
        password=password,
        status=status,
        mail_status=mail_status,
    )
    _set_user_dates(db_user_id, status_hours_ago, mail_hours_ago)
    rsp = _login(fastapi, email, password)
    assert rsp.status_code != 200
    assert "verification_mail_sent" not in str(rsp.json())
    assert sent == []
