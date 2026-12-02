import logging

from fastapi import status
from fastapi.testclient import TestClient

from tests.credentials import (
    ADMIN_AUTH,
    USER_AUTH,
    CREATOR_AUTH,
    ADMIN_USER_ID,
    USER2_AUTH,
)
from tests.test_import import do_test_import


def test_users(fastapi):
    url = "/users"
    response = fastapi.get(url)
    # Check that we cannot do without auth
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(url, headers=ADMIN_AUTH)
    # Check that we can do with auth
    assert response.status_code == status.HTTP_200_OK


USER_ME_URL = "/users/me"


def test_user_me(fastapi):
    url = USER_ME_URL
    response = fastapi.get(url)
    # Check that we cannot do without auth
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(url, headers=ADMIN_AUTH)
    # Check that we can do with auth
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["name"] == "Application Administrator"


def test_create_project(fastapi):
    url = "/projects/create"
    # Check that we cannot do without auth
    response = fastapi.post(url, json={"title": "Oh no"})
    assert response.status_code == status.HTTP_403_FORBIDDEN
    # Check that we can also do as ordinary user
    response = fastapi.post(url, headers=USER_AUTH, json={"title": "Oh now yes"})
    assert response.status_code == status.HTTP_200_OK
    # Check that we can do as admin
    response = fastapi.post(url, headers=ADMIN_AUTH, json={"title": "Oh yes"})
    assert response.status_code == status.HTTP_200_OK
    assert int(response.json()) > 0
    # Check that we can do as project creator
    response = fastapi.post(url, headers=CREATOR_AUTH, json={"title": "Oh yes again"})
    assert response.status_code == status.HTTP_200_OK
    assert int(response.json()) > 0


def test_create_project_invalid_title(fastapi):
    url = "/projects/create"
    for bad_title in (" Leading space", "Trailing space ", "Tab\there", "\tLeading tab", "Trailing tab\t"):
        response = fastapi.post(url, headers=ADMIN_AUTH, json={"title": bad_title})
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, response.text
        assert "Project title must not contain tabs or leading/trailing spaces." in response.text


def test_clone_project(fastapi):
    prj_id = do_test_import(fastapi, "Clone source")
    url = "/projects/create"
    # Failing attempt
    response = fastapi.post(
        url, headers=ADMIN_AUTH, json={"title": "Clone of 1", "clone_of_id": -1}
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    # Working attempt
    response = fastapi.post(
        url, headers=ADMIN_AUTH, json={"title": "Clone of 1", "clone_of_id": prj_id}
    )
    assert response.status_code == status.HTTP_200_OK
    assert int(response.json()) > 0
    # TODO: Check that the clone works
    # TODO: a nice diff


PROJECT_QUERY_URL = "/projects/{project_id}?for_managing={manage}"


def test_query_project(fastapi):
    url = PROJECT_QUERY_URL.format(project_id=88888888, manage=True)
    response = fastapi.get(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(url, headers=USER_AUTH)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    # Even admin cannot see a project which doesn't exist
    response = fastapi.get(url, headers=ADMIN_AUTH)
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_user_search(fastapi):
    url = "/users/search?by_name=%s"
    response = fastapi.get(url % "jo")
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(url % "%25adm%", headers=USER_AUTH)
    assert response.status_code == status.HTTP_200_OK
    rsp = response.json()
    assert len(rsp) == 1


def test_user_get(fastapi):
    url = "/users/%d"
    response = fastapi.get(url % 1)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(url % 1000000, headers=USER_AUTH)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    response = fastapi.get(url % ADMIN_USER_ID, headers=USER_AUTH)
    assert response.status_code == status.HTTP_200_OK
    rsp = response.json()
    assert rsp["name"] == "Application Administrator"


def test_project_search(fastapi):
    url = "/projects/search"

    do_test_import(fastapi, "Project Search", instrument="UVP6")
    # Ordinary user looking at own projects
    response = fastapi.get(
        url,
        headers=USER_AUTH,
        params={
            "also_others": False,
            "title_filter": "laur",
            "instrument_filter": "flow",
        },
    )
    assert response.json() == []
    # Ordinary user looking at all projects by curiosity
    response = fastapi.get(
        url,
        headers=USER_AUTH,
        params={
            "also_others": True,
            "title_filter": "laur",
            "instrument_filter": "flow",
        },
    )
    assert response.json() == []
    # Creator user looking at his subsets for removing them
    response = fastapi.get(
        url,
        headers=CREATOR_AUTH,
        params={
            "also_others": False,
            "title_filter": "tara",
            "instrument_filter": "flow",
            "filter_subset": True,
            "for_managing": True,
        },
    )
    assert response.json() == []
    # Admin check of instrument url
    response = fastapi.get(
        url,
        headers=ADMIN_AUTH,
        params={
            "also_others": False,
            "title_filter": "Project Search",
            "filter_subset": True,
            "for_managing": True,
        },
    )
    rsp = response.json()
    assert (
        rsp[0]["instrument_url"]
        == "http://vocab.nerc.ac.uk/collection/L22/current/TOOL1578/"
    )
    # TODO: Windowing tests


def test_error(fastapi):
    from main import app

    # We need a test client which does not catch exceptions
    client = TestClient(app, raise_server_exceptions=False)
    url = "/error"
    response = client.get(url, headers=USER_AUTH)
    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    # Check that our line is present
    assert "--- BACK-END ---" in response.content.decode("utf-8")


def test_noop(fastapi):
    # Only there for the models in the OpenAPI schema: answers null, was a 500 (response validation)
    response = fastapi.get("/noop", headers=USER_AUTH)
    assert response.status_code == status.HTTP_200_OK
    assert response.json() is None


def test_status(fastapi):
    # We need a test client which does not catch exceptions
    url = "/status"
    response = fastapi.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert response.text == "UP!"
    response = fastapi.get(url, headers=USER_AUTH)
    assert response.status_code == status.HTTP_200_OK
    # Random check of one entry
    assert "somepath" in response.content.decode("utf-8")
    response = fastapi.get(url, headers=ADMIN_AUTH)
    assert response.status_code == status.HTTP_200_OK
    # Random check of an admin entry
    assert "FTPEXPORTAREA" in response.content.decode("utf-8")


def test_status_pure_env_config(fastapi, mocker, tmp_path):
    # Test /status when config is injected only via env vars and config.ini is empty
    import os
    from helpers.AppConfig import Config

    non_existent_config = tmp_path / "empty.ini"
    env_vars = {
        "APP_CONFIG": str(non_existent_config),
        "APPMANAGER_EMAIL": "envadmin@test.org",
        "APPMANAGER_NAME": "Env Administrator",
        "VAULT_DIR": str(tmp_path / "vault"),
        "SECRET_KEY": "secret_key_from_env",
    }
    mocker.patch.dict(os.environ, env_vars, clear=False)
    Config.reset()
    try:
        url = "/status"
        response = fastapi.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.text == "UP!"

        response = fastapi.get(url, headers=USER_AUTH)
        assert response.status_code == status.HTTP_200_OK
        content = response.content.decode("utf-8")
        assert "APPMANAGER_EMAIL: envadmin@test.org" in content
        assert "APPMANAGER_NAME: Env Administrator" in content
        # User should not see admin config
        assert "SECRET_KEY" not in content

        response = fastapi.get(url, headers=ADMIN_AUTH)
        assert response.status_code == status.HTTP_200_OK
        admin_content = response.content.decode("utf-8")
        assert "APPMANAGER_EMAIL: envadmin@test.org" in content
        assert "SECRET_KEY: *************" in admin_content
        assert "VAULT_DIR" in admin_content
        assert "Paths:" in admin_content
    finally:
        Config.reset()


PRJ_CREATE_URL = "/projects/create"


def test_user_prefs(fastapi):
    # Create an empty project
    url1 = PRJ_CREATE_URL
    response = fastapi.post(url1, headers=ADMIN_AUTH, json={"title": "Prefs test"})
    prj_id = response.json()
    # Play with prefs
    get_url = "/users/my_preferences/%d?key=%s"
    response = fastapi.get(get_url % (prj_id, "usr2"))
    assert response.status_code == status.HTTP_403_FORBIDDEN
    response = fastapi.get(get_url % (prj_id, "usr2"), headers=USER2_AUTH)
    assert response.json() == ""
    put_url = "/users/my_preferences/%d?key=%s&value=%s"
    response = fastapi.put(put_url % (prj_id, "usr2", "value456"), headers=USER2_AUTH)
    assert response.json() is None
    response = fastapi.get(get_url % (prj_id, "usr2"), headers=USER2_AUTH)
    assert response.json() == "value456"
    erase_url = "/users/my_preferences/%d?key=%s&value="
    response = fastapi.put(erase_url % (prj_id, "usr2"), headers=USER2_AUTH)
    assert response.json() is None
    response = fastapi.get(get_url % (prj_id, "usr2"), headers=USER2_AUTH)
    assert response.json() == ""


def test_timing_middleware_log(fastapi, caplog, monkeypatch):
    import main

    monkeypatch.setattr(main.logger, "propagate", True)
    monkeypatch.setattr(main.logger, "level", logging.INFO)
    caplog.set_level(logging.INFO)

    # 1. Unauthenticated request
    fastapi.get("/status")
    status_logs = [
        rec.message
        for rec in caplog.records
        if rec.name == "main" and "/status" in rec.message
    ]
    assert status_logs, "Expected timing middleware log for /status"
    status_log = status_logs[-1]
    assert "GET /status 200" in status_log
    assert "| W:" in status_log
    assert "C:" in status_log
    assert "| U:" not in status_log

    # 2. Authenticated request
    fastapi.get("/users/me", headers=ADMIN_AUTH)
    auth_logs = [
        rec.message
        for rec in caplog.records
        if rec.name == "main" and "/users/me" in rec.message
    ]
    assert auth_logs, "Expected timing middleware log for /users/me"
    auth_log = auth_logs[-1]
    assert "GET /users/me 200" in auth_log
    assert f"| U:{ADMIN_USER_ID}" in auth_log


def test_service_unavailable_exception(fastapi, mocker):
    from DB.helpers.Connection import Connection, DatabaseConnectionException
    from helpers.CustomException import ServiceUnavailableException

    mocker.patch.object(
        Connection,
        "get_session",
        side_effect=DatabaseConnectionException("Failed to get a DB connection"),
    )
    response = fastapi.get("/users/me", headers=ADMIN_AUTH)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json() == {"detail": "Failed to get a DB connection"}

    mocker.patch.object(
        Connection,
        "get_session",
        side_effect=ServiceUnavailableException("Service temporarily unavailable"),
    )
    response = fastapi.get("/users/me", headers=ADMIN_AUTH)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json() == {"detail": "Service temporarily unavailable"}
