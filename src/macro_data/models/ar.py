"""AR(p) by OLS with an intercept, p chosen by BIC up to ``max_p`` (spec §9 ``naive``)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

__all__ = ["ArFit", "fit_ar", "forecast_one"]


@dataclass(frozen=True)
class ArFit:
    p: int
    coef: np.ndarray  # lag 1 first
    intercept: float
    sigma: float
    n_obs: int  # regression rows used

    @property
    def root(self) -> float:
        """Largest root modulus (eigenvalue of the companion matrix): 1 or more is unstable."""
        companion = np.zeros((self.p, self.p))
        companion[0] = self.coef
        companion[range(1, self.p), range(self.p - 1)] = 1.0
        return float(np.abs(np.linalg.eigvals(companion)).max())


def _design(y: np.ndarray, p: int, start: int) -> tuple[np.ndarray, np.ndarray]:
    """Rows t = start..n-1: [1, y[t-1], …, y[t-p]] → y[t]."""
    n = len(y)
    x = np.ones((n - start, p + 1))
    for lag in range(1, p + 1):
        x[:, lag] = y[start - lag : n - lag]
    return x, y[start:]


def fit_ar(
    y: np.ndarray, *, max_p: int = 4, min_obs_per_param: int = 3, holes: bool = False
) -> ArFit:
    """Fit AR(p), p in 1..max_p by BIC on a common sample (the first ``max_p`` points are
    conditioning values for every p, so the criteria compare the same observations). A lag
    order is a candidate only with at least ``min_obs_per_param`` target observations per
    parameter; none → ValueError (a saturated fit on a short history is degenerate).

    ``holes=True`` accepts NaN for missing periods: a row is dropped when its target or one of
    its ``max_p`` lags is missing, so every order still compares the same rows."""
    y = np.asarray(y, dtype=float)
    if y.ndim != 1 or not (holes or np.all(np.isfinite(y))):
        raise ValueError("fit_ar needs a finite 1-d series")
    if len(y) > max_p:
        full, targets = _design(y, max_p, max_p)
        rows = np.isfinite(full).all(axis=1) & np.isfinite(targets)
    else:
        rows = np.zeros(0, dtype=bool)
    best = None
    for p in range(1, max_p + 1):
        if rows.sum() < min_obs_per_param * (p + 1):
            continue
        x, target = _design(y, p, max_p)
        x, target = x[rows], target[rows]
        beta, *_ = np.linalg.lstsq(x, target, rcond=None)
        resid = target - x @ beta
        n = len(target)
        rss = float(resid @ resid)
        sigma2 = max(rss / n, 1e-300)
        bic = n * np.log(sigma2) + (p + 1) * np.log(n)
        if best is None or bic < best[0]:
            dof = max(n - (p + 1), 1)
            best = (bic, ArFit(p, beta[1:].copy(), float(beta[0]), float(np.sqrt(rss / dof)), n))
    if best is None:
        raise ValueError(
            f"fit_ar needs at least {min_obs_per_param * 2} complete rows after the first "
            f"{max_p} points, got {rows.sum()}"
        )
    return best[1]


def forecast_one(fit: ArFit, y: np.ndarray) -> float:
    """One-step-ahead forecast after the last value of ``y``."""
    y = np.asarray(y, dtype=float)
    if len(y) < fit.p:
        raise ValueError("not enough history for the fitted lag order")
    lags = y[::-1][: fit.p]
    return float(fit.intercept + fit.coef @ lags)
