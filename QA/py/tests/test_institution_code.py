# -*- coding: utf-8 -*-
# Darwin Core institutionCode of an organization: from EDMO, ROR, its name. No network.
import pytest

from API_operations.CRUD.Organizations import InstitutionCodeSource, institution_code
from DB.User import Organization
from providers.EDMO import EDMOFetcher
from providers.ROR import RORFetcher


@pytest.fixture
def acronyms(mocker):
    """EDMO and ROR acronyms by code, the calls"""
    edmo = mocker.patch.object(
        EDMOFetcher, "get_acronym", side_effect=lambda code: {5435: "MPI"}.get(code)
    )
    ror = mocker.patch.object(
        RORFetcher, "get_acronym", side_effect=lambda ror_id: {"02en5vm52": "SU"}.get(ror_id)
    )
    return edmo, ror


def _org(name, directories=None):
    return Organization(name=name, directories=directories)


def test_edmo_acronym_first(acronyms):
    org = _org("Max Planck Institute for Marine Microbiology", "edmo:5435,ror:02en5vm52")
    assert institution_code(org) == ("MPI", InstitutionCodeSource.edmo)
    edmo, ror = acronyms
    edmo.assert_called_once_with(5435)
    ror.assert_not_called()


def test_ror_acronym_when_none_in_edmo(acronyms):
    org = _org("Sorbonne University", "edmo:4962,ror:02en5vm52")
    assert institution_code(org) == ("SU", InstitutionCodeSource.ror)


@pytest.mark.parametrize(
    "name, directories, expected",
    [
        # acronym at the end of the name
        ("Institut de la Mer de Villefranche (IMEV)", "edmo:4962", ("IMEV", InstitutionCodeSource.name)),
        ("Institut de la Mer de Villefranche - IMEV", None, ("IMEV", InstitutionCodeSource.name)),
        # none anywhere: the full name, as Darwin Core allows
        ("Sorbonne University", "edmo:4962", ("Sorbonne University", InstitutionCodeSource.full_name)),
        (" Takuvik Joint Laboratory ", None, ("Takuvik Joint Laboratory", InstitutionCodeSource.full_name)),
        # a trailing dash is no acronym
        ("Odd name -", "", ("Odd name -", InstitutionCodeSource.full_name)),
    ],
)
def test_fallbacks(acronyms, name, directories, expected):
    assert institution_code(_org(name, directories)) == expected


def test_directories_not_asked_when_absent(acronyms):
    institution_code(_org("Sorbonne University"))
    edmo, ror = acronyms
    edmo.assert_not_called()
    ror.assert_not_called()


def test_distributor_from_config(mocker):
    from API_operations.exports.DarwinCore import DarwinCoreExport, ROLE_FOR_DISTRIBUTOR
    from helpers.AppConfig import Config

    # not configured: nobody credited
    mocker.patch.object(Config, "get_dwca_distributor", return_value=None)
    assert DarwinCoreExport.distributor() is None
    # the hosting organization, linked to the front
    mocker.patch.object(Config, "get_dwca_distributor", return_value="Institut de la Mer de Villefranche")
    mocker.patch.object(Config, "get_server_url", return_value="https://ecotaxa.obs-vlfr.fr")
    party = DarwinCoreExport.distributor()
    assert (party.organizationName, party.onlineUrl, party.role) == (
        "Institut de la Mer de Villefranche",
        "https://ecotaxa.obs-vlfr.fr",
        ROLE_FOR_DISTRIBUTOR,
    )
    assert ROLE_FOR_DISTRIBUTOR == "distributor"


@pytest.mark.parametrize("value, expected", [(None, None), ("  ", None), (" IMEV ", "IMEV")])
def test_dwca_distributor_config(monkeypatch, value, expected):
    from helpers.AppConfig import Config

    if value is None:
        monkeypatch.delenv("DWCA_DISTRIBUTOR", raising=False)
    else:
        monkeypatch.setenv("DWCA_DISTRIBUTOR", value)
    assert Config().get_dwca_distributor() == expected
