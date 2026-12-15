import importlib

from sqlalchemy import select
from typer.testing import CliRunner

from API_operations.helpers.Service import Service
from DB.Job import Job, DBJobStateEnum
from tests.credentials import ADMIN_USER_ID, ORDINARY_USER_USER_ID

runner = CliRunner()


def get_app():
    # cmds.db_upg.db_conn and cmds.manage instantiate Config() and establish a DB connection
    # at module import time. We reload them here so they evaluate under the active test environment
    # configuration (e.g., APP_CONFIG set by pytest fixtures) rather than default/cached settings.
    import cmds.db_upg.db_conn

    importlib.reload(cmds.db_upg.db_conn)
    import cmds.manage

    importlib.reload(cmds.manage)
    return cmds.manage.app


def test_manage_help(config):
    app = get_app()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "run-nightly" in result.output
    assert "db" in result.output


def test_manage_run_nightly_help(config):
    app = get_app()
    result = runner.invoke(app, ["run-nightly", "--help"])
    assert result.exit_code == 0
    assert "--user-id" in result.output
    assert "-u" in result.output


def test_manage_run_nightly_missing_user_id(config):
    app = get_app()
    result = runner.invoke(app, ["run-nightly"])
    assert result.exit_code != 0
    assert "Missing option" in result.output or "user-id" in result.output


def test_manage_run_nightly_explicit_admin_user_id(fastapi, database, mock_taxoserver):
    app = get_app()
    result = runner.invoke(app, ["run-nightly", "--user-id", str(ADMIN_USER_ID)])
    assert result.exit_code == 0
    assert (
        f"Starting NightlyMaintenance job for admin user #{ADMIN_USER_ID}..."
        in result.output
    )
    assert "Executing maintenance tasks..." in result.output
    assert "finished successfully." in result.output

    # Verify in DB that job was executed and finished
    with Service() as sce:
        qry = select(Job).filter_by(type="NightlyMaintenance").order_by(Job.id.desc())
        job = sce.session.scalar(qry)
        assert job is not None
        assert job.state == DBJobStateEnum.Finished
        assert job.owner_id == ADMIN_USER_ID

    # Verify short option -u also works
    result_short = runner.invoke(app, ["run-nightly", "-u", str(ADMIN_USER_ID)])
    assert result_short.exit_code == 0
    assert (
        f"Starting NightlyMaintenance job for admin user #{ADMIN_USER_ID}..."
        in result_short.output
    )
    assert "finished successfully." in result_short.output


def test_manage_run_nightly_non_admin_user_id(database):
    app = get_app()
    result = runner.invoke(
        app, ["run-nightly", "--user-id", str(ORDINARY_USER_USER_ID)]
    )
    assert result.exit_code != 0


def test_manage_run_nightly_job_failure(database, monkeypatch):
    from API_operations.helpers.JobService import JobServiceBase

    app = get_app()

    def mock_run_in_background(self):
        # Set job state to Error in DB to simulate job failure
        with Service() as service:
            job = service.session.get(Job, self.job_id)
            if job:
                job.state = DBJobStateEnum.Error
                job.progress_msg = "Simulated failure"
                service.session.commit()

    monkeypatch.setattr(JobServiceBase, "run_in_background", mock_run_in_background)

    result = runner.invoke(app, ["run-nightly", "-u", str(ADMIN_USER_ID)])
    assert result.exit_code == 1
    assert "failed: Simulated failure" in result.output


def test_manage_db_build_includes_projects_variables(database):
    from sqlalchemy import inspect
    from DB.Project import Project

    _ = get_app()
    assert "projects_variables" in Project.metadata.tables
    with Service() as sce:
        assert inspect(sce.session.get_bind()).has_table("projects_variables")


def test_project_variables_relationship(database):
    from DB.Instrument import Instrument
    from DB.Project import Project
    from DB.ProjectVariables import ProjectVariables

    with Service() as sce:
        instrument_id = sce.session.scalar(select(Instrument.instrument_id))
        assert instrument_id is not None
        prj = Project(title="tmp_vars_rel_test", instrument_id=instrument_id)
        pv = ProjectVariables(subsample_coef="1/2")
        prj.variables = pv
        sce.session.add(prj)
        sce.session.flush()

        assert prj.variables is pv
        assert pv.project is prj
        assert pv.project_id == prj.projid

        sce.session.delete(prj)
        sce.session.flush()
        sce.session.rollback()


def test_manage_db_build_includes_taxo_recast_and_migrated_ids(database):
    from sqlalchemy import inspect
    from DB.Project import Project

    _ = get_app()
    expected_tables = (
        "taxo_recast",
        "objid_old_2_new",
        "samid_old_2_new",
        "acqid_old_2_new",
    )
    for table_name in expected_tables:
        assert table_name in Project.metadata.tables
    with Service() as sce:
        inspector = inspect(sce.session.get_bind())
        for table_name in expected_tables:
            assert inspector.has_table(table_name)


def test_taxo_recast_relationships(database):
    from DB.Collection import Collection
    from DB.Instrument import Instrument
    from DB.Project import Project
    from DB.TaxoRecast import TaxoRecast, RecastOperation

    with Service() as sce:
        instrument_id = sce.session.scalar(select(Instrument.instrument_id))
        assert instrument_id is not None
        prj = Project(title="tmp_recast_rel_test", instrument_id=instrument_id)
        col = Collection(
            title="tmp_recast_col_test",
            external_id="tmp_ext_id",
            external_id_system="tmp_sys",
        )
        sce.session.add_all([prj, col])
        sce.session.flush()

        recast_prj = TaxoRecast(
            project=prj,
            operation=RecastOperation.project_export.value,
            transforms={},
            documentation={},
        )
        recast_col = TaxoRecast(
            collection=col,
            operation=RecastOperation.collection_export.value,
            transforms={},
            documentation={},
        )
        sce.session.add_all([recast_prj, recast_col])
        sce.session.flush()

        assert recast_prj.project is prj
        assert recast_prj.project_id == prj.projid
        assert recast_col.collection is col
        assert recast_col.collection_id == col.id

        sce.session.rollback()
