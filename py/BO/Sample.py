# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#

#
# A Sample BO + enumerated set of Sample(s)
#
from dataclasses import dataclass
from typing import List, ClassVar, Optional, Sequence, Tuple, Dict, Any

from DB.Object import (
    VALIDATED_CLASSIF_QUAL,
    DUBIOUS_CLASSIF_QUAL,
    PREDICTED_CLASSIF_QUAL,
    ObjectHeader,
)
from DB.Acquisition import Acquisition
from DB.Project import ProjectIDListT, Project
from DB.Sample import Sample, SampleIDT, SampleIDListT
from DB.helpers import Session, Result
from DB.helpers.Direct import text
from DB.helpers.ORM import any_, select, Update
from helpers.DynamicLogs import get_logger
from helpers.Timer import CodeTimer
from .Classification import ClassifIDListT, ClassifIDT
from .ColumnUpdate import ColUpdateList
from .helpers.MappedEntity import MappedEntity
from .helpers.MappedTable import MappedTable

logger = get_logger(__name__)


@dataclass()
class SampleTaxoStats:
    """
    Taxonomy statistics for a sample.
    """

    sample_id: SampleIDT
    used_taxa: ClassifIDListT
    nb_unclassified: int
    nb_validated: int
    nb_dubious: int
    nb_predicted: int


@dataclass()
class SampleAggregForTaxon:
    """
    Aggregation for a given taxon, inside a sample.
    """

    taxo_id: ClassifIDT
    abundance: int  # i.e. count of organisms
    concentration: Optional[float]
    biovolume: Optional[float]

    def __add__(self, other: "SampleAggregForTaxon"):
        self.abundance += other.abundance
        if self.concentration is not None:
            assert other.concentration is not None
            self.concentration += other.concentration
        else:
            assert other.concentration is None
        if self.biovolume is not None:
            assert other.biovolume is not None
            self.biovolume += other.biovolume
        else:
            assert other.biovolume is None
        return self


def _get_proj(sam: Sample) -> Project:
    return sam.project


class SampleBO(MappedEntity):
    """
    A Sample.
    """

    FREE_COLUMNS_ATTRIBUTE: ClassVar = "sample"
    PROJECT_ACCESSOR: ClassVar = _get_proj
    MAPPING_IN_PROJECT: ClassVar = "sample_mappings"

    def __init__(self, session: Session, sample_id: SampleIDT):
        super().__init__()
        self.sample = session.get(Sample, sample_id)

    def __getattr__(self, item):
        """Fallback for 'not found' field after the C getattr() call.
        If we did not enrich a Sample field somehow then return it"""
        return getattr(self.sample, item)

    def read_objcount(self) -> float:
        """
        Return the number of objects attached to this sample.
        """
        if self.sample is None:
            return 0.0
        count = (
            self._session.query(ObjectHeader.objid)
            .join(Acquisition, Acquisition.acquisid == ObjectHeader.acquisid)
            .filter(Acquisition.acq_sample_id == self.sample.sampleid)
            .count()
        )
        return float(count)


class DescribedSampleSet(object):
    """
    A set of samples, matching some pattern for a set of projects.
    """

    def __init__(self, session: Session, prj_ids: ProjectIDListT, orig_id_pattern: str):
        self._session = session
        self.prj_ids = prj_ids
        self.pattern = "%" + orig_id_pattern.replace("*", "%") + "%"

    def list(self) -> Sequence[Sample]:
        """
        Return filtered samples from description.
        TODO: No free columns value so far.
        Project ids go as a single array parameter: an IN list costs one bind parameter
        per project (DB driver limit of 65535), and no join with projects is needed.
        """
        qry = select(Sample)
        qry = qry.where(Sample.projid == any_(self.prj_ids))
        qry = qry.where(Sample.orig_id.ilike(self.pattern))
        return self._session.scalars(qry).fetchall()


@dataclass()
class SampleMapPoint:
    """
    A point of the samples map: one sample, or the samples of a lat/lon grid cell at their mean position.
    """

    lat: float
    lon: float
    nb_samples: int
    sample_id: SampleIDT
    project_ids: List[int]
    # among nb_samples, the ones of the own projects
    nb_own: int = 0
    # the name of the sample when the point is a single one
    orig_id: Optional[str] = None
    # grouped samples at the same position: some of them drawn at random, one by one
    random_samples: Optional[List["SampleMapPoint"]] = None


class SampleMapPoints(object):
    """
    The located samples of a set of projects, inside an optional lat/lon box, for a map.
    Every sample when they are few, else grouped by cells of a lat/lon grid.
    """

    def __init__(
        self,
        session: Session,
        prj_ids: ProjectIDListT,
        north: Optional[float],
        south: Optional[float],
        west: Optional[float],
        east: Optional[float],
        own_ids: Sequence[int] = (),
    ):
        self._session = session
        self.prj_ids = prj_ids
        self.north, self.south, self.west, self.east = north, south, west, east
        # the projects of which samples are counted apart
        self.own_ids = own_ids

    def _where(self) -> Tuple[str, Dict[str, Any]]:
        """The common filter: projects, coordinates present, inside the box. A missing bound doesn't filter."""
        conds = [
            "projid = ANY(:prj)",
            "latitude IS NOT NULL",
            "longitude IS NOT NULL",
        ]
        params: Dict[str, Any] = {"prj": list(self.prj_ids)}
        if self.north is not None:
            conds.append("latitude <= :north")
            params["north"] = self.north
        if self.south is not None:
            conds.append("latitude >= :south")
            params["south"] = self.south
        if self.west is not None and self.east is not None and self.west > self.east:
            # box across the antimeridian
            conds.append("(longitude >= :west OR longitude <= :east)")
            params["west"], params["east"] = self.west, self.east
        else:
            if self.west is not None:
                conds.append("longitude >= :west")
                params["west"] = self.west
            if self.east is not None:
                conds.append("longitude <= :east")
                params["east"] = self.east
        return " AND ".join(conds), params

    def points(
        self,
        max_samples: int,
        cell_size: float,
        geographic_precision: float = 0.001,
        group: bool = False,
    ) -> List[SampleMapPoint]:
        """
        Every sample if they are at most max_samples, else one point per cell of a lat/lon grid of cell_size
        degrees, aligned on its multiples: at the mean position of its samples, with their number, the lowest
        sample id and their projects. A point of a single sample has its name.
        Every sample, group: the samples at the same rounded position are one point, with PILE_DRAW of them
        drawn at random, one by one, to spread them on a map.
        Positions are rounded to multiples of geographic_precision degrees, the cells are never finer than it.
        """
        if len(self.prj_ids) == 0:
            return []
        where, params = self._where()
        params["own"] = list(self.own_ids)
        params["prec"] = geographic_precision
        nb = self._session.execute(
            text("SELECT count(*) FROM samples WHERE " + where), params
        ).scalar_one()
        if nb <= max_samples and group:
            return self._piles(where, params)
        if nb <= max_samples:
            sql = (
                "SELECT "
                + _rounded("latitude")
                + ", "
                + _rounded("longitude")
                + ", 1, sampleid, ARRAY[projid], (projid = ANY(:own))::int, orig_id"
                "  FROM samples WHERE " + where + " ORDER BY sampleid"
            )
        else:
            params["cell"] = max(cell_size, geographic_precision)
            sql = (
                "SELECT "
                + _rounded("avg(latitude)")
                + ", "
                + _rounded("avg(longitude)")
                + ", count(*), min(sampleid),"
                "       array_agg(DISTINCT projid ORDER BY projid),"
                "       count(*) FILTER (WHERE projid = ANY(:own)),"
                "       CASE WHEN count(*) = 1 THEN min(orig_id) END"
                "  FROM samples WHERE "
                + where
                + " GROUP BY floor(latitude / :cell), floor(longitude / :cell) ORDER BY 4"
            )
        return self._to_points(self._session.execute(text(sql), params))

    # the samples drawn at random in a pile of samples at the same position
    PILE_DRAW = 40

    def _piles(self, where: str, params: Dict[str, Any]) -> List[SampleMapPoint]:
        """One point per rounded position, the points of several samples with PILE_DRAW of them drawn at random."""
        positions = (
            "SELECT "
            + _rounded("latitude")
            + " AS lat, "
            + _rounded("longitude")
            + " AS lon, sampleid, projid, orig_id FROM samples WHERE "
            + where
        )
        sql = (
            "SELECT lat, lon, count(*), min(sampleid),"
            "       array_agg(DISTINCT projid ORDER BY projid),"
            "       count(*) FILTER (WHERE projid = ANY(:own)),"
            "       CASE WHEN count(*) = 1 THEN min(orig_id) END"
            "  FROM (" + positions + ") pos GROUP BY lat, lon ORDER BY 4"
        )
        points = self._to_points(self._session.execute(text(sql), params))
        piles = {(pt.lat, pt.lon): pt for pt in points if pt.nb_samples > 1}
        if not piles:
            return points
        params["draw"] = self.PILE_DRAW
        sql = (
            "SELECT lat, lon, 1, sampleid, ARRAY[projid], (projid = ANY(:own))::int, orig_id"
            "  FROM (SELECT pos.*,"
            "               row_number() OVER (PARTITION BY lat, lon ORDER BY random()) AS rank,"
            "               count(*) OVER (PARTITION BY lat, lon) AS nb"
            "          FROM (" + positions + ") pos) ranked"
            " WHERE nb > 1 AND rank <= :draw ORDER BY sampleid"
        )
        for drawn in self._to_points(self._session.execute(text(sql), params)):
            pile = piles[(drawn.lat, drawn.lon)]
            if pile.random_samples is None:
                pile.random_samples = []
            pile.random_samples.append(drawn)
        return points

    @staticmethod
    def _to_points(res) -> List[SampleMapPoint]:
        return [
            SampleMapPoint(
                lat=lat,
                lon=lon,
                nb_samples=cnt,
                sample_id=sid,
                project_ids=list(prjs),
                nb_own=own,
                orig_id=name,
            )
            for lat, lon, cnt, sid, prjs, own, name in res
        ]


def _rounded(expr: str) -> str:
    """The SQL expression rounded to a multiple of :prec, exact in numeric."""
    return (
        "(round((%s)::numeric / CAST(:prec AS numeric)) * CAST(:prec AS numeric))::float8"
        % expr
    )


class EnumeratedSampleSet(MappedTable):
    """
    A list of samples, known by their IDs.
    """

    def __init__(self, session: Session, ids: SampleIDListT):
        super().__init__(session)
        self.ids = ids

    def get_projects_ids(self) -> ProjectIDListT:
        """
        Return the project IDs for the held sample IDs.
        """
        qry = self.session.query(Project.projid).distinct(Project.projid)
        qry = qry.join(Sample, Project.all_samples)
        qry = qry.filter(Sample.sampleid == any_(self.ids))
        with CodeTimer("Prjs for %d samples: " % len(self.ids), logger):
            return [an_id for an_id, in qry]

    def apply_on_all(self, project: Project, updates: ColUpdateList) -> int:
        """
        Apply all updates on all samples.
        """
        return self._apply_on_all(Sample, project, updates.lst)

    def add_filter(self, upd: Update) -> Update:
        return upd.filter(Sample.sampleid == any_(self.ids))

    def read_taxo_stats(self) -> List[SampleTaxoStats]:
        sql = text(
            f"""
        SELECT sam.sampleid as sample_id,
               ARRAY_AGG(DISTINCT COALESCE(obh.classif_id, -1)) as used_taxa,
               COUNT(*) FILTER (WHERE COALESCE(obh.classif_id, -1) = -1) as nb_unclassified,
               COUNT(*) FILTER (WHERE obh.classif_qual = '{VALIDATED_CLASSIF_QUAL}') as nb_validated,
               COUNT(*) FILTER (WHERE obh.classif_qual = '{DUBIOUS_CLASSIF_QUAL}') as nb_dubious,
               COUNT(*) FILTER (WHERE obh.classif_qual = '{PREDICTED_CLASSIF_QUAL}') as nb_predicted
          FROM {ObjectHeader.__tablename__} obh
          JOIN acquisitions acq ON acq.acquisid = obh.acquisid 
          JOIN samples sam ON sam.sampleid = acq.acq_sample_id
         WHERE sam.sampleid = ANY(:ids)
         GROUP BY sam.sampleid;"""
        )
        with CodeTimer("Stats for %d samples: " % len(self.ids), logger):
            res: Result = self.session.execute(sql, {"ids": self.ids})
            ret = [SampleTaxoStats(**rec) for rec in res.mappings()]
        return ret
