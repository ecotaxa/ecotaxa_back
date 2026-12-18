# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# https://ror.org/ Research Organization Registry, via its public REST API v2
#

import re
import threading
from typing import Any, Dict, List, NamedTuple, Optional

import requests

from helpers.DynamicLogs import get_logger

logger = get_logger(__name__)

# e.g. 02feahw73: a 0, 6 characters, a 2-digit checksum
ROR_ID_RE = re.compile(r"^0[a-z0-9]{6}[0-9]{2}$")


def is_ror_id(ror_id: str) -> bool:
    return ROR_ID_RE.match(ror_id) is not None


class ROROrganization(NamedTuple):
    ror_id: str
    name: str


class RORFetcher(object):
    """
    A utility for finding organizations, i.e. their ROR id and official name, in ROR
    """

    API_URL = "https://api.ror.org/v2/organizations"
    ID_URL = "https://ror.org/"
    USER_AGENT = "EcoTaxa"
    TIMEOUT = 5
    MIN_SEARCH_LEN = 3
    # The names of an organization which are its name, not e.g. its acronym
    NAME_TYPES = ("ror_display", "label")
    the_session: Optional[requests.Session] = None
    _session_lock = threading.Lock()

    @classmethod
    def find_by_name(cls, name: str) -> List[ROROrganization]:
        """Organizations with exactly this name, case-insensitive"""
        name = name.strip()
        if name == "":
            return []
        wanted = name.lower()
        ret = []
        for an_item in cls._query({"query": name}).get("items", []):
            names = cls._names(an_item)
            if wanted in [a_name.lower() for a_name in names]:
                found = cls._organization(an_item)
                if found is not None:
                    ret.append(found)
        return ret

    @classmethod
    def search(cls, name_part: str) -> List[ROROrganization]:
        """Organizations matching name_part, for autocompletion"""
        name_part = name_part.strip()
        if len(name_part) < cls.MIN_SEARCH_LEN:
            return []
        found = [
            cls._organization(an_item)
            for an_item in cls._query({"query": name_part}).get("items", [])
        ]
        return sorted(
            [an_org for an_org in found if an_org is not None],
            key=lambda org: org.name.lower(),
        )

    @classmethod
    def get_by_id(cls, ror_id: str) -> Optional[ROROrganization]:
        """The organization with this ROR id, if any"""
        ror_id = ror_id.strip().lower()
        if not is_ror_id(ror_id):
            return None
        return cls._organization(cls._query({}, ror_id))

    @classmethod
    def get_acronym(cls, ror_id: str) -> Optional[str]:
        """The acronym of the organization with this ROR id, None if unknown or ROR unavailable"""
        ror_id = ror_id.strip().lower()
        if not is_ror_id(ror_id):
            return None
        acronyms = []
        for a_name in cls._query({}, ror_id).get("names") or []:
            try:
                if "acronym" in (a_name.get("types") or []):
                    acronyms.append(a_name["value"].strip())
            except (KeyError, AttributeError, TypeError):
                continue
        acronyms = sorted(an_acr for an_acr in acronyms if an_acr != "")
        return min(acronyms, key=len) if acronyms else None

    @classmethod
    def _names(cls, item: Dict[str, Any]) -> List[str]:
        """The names of the organization, display one first"""
        names: List[str] = []
        for a_name in item.get("names") or []:
            try:
                types = a_name.get("types") or []
                value = a_name["value"].strip()
            except (KeyError, AttributeError, TypeError):
                continue
            if "ror_display" in types:
                names.insert(0, value)
            elif any(a_type in types for a_type in cls.NAME_TYPES):
                names.append(value)
        return names

    @classmethod
    def _organization(cls, item: Dict[str, Any]) -> Optional[ROROrganization]:
        """The id and display name of an active organization, None if not usable"""
        try:
            ror_id = item["id"].rsplit("/", 1)[-1]
        except (KeyError, AttributeError, TypeError):
            return None
        if not is_ror_id(ror_id) or item.get("status", "active") != "active":
            return None
        names = cls._names(item)
        if len(names) == 0:
            return None
        return ROROrganization(ror_id, names[0])

    @classmethod
    def _query(cls, params: Dict[str, str], ror_id: str = "") -> Dict[str, Any]:
        """Run the query, ROR being unavailable must not prevent the caller from working"""
        session = cls.get_session()
        url = cls.API_URL + ("/" + ror_id if ror_id else "")
        try:
            with session.get(
                url,
                params=params,
                headers={"Accept": "application/json", "User-Agent": cls.USER_AGENT},
                timeout=cls.TIMEOUT,
            ) as response:
                if response.status_code == 404:  # Unknown id
                    return {}
                if not response.ok:
                    logger.warning("ROR query failed with status %d", response.status_code)
                    cls.invalidate_session()
                    return {}
                ret = response.json()
                return ret if isinstance(ret, dict) else {}
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            logger.warning("ROR query failed: %s", e)
            cls.invalidate_session()
            return {}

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
