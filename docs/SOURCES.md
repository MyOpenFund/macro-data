# Sources

One row per source code declared in `macro_data.sources` (entry point `open_data_store.sources`).
Flags are descriptive: nothing in the package drops or hides a row because of one. A blank
"redistribution" means the terms do not state it at the source level. FRED/ALFRED series that
carry a third-party copyright (the word "Copyright" in the series notes) are marked
`redistribution = restricted` per series in `macro_series`: personal use only.

| Code | Provider | Terms | Licence | Redistribution | Key | Rate policy |
|---|---|---|---|---|---|---|
| `alfred` | FRED/ALFRED API (St. Louis Fed) | [terms](https://fred.stlouisfed.org/docs/api/terms_of_use.html) | FRED API terms; series keep their owners' copyrights | per series | `FRED_API_KEY` (free) | undocumented; limiter 60 requests/min, backoff on 429/5xx |
| `fredmd` | FRED-MD / FRED-QD vintage files | [page](https://www.stlouisfed.org/research/economists/mccracken/fred-databases) | none stated; series keep their owners' copyrights | — | none | one file per vintage |
| `philly_rtdsm` | Philadelphia Fed Real-Time Data Set | [page](https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/real-time-data-set-for-macroeconomists) | public research data | — | none | monthly files |
| `philly_spf` | Philadelphia Fed Survey of Professional Forecasters | [page](https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/survey-of-professional-forecasters) | public research data | — | none | quarterly files |
| `ecb` | ECB Data Portal (SDMX) | [policy](https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html) | free reuse, source cited | yes | none | polite limiter |
| `ecb_rtd` | ECB Real-Time Database | as `ecb` | as `ecb` | yes | none | polite limiter |
| `ecb_spf` | ECB Survey of Professional Forecasters | as `ecb` | as `ecb` | yes | none | polite limiter |
| `eurostat` | Eurostat dissemination API (SDMX) | [copyright](https://ec.europa.eu/eurostat/about-us/policies/copyright) | CC BY 4.0 | yes | none | polite limiter |
| `eurostat_releases` | Eurostat euro indicators news releases (news feed, release documents, and the Commission's press corner for 2001-2004) | as `eurostat` | CC BY 4.0 | yes | none | polite limiter |
| `eurostat_calendar` | Eurostat release calendar | as `eurostat` | CC BY 4.0 | yes | none | one file |
| `bundesbank` | Deutsche Bundesbank SDMX web service | [page](https://www.bundesbank.de/en/statistics/time-series-databases) | reuse with the source cited (to verify) | — | none | polite limiter |
| `treasury` | US Treasury interest rate statistics | [page](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics) | public domain | yes | none | one file per year |
| `fed_h15` | Federal Reserve H.15 | [page](https://www.federalreserve.gov/releases/h15/) | public domain | yes | none | — |
| `cleveland_nowcast` | Cleveland Fed inflation nowcasting | [page](https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting) | CC BY 4.0; cite "Inflation Nowcasting. Federal Reserve Bank of Cleveland. https://doi.org/10.26509/frbc-inflationnowcast" | yes | none | three files |
| `atlanta_gdpnow` | Atlanta Fed GDPNow archive workbook (`TrackingArchives`, real time from 2014 Q2) | [page](https://www.atlantafed.org/cqer/research/gdpnow) | public research data | — | none | one workbook, fetched rarely |
| `nyfed_nowcast` | NY Fed Staff Nowcast | [page](https://www.newyorkfed.org/research/policy/nowcast) | NY Fed terms of use | — | none | one workbook |
| `bls_calendar` | BLS release schedule (`bls.ics`) | [page](https://www.bls.gov/schedule/) | public domain | yes | none; a contact e-mail as User-Agent (`MACRO_DATA_CONTACT_EMAIL`), as BLS asks of scripted clients | one file |
| `bea_calendar` | BEA release schedule | [page](https://www.bea.gov/news/schedule) | public domain | yes | none | one file |
| `macro_data` | surprises computed by this package | [repo](https://github.com/MyOpenFund/macro-data) | inputs keep their terms | — | none | — |
