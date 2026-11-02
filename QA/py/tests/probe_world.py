# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The world of the subject x action probe (SUBJECT_ACTION_PROBE_PLAN.md): one probe user,
# one project per (access level, relation), sets, collections, jobs.
# A subject is who calls, the same for every resource. A relation is how the probe user
# is linked to one resource: its privilege on a project, or the ownership of a job.
#
import csv
import shutil
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from API_models.crud import CreateProjectReq
from API_operations.CRUD.Projects import ProjectsService
from API_operations.CRUD.Users import UserService
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import Role, User

from tests.api_wrappers import api_file_import, api_wait_for_stable_job
from tests.consts import SHARED_DIR
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.jobs import api_reply_to_waiting_job
from tests.test_users_with_validation import create_db_user

ACCESS_CODES = {"PRIVATE": "0", "PUBLIC": "1", "OPEN": "2"}
NO_PRIV = "none"
PRIV_RELATIONS = (NO_PRIV, "View", "Annotate", "Manage")
# The project where the 100-object limits can be seen
BIG_ONE = ("OPEN", NO_PRIV)
BIG_SIZE = 110
SMALL_SOURCE = "import_test"


@dataclass
class ProjectInfo:
    prj_id: int
    access: str
    relation: str
    obj_ids: List[int] = field(default_factory=list)
    sample_ids: List[int] = field(default_factory=list)
    acquisition_ids: List[int] = field(default_factory=list)


@dataclass
class Target:
    """What one matrix line is probed on, resolved by the world."""

    projects: List[ProjectInfo] = field(default_factory=list)
    job_id: Optional[int] = None

    @property
    def prj(self) -> ProjectInfo:
        return self.projects[0]

    @property
    def prj_id(self) -> int:
        return self.projects[0].prj_id

    @property
    def ids(self) -> str:
        return ",".join(str(p.prj_id) for p in self.projects)

    @property
    def obj_ids(self) -> List[int]:
        return [o for p in self.projects for o in p.obj_ids]

    @property
    def sample_ids(self) -> List[int]:
        return [s for p in self.projects for s in p.sample_ids]

    @property
    def acquisition_ids(self) -> List[int]:
        return [a for p in self.projects for a in p.acquisition_ids]


def _auth(user_id: int) -> Dict[str, str]:
    return {"Authorization": "Bearer " + str(user_id)}


class World:
    def __init__(self, fastapi):
        import main
        from fastapi.testclient import TestClient

        # Setup calls, which must succeed
        self.setup_client = fastapi
        # Probe calls: a server error is an answer to compare, not an exception in the test.
        # The app is already started by the fastapi fixture.
        self.fastapi = TestClient(main.app, raise_server_exceptions=False)
        self.tag = uuid.uuid4().hex[:6]
        self.user_id = create_db_user(
            email=f"probe_user_{self.tag}@probe.org", name=f"Probe User {self.tag}"
        )
        self.users_admin_id = create_db_user(
            email=f"probe_uadmin_{self.tag}@probe.org", name=f"Probe Users Admin {self.tag}"
        )
        self._grant_role(self.users_admin_id, Role.USERS_ADMINISTRATOR)
        # A user the users-admin entry points act on
        self.target_user_id = create_db_user(
            email=f"probe_target_{self.tag}@probe.org", name=f"Probe Target {self.tag}"
        )
        self.auth: Dict[str, Dict[str, str]] = {
            "ANONYMOUS": {},
            "USER": _auth(self.user_id),
            "USERS_ADMIN": _auth(self.users_admin_id),
            "APP_ADMIN": ADMIN_AUTH,
        }
        self._big_dir = SHARED_DIR / f"probe_big_{self.tag}"
        self._projects: Dict[Tuple[str, str, int], ProjectInfo] = {}
        self._collections: Dict[Tuple[int, ...], Tuple[int, str]] = {}
        self._jobs: Dict[str, int] = {}
        self._guest_id: Optional[int] = None
        self._org_id: Optional[int] = None
        self.created_jobs: List[int] = []

    # -- users ---------------------------------------------------------
    @staticmethod
    def _grant_role(user_id: int, role_name: str) -> None:
        with UserService() as sce:
            usr = sce.session.get(User, user_id)
            role = sce.session.query(Role).filter(Role.name == role_name).one()
            usr.roles.append(role)
            sce.session.commit()

    # -- projects ------------------------------------------------------
    def project(self, access: str, relation: str, nth: int = 0) -> ProjectInfo:
        """P[access][relation], nth=1 for the second project of a uniform set."""
        key = (access, relation, nth)
        if key not in self._projects:
            big = (access, relation) == BIG_ONE and nth == 0
            self._projects[key] = self.new_project(access, relation, with_objects=True, big=big)
        return self._projects[key]

    def new_project(
        self, access: str, relation: str, with_objects: bool, big: bool = False
    ) -> ProjectInfo:
        title = f"Probe {access} {relation} {self.tag} {uuid.uuid4().hex[:4]}"
        with ProjectsService() as sce:
            prj_id = sce.create(
                ADMIN_USER_ID, CreateProjectReq(title=title, access=ACCESS_CODES[access])
            )
        if relation in PRIV_RELATIONS[1:]:
            with ProjectsService() as sce:
                priv = ProjectPrivilege()
                priv.projid = prj_id
                priv.member = self.user_id
                priv.privilege = relation
                sce.session.add(priv)
                sce.session.commit()
        info = ProjectInfo(prj_id, access, relation)
        if with_objects:
            self._import(prj_id, self._big_source() if big else SMALL_SOURCE)
            self._read_ids(info)
        return info

    def _import(self, prj_id: int, source: str) -> None:
        rsp = api_file_import(self.setup_client, prj_id, {"source_path": source}, ADMIN_AUTH)
        assert rsp.status_code == 200, rsp.text
        job = api_wait_for_stable_job(self.setup_client, rsp.json()["job_id"])
        if job.state == "A":
            # Unmatched users and taxa of the test data, mapped as test_import.py does
            reply = {
                "users": {"admin4test": 1, "elizandro rodriguez": 1, "taxo finder": 1},
                "taxa": {"other": 99999, "ozzeur": 85011},
            }
            api_reply_to_waiting_job(self.setup_client, job.id, reply)
            job = api_wait_for_stable_job(self.setup_client, job.id)
        assert job.state == "F", job

    def _read_ids(self, info: ProjectInfo) -> None:
        url = f"/object_set/{info.prj_id}/query"
        rsp = self.setup_client.post(url, headers=ADMIN_AUTH, json={})
        assert rsp.status_code == 200, rsp.text
        js = rsp.json()
        info.obj_ids = sorted(js["object_ids"])
        info.sample_ids = sorted(set(js["sample_ids"]))
        info.acquisition_ids = sorted(set(js["acquisition_ids"]))

    def _big_source(self) -> str:
        """More than 100 validated objects, built from the first row of import_test."""
        src_dir = SHARED_DIR / SMALL_SOURCE / "m106_mn01_n1_sml"
        src_tsv = src_dir / "ecotaxa_m106_mn01_n1_sml.tsv"
        self._big_dir.mkdir(exist_ok=True)
        with open(src_tsv, encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh, delimiter="\t"))
        header, types, model = rows[0], rows[1], rows[2]
        image = model[header.index("img_file_name")]
        shutil.copy(src_dir / image, self._big_dir / image)
        with open(self._big_dir / "ecotaxa_probe_big.tsv", "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(header)
            w.writerow(types)
            for i in range(BIG_SIZE):
                row = list(model)
                row[header.index("object_id")] = f"probe_big_{i:03d}"
                row[header.index("object_annotation_status")] = "validated"
                w.writerow(row)
        return self._big_dir.name

    # -- targets -------------------------------------------------------
    def target(self, line: Dict[str, str], fresh: bool = False, with_objects: bool = True) -> Target:
        """The resources a matrix line is about. With fresh, new projects with the
        same access levels and relations, for entry points that change data."""
        access, relation, subject = line["access"], line["relation"], line["subject"]
        if subject not in ("USER", "USERS_ADMIN") or relation in ("-", "owner", "other"):
            relation = NO_PRIV  # no relation: the subject is probed on P[access][none]
        if access == "-":
            access = "PRIVATE"
        if "+" in relation:  # mixed access, e.g. PRIVATE:Annotate+OPEN:none
            pairs = [tuple(part.split(":")) for part in relation.split("+")]
        elif relation == "mixed":
            pairs = [(access, "Manage"), (access, NO_PRIV)]
        elif line["multi"]:
            pairs = [(access, relation), (access, relation)]
        else:
            pairs = [(access, relation)]
        projects = []
        for nth, (acc, rel) in enumerate(pairs):
            if fresh:
                projects.append(self.new_project(acc, rel, with_objects=with_objects))
            else:
                # the second project of a uniform set is another project, same access and relation
                dup = 1 if nth == 1 and pairs[0] == pairs[1] else 0
                projects.append(self.project(acc, rel, dup))
        tgt = Target(projects=projects)
        if line["relation"] in ("owner", "other"):
            # owner: the subject owns the job; other: the app admin does
            owner = subject if line["relation"] == "owner" else "APP_ADMIN"
            tgt.job_id = self.new_job(owner) if fresh else self.job(owner)
        return tgt

    # -- collections ---------------------------------------------------
    def collection(self, tgt: Target, fresh: bool = False) -> Tuple[int, str]:
        """(id, title) of a collection over the target projects, made by the app admin."""
        key = tuple(p.prj_id for p in tgt.projects)
        if fresh or key not in self._collections:
            title = f"Probe collection {self.tag} {uuid.uuid4().hex[:6]}"
            rsp = self.setup_client.post(
                "/collections/create",
                headers=ADMIN_AUTH,
                json={"title": title, "project_ids": list(key)},
            )
            assert rsp.status_code == 200, rsp.text
            if fresh:
                return rsp.json(), title
            self._collections[key] = (rsp.json(), title)
        return self._collections[key]

    # -- jobs ----------------------------------------------------------
    def job(self, owner: str) -> int:
        if owner not in self._jobs:
            self._jobs[owner] = self.new_job(owner)
        return self._jobs[owner]

    def new_job(self, owner: str) -> int:
        """A finished summary export, owned by the given subject. The project is an OPEN
        one, so that any active subject may export it."""
        who = self.auth[owner]
        prj = self.project("OPEN", "Manage")
        rsp = self.setup_client.post(
            "/object_set/export/summary",
            headers=who,
            json={"filters": {}, "request": {"project_id": prj.prj_id, "summarise_by": "none"}},
        )
        assert rsp.status_code == 200, rsp.text
        job_id = rsp.json()["job_id"]
        api_wait_for_stable_job(self.setup_client, job_id)
        return job_id

    # -- global resources ----------------------------------------------
    def guest_id(self) -> int:
        if self._guest_id is None:
            rsp = self.setup_client.post(
                "/guests/create",
                headers=ADMIN_AUTH,
                json={
                    "id": -1,
                    "email": f"probe_guest_{self.tag}@probe.org",
                    "name": f"Probe Guest {self.tag}",
                    "organisation": "Probe Guest Org",
                    "country": "France",
                },
            )
            assert rsp.status_code == 200, rsp.text
            self._guest_id = rsp.json()
        return self._guest_id

    def organization_id(self) -> int:
        if self._org_id is None:
            rsp = self.setup_client.post(
                "/organizations/create",
                headers=ADMIN_AUTH,
                json={"id": -1, "name": f"Probe Org {self.tag}", "directories": None},
            )
            assert rsp.status_code == 200, rsp.text
            self._org_id = rsp.json()
        return self._org_id

    # -- integrity -----------------------------------------------------
    def checksum(self) -> Dict[int, Tuple[int, int]]:
        """(objects, validated) per shared project: must not change during the probe."""
        ret = {}
        for info in self._projects.values():
            rsp = self.setup_client.post(
                f"/object_set/{info.prj_id}/summary?only_total=False",
                headers=ADMIN_AUTH,
                json={},
            )
            js = rsp.json()
            ret[info.prj_id] = (js["total_objects"], js["validated_objects"])
        return ret

    def cleanup(self) -> None:
        shutil.rmtree(self._big_dir, ignore_errors=True)
