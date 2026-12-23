Eurostat euro-indicators news releases, downloaded 2026-12-20 with the package User-Agent.
Eurostat content, reuse authorised with acknowledgement of the source (Commission Decision
2011/833/EU). Trimmed to what the tests read.

- `feed_page1.xml`: entries picked from pages 1-9 of the euro-indicators Atom feed
  `https://ec.europa.eu/eurostat/news/euro-indicators?p_p_id=estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view&p_p_resource_id=atom&p_p_cacheability=cacheLevelPage&_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_sort=lastUpdateDate&_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_collection=CAT_PREREL&_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_pageNumber=<n>&_estatsearchportlet_WAR_estatsearchportlet_INSTANCE_OaTpFrwlabNK_pageSize=500`
  (feed header of page 1 kept, entries unchanged).
- `<code>.html` (March 2024 on): release pages `https://ec.europa.eu/eurostat/product?code=<code>`
  (redirects to `https://ec.europa.eu/eurostat/en/web/products-euro-indicators/w/<code>`). Kept:
  the `og:title`, `og:url` and `article:published_time` meta tags and the release content from
  `<div class="component-euind-content ...">` to the end of the table the parser reads; images,
  scripts and presentational attributes (style, align, height, width...) removed.
- `<code>-EN.txt` (2015 to February 2024): text of the English PDF
  `https://ec.europa.eu/eurostat/documents/2995521/<id>/<CODE>-EN.pdf/<uuid>?t=<ms>` (link taken
  from the landing page), extracted with pypdf 7.4.2, cut after the table the parser reads, and
  lines holding a single number or quarter (chart axes) removed.
- `2-30012015-bp-EN.pdf`: the whole English PDF of 2-30012015-BP (41 kB), a release revised in
  place ("This News Release has been revised following an inversion of the data ..."):
  `https://ec.europa.eu/eurostat/documents/2995521/6581740/2-30012015-BP-EN.pdf/d776fbcc-89b2-4bae-beb0-ad30fa709244?t=1422617380000`.
- `landing_2-30012015-bp.html`: landing page of 2-30012015-bp (PDF era), only its `og:` meta tags
  and the links to the PDFs kept.

- 2-04062019-ap, 2-30042020-bp and 2-31032021-ap were downloaded 2026-12-23; in the first one the
  lines holding a single year are kept (its table header is split over them).

Releases: HICP flash 2-02032015-bp, 2-01022019-ap, 2-04062019-ap, 2-29052020-ap, 2-31032021-ap, 2-01022023-ap, 2-01032024-ap, 2-01122026-ap,
2-30012015-bp (revised); GDP flash (t+45) 2-13022015-ap, 2-14022019-ap, 2-14112025-ap; GDP
preliminary flash (t+30) 2-31012019-ap, 2-30042020-bp, 2-31012023-ap, 2-30042024-bp, 2-30102026-ap.
