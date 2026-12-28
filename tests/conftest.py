import os

import pytest

# CI guards for the docs and slow markers (tests/ci_guards.py); off unless CI sets their variables.
pytest_plugins = ["ci_guards"]


def pytest_collection_modifyitems(config, items):
    if os.environ.get("MACRO_DATA_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live provider call: set MACRO_DATA_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
