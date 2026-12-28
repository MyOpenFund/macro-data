from pathlib import Path

import pytest

import macro_data

README = Path(__file__).resolve().parents[1] / "README.md"

FRED_NOTICE = (
    "This product uses the FRED® API but is not endorsed or certified by the Federal Reserve "
    "Bank of St. Louis."
)
CLEVELAND_CITATION = (
    "Inflation Nowcasting. Federal Reserve Bank of Cleveland. "
    "https://doi.org/10.26509/frbc-inflationnowcast"
)


def test_version_and_rule_version():
    assert macro_data.__version__ == "0.1.0"
    assert isinstance(macro_data.RULE_VERSION, int) and macro_data.RULE_VERSION >= 1


@pytest.mark.docs
def test_readme_notices():
    text = " ".join(README.read_text(encoding="utf-8").split())
    assert FRED_NOTICE in text
    assert CLEVELAND_CITATION in text
