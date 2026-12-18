# -*- coding: utf-8 -*-
# ROR provider, on frozen v2 API answers: no network.
from unittest.mock import MagicMock

import pytest
import requests

from providers.ROR import RORFetcher, ROROrganization, is_ror_id


def _item(ror_id, display, labels=(), acronyms=(), status="active"):
    names = [{"value": display, "types": ["ror_display", "label"], "lang": "fr"}]
    names += [{"value": a_label, "types": ["label"], "lang": "en"} for a_label in labels]
    names += [{"value": an_acr, "types": ["acronym"], "lang": None} for an_acr in acronyms]
    return {
        "id": "https://ror.org/" + ror_id,
        "names": names,
        "status": status,
        "types": ["education"],
    }


SORBONNE = _item(
    "02en5vm52", "Sorbonne Université ", labels=["Sorbonne University"], acronyms=["SU"]
)
PARIS = _item("05f82e368", "Université Paris Cité", labels=["Université Paris Cité"])
WITHDRAWN = _item("04vjfp916", "Old Sorbonne", status="withdrawn")


@pytest.fixture
def mock_session(mocker):
    session = MagicMock()
    mocker.patch.object(RORFetcher, "get_session", return_value=session)
    return session


def _response(status_code=200, json=None):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.status_code = status_code
    response.ok = 200 <= status_code < 300
    response.json.return_value = json
    return response


def _items(*items):
    return {"number_of_results": len(items), "items": list(items)}


def test_is_ror_id():
    assert is_ror_id("02en5vm52")
    assert not is_ror_id("12en5vm52")
    assert not is_ror_id("https://ror.org/02en5vm52")
    assert not is_ror_id("02en5vm5")


def test_search(mock_session):
    mock_session.get.return_value = _response(json=_items(SORBONNE, PARIS, WITHDRAWN))
    assert RORFetcher.search(" sorbonne ") == [
        ROROrganization("02en5vm52", "Sorbonne Université"),
        ROROrganization("05f82e368", "Université Paris Cité"),
    ]
    args, kwargs = mock_session.get.call_args
    assert args == (RORFetcher.API_URL,)
    assert kwargs["params"] == {"query": "sorbonne"}
    assert kwargs["timeout"] == RORFetcher.TIMEOUT
    assert kwargs["headers"]["User-Agent"] == RORFetcher.USER_AGENT


def test_search_too_short(mock_session):
    assert RORFetcher.search("so") == []
    mock_session.get.assert_not_called()


def test_find_by_name_any_label_not_acronym(mock_session):
    mock_session.get.return_value = _response(json=_items(SORBONNE, PARIS))
    # an English label gives the display name
    assert RORFetcher.find_by_name("sorbonne university") == [
        ROROrganization("02en5vm52", "Sorbonne Université")
    ]
    assert RORFetcher.find_by_name("SU") == []
    assert RORFetcher.find_by_name("Sorbonne") == []


def test_find_by_name_empty(mock_session):
    assert RORFetcher.find_by_name("  ") == []
    mock_session.get.assert_not_called()


def test_get_by_id(mock_session):
    mock_session.get.return_value = _response(json=SORBONNE)
    assert RORFetcher.get_by_id(" 02EN5VM52 ") == ROROrganization(
        "02en5vm52", "Sorbonne Université"
    )
    assert mock_session.get.call_args.args == (RORFetcher.API_URL + "/02en5vm52",)


def test_get_by_id_invalid_or_unknown(mock_session):
    assert RORFetcher.get_by_id("not an id") is None
    mock_session.get.assert_not_called()
    mock_session.get.return_value = _response(status_code=404)
    assert RORFetcher.get_by_id("02en5vm52") is None


@pytest.mark.parametrize(
    "answer",
    [
        _response(status_code=500),
        _response(json=["not", "a", "dict"]),
        _response(json={"items": [{"id": None}, {"names": []}, "junk"]}),
    ],
)
def test_bad_answers_give_nothing(mock_session, answer):
    mock_session.get.return_value = answer
    try:
        assert RORFetcher.search("sorbonne") == []
    finally:
        RORFetcher.the_session = None


def test_unreachable_gives_nothing(mock_session):
    mock_session.get.side_effect = requests.ConnectionError("down")
    assert RORFetcher.search("sorbonne") == []
    assert RORFetcher.get_by_id("02en5vm52") is None


def test_get_acronym(mock_session):
    mock_session.get.return_value = _response(json=SORBONNE)
    assert RORFetcher.get_acronym("02en5vm52") == "SU"
    assert mock_session.get.call_args.args == (RORFetcher.API_URL + "/02en5vm52",)


def test_get_acronym_none(mock_session):
    # none in the record
    mock_session.get.return_value = _response(json=PARIS)
    assert RORFetcher.get_acronym("05f82e368") is None
    # not a ROR id: not even asked
    mock_session.get.reset_mock()
    assert RORFetcher.get_acronym("not-an-id") is None
    mock_session.get.assert_not_called()
