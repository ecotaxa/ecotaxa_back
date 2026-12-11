# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2023  Picheral, Colin, Irisson (UPMC-CNRS)
#
import numpy as np
from API_operations.helpers.Service import Service
from BO.ProjectSet import FeatureConsistentProjectSet, LimitedInCategoriesProjectSet
from starlette import status

from test_export_emodnet import create_test_collection
from tests.credentials import ADMIN_AUTH
from tests.test_classification import OBJECT_SET_CLASSIFY_URL
from tests.test_collections import COLLECTION_QUERY_URL
from tests.test_objectset_query import _prj_query


def setup_test_projects_for_column_stats(fastapi, tag: str = "prj_set_tst"):
    # Reuse the collection functions, as there are 2 projects there
    coll_id, coll_title, prj_id = create_test_collection(fastapi, tag)
    url = COLLECTION_QUERY_URL.format(collection_id=coll_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    ids = rsp.json()["project_ids"]
    assert len(ids) == 2
    # Prediction runs on validated objects
    for prj_id in ids:
        # Validate all
        obj_ids = _prj_query(fastapi, ADMIN_AUTH, prj_id)
        url = OBJECT_SET_CLASSIFY_URL
        classifications = [-1 for _obj in obj_ids]  # Keep current
        rsp = fastapi.post(
            url,
            headers=ADMIN_AUTH,
            json={
                "target_ids": obj_ids,
                "classifications": classifications,
                "wanted_qualification": "V",
            },
        )
        assert rsp.status_code == status.HTTP_200_OK
    return ids


def _read_all(prj_set: FeatureConsistentProjectSet):
    obj_ids = []
    classif_ids = []
    features_list = []
    with prj_set.read_all() as res:
        for obj_id, classif_id, *vals in res:
            obj_ids.append(obj_id)
            classif_ids.append(classif_id)
            features_list.append(
                [np.nan if v is None or not np.isfinite(v) else v for v in vals]
            )
    return np.array(features_list, dtype=np.float32), obj_ids, classif_ids


def test_project_set(fastapi):
    # Functions used during prediction
    ids = setup_test_projects_for_column_stats(fastapi, "prj_set_tst")
    # Build dataset
    features = [
        "obj.depth_min",
        "obj.depth_max",
        "fre.major",
        "fre.minor",
        "fre.feret",
        "fre.esd",
    ]
    with Service() as sce:
        prj_set = FeatureConsistentProjectSet(
            session=sce.ro_session, prj_ids=ids, column_names=features
        )
        stats = prj_set.read_columns_stats()
        assert stats.counts == (21, 21, 21, 21, 21, 2)
        median = prj_set.read_median_values()
        assert median == {
            "fre.esd": 1.935,
            "fre.feret": 53.0999984741211,
            "fre.major": 48.9000015258789,
            "fre.minor": 25.3999996185303,
            "obj.depth_max": 1000.0,
            "obj.depth_min": 600.0,
        }
        np_learning_set, obj_ids, classif_ids = _read_all(prj_set)
        # Unpredictable ids
        assert len(obj_ids) == len(classif_ids) == 21
        np_medians_per_feat = {
            feat: np.nanmedian(np_learning_set[:, idx])
            for idx, feat in enumerate(features)
        }
        assert np_medians_per_feat == {
            "fre.esd": np.float32(1.935),
            "fre.feret": np.float32(53.1),
            "fre.major": np.float32(48.9),
            "fre.minor": np.float32(25.4),
            "obj.depth_max": np.float32(1000.0),
            "obj.depth_min": np.float32(600.0),
        }
    with Service() as sce:
        prj_set2 = LimitedInCategoriesProjectSet(
            session=sce.ro_session,
            prj_ids=ids,
            column_names=features,
            random_limit=4,  # More random objects than actually present, so output is predictable
            categories=[92731],
        )
        stats = prj_set2.read_columns_stats()
        assert stats.counts == (2, 2, 2, 2, 2, 2)
        median = prj_set2.read_median_values()
        assert median == {
            "fre.esd": 1.935,
            "fre.feret": 29.100000381469748,
            "fre.major": 27.5,
            "fre.minor": 22.05000019073485,
            "obj.depth_max": 600.0,
            "obj.depth_min": 300.0,
        }
        _, obj_ids, classif_ids = _read_all(prj_set2)
        assert len(obj_ids) == len(classif_ids) == 2
    with Service() as sce:
        prj_set2 = LimitedInCategoriesProjectSet(
            session=sce.ro_session,
            prj_ids=ids,
            column_names=features,
            random_limit=None,
            categories=[92731],
        )
        stats = prj_set2.read_columns_stats()
        assert stats.counts == (2, 2, 2, 2, 2, 2)

    # Regression: with a per-category limit, *every* source project must feed the
    # learning set, not only the first one (the VALUES clause in _add_random_limit
    # used to collapse the project list to a single row).
    # The collection's second project holds a single validated object in category
    # 85012; that object must show up whatever the order of prj_ids.
    objs_by_prj = {a_prj: _prj_query(fastapi, ADMIN_AUTH, a_prj) for a_prj in ids}
    small_prj = min(ids, key=lambda p: len(objs_by_prj[p]))
    small_prj_obj_ids = set(objs_by_prj[small_prj])
    assert len(small_prj_obj_ids) >= 1
    for prj_order in (ids, list(reversed(ids))):
        with Service() as sce:
            prj_set_multi = LimitedInCategoriesProjectSet(
                session=sce.ro_session,
                prj_ids=prj_order,
                column_names=features,
                random_limit=100,  # big enough to keep every matching object
                categories=[92731, 85012],
            )
            _, multi_obj_ids, multi_classif_ids = _read_all(prj_set_multi)
        assert small_prj_obj_ids.issubset(set(multi_obj_ids))
        assert 85012 in multi_classif_ids
