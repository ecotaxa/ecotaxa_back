# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
from typing import List, Union, Optional, Dict, Any

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, DataError
from sqlalchemy.orm import Query
from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from API_models.crud import CreateCollectionReq, CollectionAggregatedRsp
from BO.Collection import CollectionBO, CollectionIDT
from BO.Project import CollectionProjectBOSet
from BO.AccessControl import Action, Resource, ResourceNotFound, Subject
from DB.Collection import Collection
from DB.Project import ProjectIDListT
from DB.User import UserIDT
from helpers.DynamicLogs import get_logger
from helpers.httpexception import DETAIL_EXCLUSIVE_CREATOR_ASSOCIATE
from ..helpers.Service import Service

logger = get_logger(__name__)

DETAIL_COLLECTION_PUBLISHED = "Collection is published"


class CollectionsService(Service):
    """
    Basic CRUD operations on Collections
    """

    def create(
        self, current_user_id: UserIDT, req: CreateCollectionReq
    ) -> Union[CollectionIDT, str]:
        """
        Create a collection.
        """
        self.rw_acl.enforce(
            Subject(current_user_id),
            Action.ADMINISTRATE,
            Resource.projects(req.project_ids),
        )
        coll_id = CollectionBO.create(self.session, req.title, req.project_ids)
        if isinstance(coll_id, str):
            raise HTTPException(
                status_code=422, detail=coll_id + "\n Collection not created"
            )
        return coll_id

    def update(
        self,
        current_user_id: UserIDT,
        collection_id: CollectionIDT,
        req: Dict[str, Any],
    ):
        """
        Update a collection.
        """
        if "project_ids" in req:
            self.rw_acl.enforce(
                Subject(current_user_id),
                Action.ADMINISTRATE,
                Resource.projects(req["project_ids"]),
            )
        present_collection = self.query(
            current_user_id, collection_id, Action.ADMINISTRATE
        )
        if present_collection is None:
            raise HTTPException(status_code=404, detail="Collection not found")
        self._exclusive_creator_associate(req, present_collection)
        self._check_titles(collection_id, req)
        try:
            res = present_collection.update(session=self.session, collection_update=req)
        except (IntegrityError, DataError) as e:
            self.session.rollback()
            raise HTTPException(
                status_code=422,
                detail="Collection not updated, the database refused the change: "
                + str(getattr(getattr(e.orig, "diag", None), "message_primary", None) or e.orig),
            )
        if isinstance(res, str):
            raise HTTPException(
                status_code=422, detail=res + "\n Collection not updated"
            )

    def list(
        self, current_user_id: UserIDT, collection_ids: Optional[str] = None
    ) -> List[CollectionBO]:
        qry = self.ro_session.query(Collection)
        if collection_ids is not None:
            ids = [
                int(i.strip()) for i in collection_ids.split(",") if i.strip().isdigit()
            ]
            if len(ids) > 0:
                qry = qry.where(Collection.id.in_(ids))
            else:
                return []
        return self._return_collections(qry, current_user_id)

    def search(self, current_user_id: UserIDT, title: str) -> List[CollectionBO]:
        qry = self.ro_session.query(Collection).filter(Collection.title.ilike(title))
        return self._return_collections(qry, current_user_id)

    def _return_collections(
        self, qry: Query[Collection], current_user_id: int
    ) -> List[Any]:
        ret = []
        subject = Subject(current_user_id)
        for a_rec in qry:
            coll_bo = CollectionBO(a_rec)
            if not self._set_rights(coll_bo, subject):
                continue
            coll_bo.enrich()
            ret.append(coll_bo)
        return ret

    def _can_administer(self, subject: Subject, coll_id: CollectionIDT) -> bool:
        return self.acl.probe(
            subject, Action.ADMINISTRATE, Resource.collection(coll_id)
        ).allowed

    def _set_rights(self, coll_bo: CollectionBO, subject: Subject) -> bool:
        """
        Whether the subject may read the collection, setting can_be_administered.
        """
        coll_id = coll_bo._collection.id
        coll_bo.can_be_administered = self._can_administer(subject, coll_id)
        if coll_bo.can_be_administered:
            return True
        return self.acl.probe(subject, Action.READ, Resource.collection(coll_id)).allowed

    def query(
        self, current_user_id: UserIDT, coll_id: CollectionIDT, action: Action
    ) -> Optional[CollectionBO]:
        """
        The collection if the user may do the action on it (READ or ADMINISTRATE),
        else None, missing or not.
        """
        for_update = action != Action.READ
        ret = CollectionBO.get_one(
            self.session if for_update else self.ro_session, coll_id
        )
        if ret is None:
            return ret
        subject = Subject(current_user_id)
        if for_update:
            ret.can_be_administered = self._can_administer(subject, coll_id)
            allowed = ret.can_be_administered
        else:
            allowed = self._set_rights(ret, subject)
        return ret if allowed else None

    def query_by_title(self, title: str) -> CollectionBO:
        # Return a unique collection from its title
        qry = self.ro_session.query(Collection).filter(Collection.title == title)
        ret = [CollectionBO(a_rec).enrich() for a_rec in qry]
        if len(ret) != 1:
            raise ResourceNotFound()
        return ret[0]

    def query_by_short_title(self, title: str) -> CollectionBO:
        # Return a unique collection from its title, short one
        qry = self.ro_session.query(Collection).filter(Collection.short_title == title)
        ret = [CollectionBO(a_rec).enrich() for a_rec in qry]
        if len(ret) != 1:
            raise ResourceNotFound()
        return ret[0]

    def delete(self, current_user_id: UserIDT, coll_id: CollectionIDT) -> int:
        collection = self.query(current_user_id, coll_id, Action.ADMINISTRATE)
        if collection is None:
            raise ResourceNotFound()
        ret = CollectionBO.delete(self.session, coll_id)
        if ret:
            return coll_id
        else:
            raise HTTPException(status_code=409, detail=DETAIL_COLLECTION_PUBLISHED)

    def _can_administrate(self, user_id: UserIDT, project_ids: ProjectIDListT) -> bool:
        """
        Whether the user may administrate all the projects, without touching the
        recent projects. An empty set is never administrable.
        """
        if len(project_ids) == 0:
            return False
        return self.acl.probe(
            Subject(user_id), Action.ADMINISTRATE, Resource.projects(project_ids)
        ).allowed

    def aggregated_from_projects(
        self,
        current_user_id: UserIDT,
        project_ids: ProjectIDListT,
    ) -> CollectionAggregatedRsp:
        """
        aggregated fields from the collection project become properties
        """
        projectset = CollectionProjectBOSet(
            session=self.ro_session, prj_ids=project_ids
        )
        excluded: Dict[str, ProjectIDListT] = {}
        can_be_administered = self._can_administrate(current_user_id, project_ids)
        initclassiflist = projectset.get_initclassiflist_from_projects()
        classiffieldlist = projectset.get_classiffieldlist_from_projects()
        creator_users = projectset.get_annotators_from_histo(self.ro_session)
        privileges = projectset.get_privileges_from_projects()
        datas: Dict[str, Any] = {}
        datas["access"] = projectset.get_access_from_projects()
        excluded["access"] = datas["access"][1]
        datas["access"] = datas["access"][0]
        datas["status"] = projectset.get_status_from_projects()
        excluded["status"] = datas["status"][1]
        datas["status"] = datas["status"][0]
        for column in ["cnn_network_id", "instrument"]:
            datas[column] = projectset.get_common_attr_from_projects(column)
            excluded[column] = datas[column][1]
            datas[column] = datas[column][0]
        freecols = projectset.get_mapping_from_projects()
        datas["freecols"] = {}
        for key, cols in freecols.items():
            datas["freecols"][key] = dict(freecols[key])
        aggregated: CollectionAggregatedRsp = CollectionAggregatedRsp(
            can_be_administered=can_be_administered,
            initclassiflist=initclassiflist,
            classiffieldlist=classiffieldlist,
            creator_users=creator_users,
            privileges=privileges,
            access=datas["access"],
            cnn_network_id=datas["cnn_network_id"] or "",
            instrument=datas["instrument"] or "",
            status=datas["status"] or "",
            freecols=datas["freecols"],
            excluded=excluded,
        )
        return aggregated

    SHORT_TITLE_MAX_LEN = 64

    def _check_titles(self, collection_id: CollectionIDT, req: Dict[str, Any]) -> None:
        """
        Refuse with a clear message a title or short title the DB would refuse:
        too long, or already used by another collection.
        """
        short_title = req.get("short_title")
        if short_title and len(short_title) > self.SHORT_TITLE_MAX_LEN:
            raise HTTPException(
                status_code=422,
                detail="The short title must be at most %d characters (it has %d)"
                % (self.SHORT_TITLE_MAX_LEN, len(short_title)),
            )
        for col, label in (("title", "title"), ("short_title", "short title")):
            value = req.get(col)
            if not value:
                continue
            other = (
                self.ro_session.query(Collection.id)
                .filter(getattr(Collection, col) == value, Collection.id != collection_id)
                .first()
            )
            if other is not None:
                raise HTTPException(
                    status_code=422,
                    detail="The %s '%s' is already used by another collection"
                    % (label, value),
                )

    @staticmethod
    def _exclusive_creator_associate(req, present: CollectionBO):
        """
        A user cannot be both creator and associate. A list not sent is the stored one,
        as the update keeps it.
        """
        if "creator_users" not in req and "associate_users" not in req:
            return
        creators = req.get(
            "creator_users", [usr.id for usr in present.creator_users]
        ) or []
        associates = req.get(
            "associate_users", [usr.id for usr in present.associate_users]
        ) or []
        if any(usr in associates for usr in creators):
            raise HTTPException(
                HTTP_422_UNPROCESSABLE_CONTENT,
                detail=[DETAIL_EXCLUSIVE_CREATOR_ASSOCIATE],
            )
