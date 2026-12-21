from datetime import UTC, datetime

import pytest

from macro_data.standalone import pull


@pytest.mark.live
def test_pull_unrate_live():
    res = pull("UNRATE", as_of=datetime(2020, 3, 1, 23, 59, 59, 999999, tzinfo=UTC))
    assert res.status == "ok", [s.to_dict() for s in res.steps]
    assert res.series_id == "us_unemployment_rate"
    last = res.table.to_pylist()[-1]
    assert (last["period"], last["value"]) == ("2020-01", 3.6)  # February came out on 6 March
