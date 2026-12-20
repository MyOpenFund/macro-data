# macro-data

Official macroeconomic open data with full vintage history, for
[MyOpenFund](https://github.com/MyOpenFund). It collects series from official statistical
providers and central banks, keeps every raw answer in an immutable archive, builds one row per
vintage with the time each value became known (`known_at`), and writes look-ahead-free batches
into [open-data-store](https://github.com/MyOpenFund/open-data-store).

Status: under construction (chantier 1). Nothing is released yet.

## Principles

- **Vintages, not only series.** Every value carries its reference period, the time it was
  released and every later revision. Using a revised value in a backtest is look-ahead; the read
  helpers never return a value known after the date you ask for.
- **Point-in-time tiers.** Each row says how its vintage is known: `A` historical vintages from the
  provider, `B` vintages captured by this package, `C` latest value only (refused by default).
- **Official sources only**, through their official APIs and files, with their terms respected and
  an honest User-Agent. Keys come from environment variables and are never logged or archived.
- **Conservative times.** When the exact release time is unknown, `known_at` is later, never
  earlier.

## Install (development)

```
pip install -e ".[dev]"
pytest -q
```

## Sources and notices

This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of
St. Louis.

Cleveland Fed inflation nowcasts (CC BY 4.0): Inflation Nowcasting. Federal Reserve Bank of
Cleveland. https://doi.org/10.26509/frbc-inflationnowcast

## Licence

Code: MIT. Data keep the licence of their source; see `docs/SOURCES.md`.
