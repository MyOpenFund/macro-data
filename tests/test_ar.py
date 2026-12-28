import numpy as np
import pytest

from macro_data.models.ar import ArFit, fit_ar, forecast_one


@pytest.mark.slow
def test_ar1_recovered():
    rng = np.random.default_rng(7)
    y = np.zeros(400)
    for t in range(1, 400):
        y[t] = 0.5 * y[t - 1] + rng.normal()
    fit = fit_ar(y, max_p=4)
    assert fit.p == 1 and abs(fit.coef[0] - 0.5) < 0.1


def test_forecast_one():
    rng = np.random.default_rng(1)
    y = 2.0 + rng.normal(size=60).cumsum() * 0.0 + rng.normal(size=60) * 0.01
    fit = fit_ar(y, max_p=2)
    assert abs(forecast_one(fit, y) - 2.0) < 0.05


def test_bad_inputs():
    with pytest.raises(ValueError):
        fit_ar(np.array([1.0, 2.0, 3.0]))
    with pytest.raises(ValueError):
        fit_ar(np.array([1.0, np.nan] * 10))


def test_short_history_is_refused_not_saturated():
    with pytest.raises(ValueError):
        fit_ar(np.linspace(1.0, 2.0, 9), max_p=4)  # 5 targets: even p=1 needs 6
    fit = fit_ar(np.linspace(1.0, 2.0, 12) + np.sin(np.arange(12)), max_p=4)
    assert fit.p == 1  # 8 targets: p=2 would need 9


def test_root_of_a_fit():
    fit = lambda *coef: ArFit(len(coef), np.array(coef), 0.0, 1.0, 50)  # noqa: E731
    assert fit(0.5).root == pytest.approx(0.5)
    assert fit(-1.2).root == pytest.approx(1.2)
    assert fit(1.5, -0.5).root == pytest.approx(1.0)  # roots 1 and 0.5
    assert fit(0.0, -0.81).root == pytest.approx(0.9)  # a complex pair


def test_holes_drop_only_the_rows_they_touch():
    rng = np.random.default_rng(3)
    y = np.zeros(120)
    for t in range(1, 120):
        y[t] = 0.6 * y[t - 1] + rng.normal()
    full = fit_ar(y)
    assert full.n_obs == 116
    holed = y.copy()
    holed[60] = np.nan
    with pytest.raises(ValueError):
        fit_ar(holed)  # refused unless asked for
    fit = fit_ar(holed, holes=True)
    assert fit.n_obs == 116 - 5  # the hole as target, then as lag 1 to 4
    assert abs(fit.coef[0] - 0.6) < 0.2
    same = fit_ar(y, holes=True)
    assert same.p == full.p and (same.coef == full.coef).all()
    lead = np.concatenate([[np.nan] * 3, y])
    assert (fit_ar(lead, holes=True).coef == full.coef).all()  # a leading hole costs nothing more
    with pytest.raises(ValueError):
        fit_ar(np.array([1.0, np.nan] * 30), holes=True)  # no complete row
