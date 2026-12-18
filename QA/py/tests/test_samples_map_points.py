# -*- coding: utf-8 -*-
# /samples/map_points: the located samples of projects for a map.
# Every sample when they are few, else grouped by cells of a latitude/longitude grid.
from starlette import status

from API_operations.CRUD.ObjectParents import SamplesService
from BO.DataLicense import AccessLevelEnum
from BO.Sample import SampleMapPoints
from DB.Sample import Sample
from DB.helpers.ORM import select
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID, USER_AUTH
from tests.test_import import create_project, do_test_import

MAP_POINTS_URL = "/samples/map_points"


def _place_samples(prj_id, coords):
    """Give the project's samples, by sample id, the given (lat, lon), None for no coordinates.
    Returns the sample ids."""
    with SamplesService() as sce:
        samples = sce.session.scalars(
            select(Sample).where(Sample.projid == prj_id).order_by(Sample.sampleid)
        ).all()
        assert len(samples) >= len(coords), "Not enough samples in the test project"
        for a_sample, a_coord in zip(samples, coords):
            if a_coord is None:
                a_sample.latitude = a_sample.longitude = None
            else:
                a_sample.latitude, a_sample.longitude = a_coord
        # the extra samples have no coordinates
        for a_sample in samples[len(coords) :]:
            a_sample.latitude = a_sample.longitude = None
        sce.session.commit()
        return [a_sample.sampleid for a_sample in samples[: len(coords)]]


def _sample_names(sample_ids):
    """The orig_id of the samples, by sample id."""
    with SamplesService() as sce:
        return {
            a_sample.sampleid: a_sample.orig_id
            for a_sample in sce.session.scalars(
                select(Sample).where(Sample.sampleid.in_(sample_ids))
            )
        }


def _points(fastapi, prj_ids, auth=ADMIN_AUTH, **params):
    body = {"project_ids": ",".join(str(p) for p in prj_ids)}
    body.update(params)
    return fastapi.post(MAP_POINTS_URL, headers=auth, json=body)


def _three_projects(fastapi):
    """The test import has 2 samples per project."""
    prjs = [do_test_import(fastapi, "Map points %d" % i) for i in range(3)]
    # 2 samples close to each other
    ids1 = _place_samples(prjs[0], [(43.12, 7.31), (43.14, 7.34)])
    # 1 sample in the same cell as the ones of prj1, 1 past the antimeridian
    ids2 = _place_samples(prjs[1], [(43.11, 7.29), (5.0, -175.0)])
    # 1 far, 1 without coordinates
    ids3 = _place_samples(prjs[2], [(-10.0, 170.0), None])
    return prjs, ids1 + ids2 + ids3[:1]


def test_map_points_every_sample_or_grouped(fastapi):
    prjs, located = _three_projects(fastapi)
    prj1, prj2, _prj3 = prjs
    nice1, _nice2, nice3, _pacific, far = located
    names = _sample_names(located)
    assert all(names.values())
    # Few samples: every one, without the one with no coordinates
    rsp = _points(fastapi, prjs, max_samples=2000)
    assert rsp.status_code == status.HTTP_200_OK
    pts = rsp.json()
    assert sorted(pt["sample_id"] for pt in pts) == sorted(located)
    assert all(pt["nb_samples"] == 1 for pt in pts)
    by_id = {pt["sample_id"]: pt for pt in pts}
    assert by_id[nice1] == {
        "lat": 43.12,
        "lon": 7.31,
        "nb_samples": 1,
        "nb_own": 0,
        "sample_id": nice1,
        "project_ids": [prj1],
        "orig_id": names[nice1],
        "random_samples": None,
    }
    assert by_id[nice3]["project_ids"] == [prj2]
    # Over the threshold: grouped in cells of 1 degree, at the mean position of their samples
    rsp = _points(fastapi, prjs, max_samples=0)
    assert rsp.status_code == status.HTTP_200_OK
    pts = rsp.json()
    assert sum(pt["nb_samples"] for pt in pts) == len(located)
    by_id = {pt["sample_id"]: pt for pt in pts}
    nice = by_id[min(located[:3])]
    assert nice["nb_samples"] == 3
    # a group has no name, a cell with a single sample has its one
    assert nice["orig_id"] is None
    assert nice["project_ids"] == sorted([prj1, prj2])
    # rounded to 0.001 degree
    assert nice["lat"] == round((43.12 + 43.14 + 43.11) / 3, 3)
    assert nice["lon"] == round((7.31 + 7.34 + 7.29) / 3, 3)
    assert by_id[far] == {
        "lat": -10.0,
        "lon": 170.0,
        "nb_samples": 1,
        "nb_own": 0,
        "sample_id": far,
        "project_ids": [prjs[2]],
        "orig_id": names[far],
        "random_samples": None,
    }
    # Coarser cells: the samples of different cells stay apart
    rsp = _points(fastapi, prjs, max_samples=0, cell_size=90)
    assert sorted(pt["nb_samples"] for pt in rsp.json()) == [1, 1, 3]
    # Cells of 0.05 degree, aligned on its multiples: the boundary at 7.30 sets 7.29 apart from 7.31 and 7.34
    rsp = _points(fastapi, prjs, max_samples=0, cell_size=0.05)
    groups = {pt["sample_id"]: pt["nb_samples"] for pt in rsp.json()}
    assert sorted(groups.values()) == [1, 1, 1, 2]
    assert groups[nice1] == 2 and groups[nice3] == 1
    # Small cells: the close samples are apart
    rsp = _points(fastapi, prjs, max_samples=0, cell_size=0.01)
    assert len(rsp.json()) == len(located)
    # By default, grouped beyond 2 samples
    rsp = _points(fastapi, prjs)
    assert sorted(pt["nb_samples"] for pt in rsp.json()) == [1, 1, 3]


def test_map_points_precision(fastapi):
    prjs = [do_test_import(fastapi, "Map points precision")]
    # 2 samples 0.0004 / 0.0003 degree apart
    _place_samples(prjs[0], [(43.12345, 7.6543), (43.12385, 7.6546)])
    # Every sample: positions rounded to 0.001 degree by default, to the asked step else
    rsp = _points(fastapi, prjs, max_samples=2000)
    assert sorted((pt["lat"], pt["lon"]) for pt in rsp.json()) == [
        (43.123, 7.654),
        (43.124, 7.655),
    ]
    rsp = _points(fastapi, prjs, max_samples=2000, geographic_precision=0.01)
    assert [(pt["lat"], pt["lon"]) for pt in rsp.json()] == [(43.12, 7.65)] * 2
    # A step which is not a power of 10
    rsp = _points(fastapi, prjs, max_samples=2000, geographic_precision=0.05)
    assert [(pt["lat"], pt["lon"]) for pt in rsp.json()] == [(43.1, 7.65)] * 2
    # Grouped: cells not finer than 0.001 degree, the 2 samples share one
    rsp = _points(fastapi, prjs, max_samples=0, cell_size=0.00001)
    pts = rsp.json()
    assert [pt["nb_samples"] for pt in pts] == [2]
    assert (pts[0]["lat"], pts[0]["lon"]) == (43.124, 7.654)


def test_map_points_group_same_place(fastapi, monkeypatch):
    prjs = [do_test_import(fastapi, "Map points pile %d" % i) for i in range(2)]
    # samples of 2 projects at the same place, one of them own, and one elsewhere
    ids1 = _place_samples(prjs[0], [(20.0, 30.0), (20.0, 30.0)])
    ids2 = _place_samples(prjs[1], [(20.0, 30.0), (21.0, 30.0)])
    own = {"own_project_ids": str(prjs[0])}
    # By default each one apart, at the rounded position
    rsp = _points(fastapi, prjs, max_samples=2000, **own)
    pts = rsp.json()
    assert sorted(pt["sample_id"] for pt in pts) == sorted(ids1 + ids2)
    assert all(pt["nb_samples"] == 1 and pt["orig_id"] for pt in pts)
    assert all(pt["random_samples"] is None for pt in pts)
    assert sum(pt["nb_own"] for pt in pts) == 2
    # Grouped: one point of the pile, with some of its samples drawn at random, 2 of 3 here
    monkeypatch.setattr(SampleMapPoints, "PILE_DRAW", 2)
    rsp = _points(fastapi, prjs, max_samples=2000, group=True, **own)
    assert rsp.status_code == status.HTTP_200_OK
    by_id = {pt["sample_id"]: pt for pt in rsp.json()}
    assert sorted(by_id) == sorted([min(ids1 + ids2[:1]), ids2[1]])
    pile = by_id[min(ids1 + ids2[:1])]
    assert (pile["lat"], pile["lon"], pile["nb_samples"], pile["nb_own"]) == (20.0, 30.0, 3, 2)
    assert pile["project_ids"] == sorted(prjs)
    assert pile["orig_id"] is None
    drawn = pile["random_samples"]
    assert len(drawn) == 2
    assert set(pt["sample_id"] for pt in drawn) < set(ids1 + ids2[:1])
    for pt in drawn:
        assert (pt["lat"], pt["lon"], pt["nb_samples"]) == (20.0, 30.0, 1)
        assert pt["orig_id"] and len(pt["project_ids"]) == 1
        assert pt["nb_own"] == (1 if pt["project_ids"] == [prjs[0]] else 0)
    # alone at its place: its name, nothing drawn
    assert by_id[ids2[1]]["nb_samples"] == 1
    assert by_id[ids2[1]]["orig_id"] is not None
    assert by_id[ids2[1]]["random_samples"] is None
    # grouped in cells beyond max_samples, whatever
    rsp = _points(fastapi, prjs, max_samples=0, group=True)
    pts = rsp.json()
    assert sorted(pt["nb_samples"] for pt in pts) == [1, 3]
    assert all(pt["random_samples"] is None for pt in pts)


def test_map_points_own_samples_counted_apart(fastapi):
    prjs, located = _three_projects(fastapi)
    prj1, prj2, prj3 = prjs
    nice1, nice2, nice3, pacific, far = located
    own = {"own_project_ids": "%d,%d" % (prj1, prj3)}
    # Every sample: 1 if of an own project
    rsp = _points(fastapi, prjs, max_samples=2000, **own)
    assert rsp.status_code == status.HTTP_200_OK
    by_id = {pt["sample_id"]: pt["nb_own"] for pt in rsp.json()}
    assert by_id == {nice1: 1, nice2: 1, nice3: 0, pacific: 0, far: 1}
    # Grouped: the own samples of the cell, the Nice cell has 2 of prj1 and 1 of prj2
    rsp = _points(fastapi, prjs, max_samples=0, **own)
    by_id = {pt["sample_id"]: (pt["nb_samples"], pt["nb_own"]) for pt in rsp.json()}
    assert by_id[min(nice1, nice2, nice3)] == (3, 2)
    assert by_id[pacific] == (1, 0)
    assert by_id[far] == (1, 1)
    # Without own projects, none
    rsp = _points(fastapi, prjs, max_samples=0)
    assert all(pt["nb_own"] == 0 for pt in rsp.json())


def test_map_points_box(fastapi):
    prjs, located = _three_projects(fastapi)
    nice1, nice2, nice3, pacific, far = located

    def ids(**box):
        rsp = _points(fastapi, prjs, max_samples=2000, **box)
        assert rsp.status_code == status.HTTP_200_OK
        return sorted(pt["sample_id"] for pt in rsp.json())

    # North-West quarter around Nice
    assert ids(north=44, south=43, west=7, east=8) == sorted([nice1, nice2, nice3])
    # A missing bound doesn't filter
    assert ids(south=0) == sorted([nice1, nice2, nice3, pacific])
    assert ids(east=0) == [pacific]
    # Across the antimeridian: west > east
    assert ids(west=160, east=-170) == sorted([pacific, far])
    # The box applies to grouped points too
    rsp = _points(fastapi, prjs, west=160, east=-170, max_samples=0)
    assert sum(pt["nb_samples"] for pt in rsp.json()) == 2


def test_map_points_rights_and_params(fastapi):
    private = create_project(
        ADMIN_USER_ID, "Map points private", access=AccessLevelEnum.PRIVATE.value
    )
    public = create_project(
        ADMIN_USER_ID, "Map points public", access=AccessLevelEnum.PUBLIC.value
    )
    # Same rights as /samples/search
    assert _points(fastapi, [public], USER_AUTH).status_code == status.HTTP_200_OK
    assert _points(fastapi, [public], USER_AUTH).json() == []
    assert (
        _points(fastapi, [public, private], USER_AUTH).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert _points(fastapi, [public], {}).status_code == status.HTTP_403_FORBIDDEN
    assert _points(fastapi, [private], ADMIN_AUTH).status_code == status.HTTP_200_OK
    # No project, nothing
    assert _points(fastapi, [], USER_AUTH).json() == []
    # Bounded parameters
    for bad in (
        {"cell_size": 0},
        {"cell_size": -1},
        {"cell_size": 181},
        {"max_samples": -1},
        {"geographic_precision": 0},
        {"geographic_precision": -1},
        {"geographic_precision": 0.0009},
        {"geographic_precision": 11},
    ):
        rsp = _points(fastapi, [public], USER_AUTH, **bad)
        assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, bad
