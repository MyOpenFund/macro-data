# Data issues

What a user should know before trusting a date or a value. Generated from
`src/macro_data/calendar/date_corrections.toml` (`python -m macro_data.corrections`); do not edit.

## Corrected dates

Providers sometimes date a value before it was published. The cases found are corrected, and each
corrected row says so: `known_at_basis` is `corrected`, `known_at_provider` keeps the time the row
would have had, `date_correction_id` names the entry below. `read.series_asof`,
`read.first_release` and `read.vintage_matrix` warn with `DateCorrectedWarning`;
`read.date_corrections()` returns this list.

- **proven**: the value was published after the provider's date.
- **precaution**: an official release came the next morning and the values cannot tell whether the
  provider already had it. The later time is used: a few hours late is safe, early is not.

A correction applies to everything the provider filed under that date, unless the reason names one
day or month: a revision filed with it moves too, since it cannot be told apart. In the table,
21:59 and 22:59 UTC are the end of the day in Europe.

`macro-data acceptance` and the daily job compare the first value of each period with the official
Eurostat release (`known_before_release`), so a new case is reported when it concerns a first
value. A revision dated too early is not detected. Published rows are never changed: a case added
here after its row was published adds the corrected row beside the early one (same value, later
`known_at`), and the early row stays until a `RULE_VERSION` bump republishes the rows without it.
Until then `first_release` and reads before the corrected time return the early row, and the daily
job stays degraded.

42 entries: 23 proven, 19 precaution.

| Series | Provider's date | Corrected (UTC) | Certainty | Reason |
|---|---|---|---|---|
| `us_h15_cmt_1m`, `us_h15_cmt_3m`, `us_h15_cmt_6m`, `us_h15_cmt_1y`, `us_h15_cmt_2y`, `us_h15_cmt_3y`, `us_h15_cmt_5y`, `us_h15_cmt_7y`, `us_h15_cmt_10y`, `us_h15_cmt_20y`, `us_h15_cmt_30y` | 2015-04-01 (alfred) | 2015-04-02 20:30 | proven | ALFRED dates these yields the day they were observed; the Federal Reserve publishes them the next business day. Only the yields of that day move. ([evidence](https://www.federalreserve.gov/releases/h15/)) |
| `us_h15_cmt_1m`, `us_h15_cmt_3m`, `us_h15_cmt_6m`, `us_h15_cmt_1y`, `us_h15_cmt_2y`, `us_h15_cmt_3y`, `us_h15_cmt_5y`, `us_h15_cmt_7y`, `us_h15_cmt_10y`, `us_h15_cmt_20y`, `us_h15_cmt_30y` | 2015-04-02 (alfred) | 2015-04-03 20:30 | proven | ALFRED dates these yields the day they were observed; the Federal Reserve publishes them the next business day. Only the yields of that day move. ([evidence](https://www.federalreserve.gov/releases/h15/)) |
| `us_pce_price_index`, `us_pce_core_price_index` | 2025-04-30 (alfred) | 2025-04-30 14:00 | proven | The BEA published at 10:00 New York that day, not at its usual 08:30. ([evidence](https://www.bea.gov/news/schedule)) |
| `us_pce_price_index`, `us_pce_core_price_index` | 2025-12-05 (alfred) | 2025-12-05 15:00 | proven | The BEA published at 10:00 New York that day, not at its usual 08:30. ([evidence](https://www.bea.gov/news/schedule)) |
| `us_pce_price_index`, `us_pce_core_price_index` | 2026-01-22 (alfred) | 2026-01-22 15:00 | proven | The BEA published at 10:00 New York that day, not at its usual 08:30. ([evidence](https://www.bea.gov/news/schedule)) |
| `ea_esi` | 2003-07-30 (ecb_rtd) | 2003-07-31 21:59 | proven | The ECB vintage already holds the July 2003 sentiment indicator, published by the Commission the next day. ([evidence](https://ec.europa.eu/economy_finance/db_indicators/surveys/documents/2003/bcs0703_en.pdf)) |
| `ea_esi` | 2005-05-03 (ecb_rtd) | 2005-05-31 21:59 | proven | The ECB vintage holds the May 2005 sentiment indicator, published by the Commission on 31 May. What was filed with it moves too. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=IP/05/635&language=en)) |
| `ea_esi` | 2005-06-01 (ecb_rtd) | 2005-06-30 21:59 | proven | The ECB vintage holds the June 2005 sentiment indicator, published by the Commission on 30 June. What was filed with it moves too. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=IP/05/818&language=en)) |
| `ea_gdp_real` | 2003-03-05 (ecb_rtd) | 2003-03-06 22:59 | proven | The ECB vintage already holds the level of GDP for the fourth quarter of 2002, published by Eurostat the next day. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=STAT/03/28&language=en)) |
| `ea_gdp_real` | 2003-06-04 (ecb_rtd) | 2003-06-05 21:59 | proven | The ECB vintage already holds the level of GDP for the first quarter of 2003, published by Eurostat the next day. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=STAT/03/64&language=en)) |
| `ea_gdp_real` | 2008-12-03 (ecb_rtd) | 2008-12-04 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-04122008-ap_0)) |
| `ea_gdp_real` | 2009-03-04 (ecb_rtd) | 2009-03-05 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-05032009-ap)) |
| `ea_gdp_real` | 2009-12-02 (ecb_rtd) | 2009-12-03 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-03122009-bp)) |
| `ea_gdp_real` | 2010-03-03 (ecb_rtd) | 2010-03-04 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-04032010-ap)) |
| `ea_gdp_real` | 2010-09-01 (ecb_rtd) | 2010-09-02 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-02092010-bp)) |
| `ea_gdp_real` | 2010-12-01 (ecb_rtd) | 2010-12-02 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-02122010-bp)) |
| `ea_gdp_real` | 2011-03-02 (ecb_rtd) | 2011-03-03 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-03032011-bp)) |
| `ea_gdp_real` | 2012-06-05 (ecb_rtd) | 2012-06-06 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-06062012-ap)) |
| `ea_gdp_real` | 2012-09-05 (ecb_rtd) | 2012-09-06 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-06092012-ap)) |
| `ea_gdp_real` | 2012-12-05 (ecb_rtd) | 2012-12-06 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-06122012-ap)) |
| `ea_gdp_real` | 2017-06-07 (ecb_rtd) | 2017-06-08 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-08062017-ap)) |
| `ea_gdp_real` | 2017-09-06 (ecb_rtd) | 2017-09-07 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-07092017-ap)) |
| `ea_gdp_real` | 2019-03-06 (ecb_rtd) | 2019-03-07 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-07032019-ap)) |
| `ea_gdp_real` | 2019-06-05 (ecb_rtd) | 2019-06-06 09:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-06062019-ap)) |
| `ea_gdp_real` | 2020-04-29 (ecb_rtd) | 2020-04-30 09:00 | proven | The ECB vintage already holds the GDP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30042020-bp)) |
| `ea_gdp_real` | 2025-01-29 (ecb_rtd) | 2025-01-30 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30012025-ap)) |
| `ea_gdp_real` | 2025-10-29 (ecb_rtd) | 2025-10-30 10:00 | precaution | Eurostat published GDP the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30102025-ap)) |
| `ea_gdp_real` | 2026-04-29 (ecb_rtd) | 2026-04-30 09:00 | proven | The ECB vintage already holds the GDP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30042026-bp)) |
| `ea_hicp_yoy` | 2003-07-30 (ecb_rtd) | 2003-07-31 21:59 | proven | The ECB vintage already holds inflation of July 2003, published by Eurostat the next day. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=STAT/03/87&language=en)) |
| `ea_hicp_yoy` | 2006-08-30 (ecb_rtd) | 2006-08-31 09:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-31082006-ap)) |
| `ea_hicp_yoy` | 2009-01-14 (ecb_rtd) | 2009-01-15 10:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-15012009-ap)) |
| `ea_hicp_yoy` | 2015-07-15 (ecb_rtd) | 2015-07-16 09:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-16072015-bp)) |
| `ea_hicp_yoy` | 2020-04-29 (ecb_rtd) | 2020-04-30 09:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30042020-ap)) |
| `ea_hicp_yoy` | 2024-10-16 (ecb_rtd) | 2024-10-17 09:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-17102024-ap)) |
| `ea_hicp_yoy` | 2026-04-29 (ecb_rtd) | 2026-04-30 09:00 | proven | The ECB vintage already holds the HICP figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=2-30042026-ap)) |
| `ea_hicp_yoy`, `ea_unemployment_rate`, `ea_gdp_real` | 2007-01-10 (ecb_rtd) | 2007-02-07 22:59 | proven | The ECB filed the content of its February 2007 vintage under January: it holds HICP of January 2007 and unemployment of December 2006, published on 31 January. ([evidence](https://ec.europa.eu/eurostat/product?code=2-31012007-bp)) |
| `ea_unemployment_rate` | 2004-06-30 (ecb_rtd) | 2004-07-01 21:59 | proven | The ECB vintage already holds unemployment of May 2004, published by Eurostat the next day. ([evidence](https://ec.europa.eu/commission/presscorner/api/documents?reference=STAT/04/84&language=en)) |
| `ea_unemployment_rate` | 2005-11-30 (ecb_rtd) | 2005-12-01 10:00 | precaution | Eurostat published unemployment the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=3-01122005-ap)) |
| `ea_unemployment_rate` | 2015-06-02 (ecb_rtd) | 2015-06-03 09:00 | proven | The ECB vintage already holds the unemployment figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=3-03062015-bp)) |
| `ea_unemployment_rate` | 2020-04-29 (ecb_rtd) | 2020-04-30 09:00 | proven | The ECB vintage already holds the unemployment figures Eurostat published the next morning. ([evidence](https://ec.europa.eu/eurostat/product?code=3-30042020-cp)) |
| `ea_unemployment_rate` | 2025-10-29 (ecb_rtd) | 2025-10-30 10:00 | precaution | Eurostat published unemployment the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=3-30102025-bp)) |
| `ea_unemployment_rate` | 2026-04-29 (ecb_rtd) | 2026-04-30 09:00 | precaution | Eurostat published unemployment the next morning; the values cannot tell whether the ECB vintage already held them. ([evidence](https://ec.europa.eu/eurostat/product?code=3-30042026-cp)) |

## Known limits

- **Euro-area revisions** (inflation, unemployment, GDP level, sentiment) come from the ECB
  Real-Time Database until the end of 2027. It has about eight vintages a year, so a revision often
  arrives days or weeks after its publication. Its dates were compared one by one with the
  releases since 2001 in December 2026: the cases above are the only ones found. First
  published values of inflation and unemployment come from the release itself, at its time;
  `ea_gdp_real` and `ea_esi` have the ECB dates only.
- **Euro-area core inflation, GDP growth, and the monthly change of industrial production and
  retail trade** have their first published values (core inflation since 2015, the others since
  2001) but no dated revisions: their full history is tier C, refused unless `allow_tier_c=True`.
- **Euro-area GDP growth** is the first estimate available: about ten weeks after the quarter in
  2001-2002, then 45 days (flash), then 30 days (preliminary flash) from 2016.
- **The euro area grew** from 12 to 21 countries: a first value covers the countries of its day.
- **Eurostat releases corrected in place** (inflation of January 2015 and January 2026, GDP of
  13 May 2016 and 15 May 2019, industrial production of December 2024) are left out: Eurostat
  overwrote the original value. Before 2025 the news feed does not mark a corrected text, so an
  older correction could be read as a first value; none was found.
- **US consumer price vintages** each have their own index base (changed in 1953, 1962, 1971 and
  1988 for the unadjusted index): compare values of one vintage only.
- **Old US retail sales** (`us_retail_sales_sic`): for March 1970 to February 1972 and June 1991
  to March 1992 the first value held comes a month later than usual, probably the first revision.
- **US October 2025**: the consumer price index and the unemployment rate have no first value.
- **Times before 1990** are the end of the day: the hour of old releases is not documented.
