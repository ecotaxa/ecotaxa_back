# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# https://edmo.seadatanet.org/ European Directory of Marine Organisations, via its SPARQL endpoint
#

import threading
from typing import List, NamedTuple, Optional, Dict, Any

import requests

from helpers.DynamicLogs import get_logger

logger = get_logger(__name__)


# EDMO puts the acronym of an organization, when known, in this non-standard SKOS property
EDMO_ACRONYM = "http://www.w3.org/2004/02/skos/core#altName"


class EDMOOrganization(NamedTuple):
    code: int
    name: str


class EDMOFetcher(object):
    """
    A utility for finding organizations, i.e. their EDMO code and official name, in EDMO
    """

    SPARQL_URL = "https://edmo.seadatanet.org/sparql/sparql"
    REPORT_URL = "https://edmo.seadatanet.org/report/"
    # EDMO answers 404 to the default python-requests User-Agent
    USER_AGENT = "EcoTaxa"
    TIMEOUT = 5
    MAX_RESULTS = 10
    # EDMO returns its matches in no particular order, enough of them so that the wanted one is among them
    MAX_SEARCH_RESULTS = 200
    MIN_SEARCH_LEN = 3
    the_session: Optional[requests.Session] = None
    _session_lock = threading.Lock()

    PREFIXES = """PREFIX org: <http://www.w3.org/ns/org#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
"""

    @classmethod
    def find_by_name(cls, name: str) -> List[EDMOOrganization]:
        """Organizations with exactly this name, case-insensitive"""
        name = name.strip()
        if name == "":
            return []
        sparql = cls.PREFIXES + (
            "SELECT ?code ?name WHERE {"
            " ?org a org:Organization ; org:name ?name ; skos:notation ?code ."
            " FILTER(lcase(str(?name)) = lcase(%s)) } LIMIT %d"
            % (cls._literal(name), cls.MAX_RESULTS)
        )
        return cls._organizations(cls._query(sparql))

    @classmethod
    def search(cls, name_part: str) -> List[EDMOOrganization]:
        """Organizations with a name containing name_part, case-insensitive, for autocompletion"""
        name_part = name_part.strip()
        if len(name_part) < cls.MIN_SEARCH_LEN:
            return []
        # No ORDER BY in the query, EDMO firewall blocks it as an attack, so sorted here
        sparql = cls.PREFIXES + (
            "SELECT ?code ?name WHERE {"
            " ?org a org:Organization ; org:name ?name ; skos:notation ?code ."
            " FILTER(contains(lcase(str(?name)), lcase(%s))) } LIMIT %d"
            % (cls._literal(name_part), cls.MAX_SEARCH_RESULTS)
        )
        return sorted(
            cls._organizations(cls._query(sparql)), key=lambda org: org.name.lower()
        )

    @classmethod
    def get_by_code(cls, code: int) -> Optional[EDMOOrganization]:
        """The organization with this EDMO code, if any"""
        sparql = cls.PREFIXES + (
            "SELECT ?code ?name WHERE {"
            " <%s%d> a org:Organization ; org:name ?name ; skos:notation ?code . } LIMIT 1"
            % (cls.REPORT_URL, int(code))
        )
        found = cls._organizations(cls._query(sparql))
        return found[0] if len(found) > 0 else None

    @classmethod
    def get_acronym(cls, code: int) -> Optional[str]:
        """The acronym of the organization with this EDMO code, None if unknown or EDMO unavailable"""
        sparql = "SELECT ?acronym WHERE { <%s%d> <%s> ?acronym . }" % (
            cls.REPORT_URL,
            int(code),
            EDMO_ACRONYM,
        )
        acronyms = []
        for a_binding in cls._query(sparql):
            try:
                acronyms.append(a_binding["acronym"]["value"].strip())
            except (KeyError, AttributeError, TypeError):
                continue
        acronyms = sorted(an_acr for an_acr in acronyms if an_acr != "")
        # several ones: the shortest, always the same
        return min(acronyms, key=len) if acronyms else None

    @staticmethod
    def _literal(val: str) -> str:
        """A SPARQL string literal, escaped"""
        for char, escaped in (
            ("\\", "\\\\"),
            ('"', '\\"'),
            ("\n", "\\n"),
            ("\r", "\\r"),
            ("\t", "\\t"),
        ):
            val = val.replace(char, escaped)
        return '"' + val + '"'

    @staticmethod
    def _organizations(bindings: List[Dict[str, Any]]) -> List[EDMOOrganization]:
        ret = []
        for a_binding in bindings:
            try:
                code = int(a_binding["code"]["value"])
                name = a_binding["name"]["value"].strip()
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            ret.append(EDMOOrganization(code, name))
        return ret

    @classmethod
    def _query(cls, sparql: str) -> List[Dict[str, Any]]:
        """Run the query, EDMO being unavailable must not prevent the caller from working"""
        session = cls.get_session()
        try:
            with session.get(
                cls.SPARQL_URL,
                params={"query": sparql},
                headers={
                    "Accept": "application/sparql-results+json",
                    "User-Agent": cls.USER_AGENT,
                },
                timeout=cls.TIMEOUT,
            ) as response:
                if not response.ok:
                    logger.warning(
                        "EDMO query failed with status %d", response.status_code
                    )
                    cls.invalidate_session()
                    return []
                if response.status_code == 204:  # No content
                    return []
                return response.json()["results"]["bindings"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            logger.warning("EDMO query failed: %s", e)
            cls.invalidate_session()
            return []

    @classmethod
    def get_session(cls) -> requests.Session:
        """Cache the session to base site, for speed and saving resources"""
        with cls._session_lock:
            if cls.the_session is None:
                cls.the_session = requests.Session()
            return cls.the_session

    @classmethod
    def invalidate_session(cls) -> None:
        with cls._session_lock:
            session = cls.the_session
            cls.the_session = None
        if session is not None:
            session.close()
