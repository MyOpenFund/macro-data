import numpy as np
import pytest

from macro_data.models.ar import fit_ar, forecast_one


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
