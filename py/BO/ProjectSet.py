# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
#
# A set of projects
#

from dataclasses import dataclass
from typing import Any, List, Dict, Optional, Generator, Tuple, Final

from API_models.filters import ProjectFiltersDict
from BO.Classification import ClassifIDT
from BO.Object import ObjectBO
from BO.ObjectSet import DescribedObjectSet
from BO.Rights import RightsBO, Action
from DB.Project import Project, ProjectIDListT
from DB.User import UserIDT
from DB.helpers import Session, Result, SQL
from DB.helpers.Direct import text
from DB.helpers.ORM import any_
from DB.helpers.SQL import SelectClause
from helpers.DynamicLogs import get_logger


@dataclass()
class ProjectSetColumnStats:
    """
    Column statistics for a set of projects.
    """

    proj_ids: ProjectIDListT
    total: int
    columns: List[str]
    counts: List[int]
    variances: List[Optional[float]]


logger = get_logger(__name__)


class FeatureConsistentProjectSet(object):
    """
    Several projects with common columns. Of course, fixed DB columns are common to all objects in all projects
    but, on top, object's free columns can be in common for some of them.
    """

    def __init__(
        self, session: Session, prj_ids: ProjectIDListT, column_names: List[str]
    ):
        """Note: The column names are in API convention: obj.* fre.*"""
        self.session = session
        self.prj_ids = prj_ids
        self.column_names = column_names

    def _projects_with_mappings(
        self,
    ) -> Generator[Tuple[DescribedObjectSet, List[str]], None, None]:
        """
        Iterator self list of project, returning them + mapped free columns.
        """
        qry = self.session.query(Project)
        qry = qry.filter(Project.projid == any_(self.prj_ids))
        for a_proj in qry:
            obj_set = DescribedObjectSet(
                self.session, a_proj, None, ProjectFiltersDict()
            )
            mapped = [
                val
                for ref, val in ObjectBO.resolve_fields(
                    self.column_names, obj_set.mapping.object_mappings
                )
            ]
            assert len(mapped) == len(
                self.column_names
            ), "Project %d does not contain all columns (%s)" % (
                a_proj.projid,
                self.column_names,
            )
            yield obj_set, mapped

    OBJ_COLS: Final = ["objid", "classif_id"]  # We always select these

    def _build_flat_union(self) -> Tuple[List[str], str, Dict[str, Any]]:
        """
        Build a UNION with all common columns + object_id and classif_id
        """
        sels_for_prjs = []
        # We have to alias the column, to have a consistent naming of the CTE
        col_aliases = ["c%d" % num for num in range(len(self.column_names))]
        # Compose a CTE for each project with its mapped columns
        for an_obj_set, mapped in self._projects_with_mappings():
            selected_cols = SelectClause()
            for a_col in self.OBJ_COLS:
                selected_cols.add_expr("obh." + a_col)
            for a_col, alias in zip(mapped, col_aliases):
                selected_cols.add_expr(a_col, alias)

            from_, where, params = an_obj_set.get_sql(selected_cols)
            assert len(where.ands) == 0  # The condition is inside the JOIN
            assert len(params) == 1  # :projid
            prjid = str(params["projid"])
            prj_sql = (
                "("
                + selected_cols.get_sql()
                + " FROM "
                + from_.get_sql().replace(":projid", prjid)
                + " )"
            )
            sels_for_prjs.append(prj_sql)
        # Final SQL
        sql = "WITH flat AS (" + " UNION ALL ".join(sels_for_prjs) + " ) "
        return col_aliases, sql, {}

    def read_columns_stats(self) -> ProjectSetColumnStats:
        """
        Do some basic stats on the given columns, for validated lines in all given projects.
        """
        col_aliases, sql, params = self._build_flat_union()
        exprs = ",".join(
            ["COUNT(%s), VARIANCE(%s)" % (als, als) for als in col_aliases]
        )
        sql += "SELECT COUNT(1), " + exprs + " FROM flat "
        sql, params = self.amend_sql(sql, params)
        res: Result = self.session.execute(text(sql), params)
        vals = res.one()
        total = vals[0]  # first in result line is the count
        counts: List[int]
        counts = vals[1::2]  # type: ignore # then count() is in every second column...
        variances: List[Optional[float]]
        variances = vals[2::2]  # type: ignore # ...and variance() the other one
        ret = ProjectSetColumnStats(
            self.prj_ids, total, self.column_names, counts, variances
        )
        # cls.read_median_values(session, prj_ids, column_names, 5000)
        return ret

    def read_median_values(self) -> Dict[str, Optional[float]]:
        """
        Compute median value of columns, for all given projects.
         Return a dict with key=column name, value=median for column
        """
        col_aliases, sql, params = self._build_flat_union()
        exprs = ",".join(
            [
                "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY %s) AS med%s" % (als, als)
                for als in col_aliases
            ]
        )
        # Final SQL
        sql += "SELECT " + exprs + " FROM flat "
        sql, params = self.amend_sql(sql, params)
        # Format output
        logger.debug("median SQL: %s", sql)
        res: Result = self.session.execute(text(sql), params)
        ret = {col_name: a_val for col_name, a_val in zip(self.column_names, res.one())}
        return ret

    def read_all(self) -> Result:
        """
        Read the whole dataset, returning the cursor to avoid expensive memoization.
        """
        col_aliases, sql, params = self._build_flat_union()
        exprs = ",".join(self.OBJ_COLS + col_aliases)
        # Final SQL
        sql += "SELECT " + exprs + " FROM flat "
        sql, params = self.amend_sql(sql, params)
        # Format output
        logger.debug("read_all SQL: %s", sql)
        res: Result = self.session.execute(
            text(sql).execution_options(
                stream_results=True, max_row_buffer=SQL.DB_CHUNK_SIZE
            ),
            params,
        )
        return res

    # In ML repo
    # def np_read_all(
    #     self,
    # ) -> Tuple[np.ndarray, List[int], ClassifIDListT]:  # TODO: ObjectIDListT
    #     """
    #     Read the dataset as a numpy array. NULL and infinities become an np NaN.
    #     """
    #     obj_ids: List[int] = []
    #     classif_ids: ClassifIDListT = []
    #     with self.read_all() as res:
    #         np_table = self.np_read(
    #             res, 0, self.column_names, obj_ids, classif_ids, {}
    #         )
    #     return np_table, obj_ids, classif_ids
    #
    # @staticmethod
    # def np_read(
    #     res: Result,
    #     nb_lines: int,
    #     columns: List[str],
    #     obj_ids: ObjectIDListT,
    #     classif_ids: ClassifIDListT,
    #     replacements: Dict[str, float],
    # ) -> np.ndarray:
    #     nan = float("nan")
    #     repl_get = replacements.get
    #     features_list = []
    #     isfinite = math.isfinite  # not float("inf"), float("-inf") or NaN
    #     limit = nb_lines if nb_lines > 0 else None
    #     with res:
    #         for row in islice(res, limit):
    #             objid, classif_id, *vals = row
    #             vals = [
    #                 (
    #                     repl_get(a_col, nan)
    #                     if a_val is None or not isfinite(a_val)
    #                     else a_val
    #                 )
    #                 for a_val, a_col in zip(vals, columns)
    #             ]  # Map all absent values
    #             obj_ids.append(objid)
    #             classif_ids.append(classif_id)
    #             features_list.append(vals)
    #     # TODO: float32 is a shameless attempt to save memory
    #     np_table = np.array(features_list, dtype=np.float32)
    #     return np_table
    #
    # def np_stats(
    #     self, nb_table: np.ndarray
    # ) -> Tuple[Dict[str, float], Dict[str, float]]:
    #     # Compute medians & variance per _present_ feature
    #     np_medians_per_col = {}
    #     np_variances_per_col = {}
    #     for ndx, a_col in enumerate(self.column_names):
    #         feat_col = nb_table[:, ndx]
    #         # Clean from NaNs
    #         clean_col_col = feat_col[~np.isnan(feat_col)]
    #         np_median = np.median(clean_col_col)
    #         np_variance = np.var(clean_col_col)
    #         np_medians_per_col[a_col] = np_median
    #         np_variances_per_col[a_col] = np_variance
    #     return np_medians_per_col, np_variances_per_col

    def amend_sql(self, sql: str, params: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        return sql, params


class LimitedInCategoriesProjectSet(FeatureConsistentProjectSet):
    """
    Same as parent class, except that inside the projects we sample objects pseudo-randomly per category,
    for given categories. Or filter using given categories.
    """

    def __init__(
        self,
        session: Session,
        prj_ids: ProjectIDListT,
        column_names: List[str],
        random_limit: Optional[int],
        categories: List[ClassifIDT],
    ):
        """
        :param random_limit: If set, pick only 'fixed random' objects number from each category, inside
        each project from the dataset.
        :param categories: If valued, pick only objects with given classification.
        Otherwise, the subclass just does the same as its base.
        """
        assert random_limit is None or (
            random_limit is not None and len(categories) > 0
        )
        super().__init__(session=session, prj_ids=prj_ids, column_names=column_names)
        self.random_limit = random_limit
        self.categories = categories

    def _build_flat_union(self) -> Tuple[List[str], str, Dict[str, Any]]:
        if self.random_limit is None:
            return super()._build_flat_union()
        col_aliases = ["c%d" % num for num in range(len(self.column_names))]
        params: Dict[str, Any] = {
            "cats": self.categories,
            "random_limit": self.random_limit,
        }
        rndm_sels, flat_sels = [], []
        for idx, (an_obj_set, mapped) in enumerate(self._projects_with_mappings()):
            p = f"prj_{idx}"
            params[p] = an_obj_set.prj_id
            # Scan samples -> acquisitions -> obj_head once per project to sample objids
            rndm_sels.append(
                f"( SELECT sam2.projid, obh2.objid, obh2.classif_id, obh2.orig_id "
                f"FROM samples sam2 "
                f"JOIN acquisitions acq2 ON acq2.acq_sample_id = sam2.sampleid AND acq2.acquisid <@ acq_in_prj(:{p}) "
                f"JOIN obj_head obh2 ON obh2.acquisid = acq2.acquisid AND obh2.objid <@ obj_in_prj(:{p}) "
                f"AND obh2.classif_qual = 'V' AND obh2.classif_id = ANY(:cats) "
                f"WHERE sam2.projid = :{p} )"
            )
            selected_cols = SelectClause()
            for a_col in mapped:
                selected_cols.add_expr(a_col)
            table_refs = selected_cols.table_refs()
            if not table_refs.issubset({"obh", "obf"}):
                raise ValueError(
                    f"Unsupported feature tables for random sampling: {sorted(table_refs - {'obh', 'obf'})}"
                )
            # Join sampled rndm rows directly to obj_head/obj_field on objid (no second scan)
            cols = ", ".join(
                ["rndm.objid", "rndm.classif_id"]
                + [f"{c} AS {a}" for c, a in zip(mapped, col_aliases)]
            )
            joins = ""
            if "obh" in table_refs:
                joins += f"JOIN obj_head obh ON obh.objid = rndm.objid AND obh.objid <@ obj_in_prj(:{p}) "
            if "obf" in table_refs:
                joins += f"JOIN obj_field obf ON obf.objfid = rndm.objid AND obf.objfid <@ obj_in_prj(:{p}) "
            flat_sels.append(
                f"( SELECT {cols} FROM rndm {joins}WHERE rndm.projid = :{p} )"
            )
        sql = (
            "WITH rndm AS ( SELECT objid, projid, classif_id FROM ("
            " SELECT projid, objid, classif_id,"
            " ROW_NUMBER() OVER (PARTITION BY classif_id ORDER BY HASHTEXT(orig_id)) rrank"  # TODO predictable random?
            " FROM ( " + " UNION ALL ".join(rndm_sels) + " ) all_objs"
            ") q WHERE rrank <= :random_limit ), "
            "flat AS (" + " UNION ALL ".join(flat_sels) + " ) "
        )
        return col_aliases, sql, params

    def amend_sql(self, sql: str, params: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        if self.random_limit is None and len(self.categories) > 0:
            # Random-limited queries already filter categories inside rndm
            params["cats"] = self.categories
            return sql + " WHERE flat.classif_id = ANY(:cats) ", params
        return sql, params


class PermissionConsistentProjectSet(object):
    """
    A list of projects which can be tested, permission-speaking, against a user.
    """

    def __init__(self, session: Session, prj_ids: ProjectIDListT):
        assert len(prj_ids) > 0, "Empty project set"
        self.session = session
        self.prj_ids = prj_ids

    def can_be_administered_by(
        self,
        user_id: UserIDT,
        update_preference: Optional[bool] = True,
        action: Action = Action.ADMINISTRATE,
    ):
        """We just expect an Exception thrown (or not)"""
        for a_prj_id in self.prj_ids:
            RightsBO.user_wants(
                self.session,
                user_id,
                action,
                a_prj_id,
                update_preference=update_preference,
            )
