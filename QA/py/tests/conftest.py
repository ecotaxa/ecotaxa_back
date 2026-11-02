#
# As per pytest doc, gather common fixtures in this specially-named file
#
# noinspection PyUnresolvedReferences
from config_fixture import *

# noinspection PyUnresolvedReferences
from db_fixture import *

# noinspection PyUnresolvedReferences
from fastapi_fixture import *

# noinspection PyUnresolvedReferences
from tstlogs_fixture import *

# noinspection PyUnresolvedReferences
from logspy_feature import *

# noinspection PyUnresolvedReferences
from taxoserver_fixture import *


def pytest_addoption(parser):
    # Subject x action probe (test_subject_matrix_probe.py): write PROBE_REPORT.md at the repo root
    parser.addoption("--probe-report", action="store_true", default=False)


def pytest_configure(config):
    config.addinivalue_line("markers", "probe: subject x action probe of the API")
