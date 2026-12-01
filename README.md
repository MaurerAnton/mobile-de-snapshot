# mobile-de-snapshot

A tiny **Wayback Machine for one mobile.de dealer page** — daily snapshots, day-by-day diff, static
frontend you can drop on any web host.

No browser, no headless Chrome, no API key, no cookie-banner clicking.

## Why it works without a browser

`home.mobile.de/<DEALER>` is a Next.js page that ships **all data inside the server HTML**:

| what | where |
|---|---|
| dealer identity | `<script type="application/ld+json">` → `@type: AutoDealer` (name, address, phone, geo, rating) |
| every vehicle | React Server Components payload in `self.__next_f.push([n,"…"])` chunks |

We `GET` the page and pull the JSON out of those two places. Because we never render the page,
the consent dialog never exists — there is nothing to click and nothing to accept.

## What one snapshot contains

```
snapshots/2026-12-01.json
{
  "date": "2026-12-01",
  "source": "https://home.mobile.de/SOMEDEALER",
  "dealer": { name, street, postal, city, phone, lat, lon, rating, reviews, url },
  "count": 20,
  "vehicles": [
    { id, title, price_eur, price, net_eur, vat_percent, category,
      mileage_km, first_reg, power, fuel, transmission, emission,
      displacement, images, thumb, has_damage, is_new }
  ]
}
```

Vehicles are matched across days by `id`, so the diff is reliable even if titles change.

### Pictures

Every vehicle keeps the **full list of its photo ids** (`photos`). The frontend builds URLs from them,
because only two size rules exist on mobile.de's image host:

```
https://img.classistatic.de/api/v1/mo-prod/images/<id>?rule=mo-640.jpg    # card thumbnail
https://img.classistatic.de/api/v1/mo-prod/images/<id>?rule=mo-1600.jpg   # lightbox
```

The bare URI without `?rule=` answers 400 — that rule param is not optional.
Click a picture in the timeline for the 1600 px view, ← → walks through all photos of that car,
Esc closes.

## Usage

```bash
python3 mobile-de-snapshot.py                        # snapshot the default dealer
MOBILE_DE_DEALER=SOMEDEALER python3 mobile-de-snapshot.py   # env instead of argument
python3 mobile-de-snapshot.py --dry-run              # fetch, print summary, write nothing
```

Only the Python standard library is used.

### Seed the past from the Wayback Machine

You do not have to start empty — old captures of the same page can fill the earlier days:

```bash
python3 mobile-de-snapshot.py --backfill 40      # try the last 40 archived days
python3 mobile-de-snapshot.py --rebuild          # regenerate index.json + data.js only
```

It asks the Wayback CDX API for one capture per day, fetches the raw original
(`web/<ts>id_/…`) and runs the **same** parser. Days whose layout predates the
React payload (before ~2026) simply yield nothing and are skipped.

```
2026-10-27  20  add 20  rem 0  chg 0     ← baseline
2026-11-07  20  add  5  rem 5  chg 0
2026-11-16  20  add  3  rem 3  chg 2
2026-12-01  20  add  5  rem 5  chg 0     ← today
```

### Cron

```cron
17 4 * * * cd /path/to/mobile-de-snapshot && MOBILE_DE_DEALER=SOMEDEALER python3 mobile-de-snapshot.py --mirror >> cron.log 2>&1
```

One run per day is enough: the filename is the date, so re-running only refreshes that day.

### On a server that has no IPv4

Some cheap VMs (e.g. Google Cloud instances without an external IPv4) only route IPv6. mobile.de's
picture CDN and archive.org are IPv4-only, so nothing seems to work there. Two things are needed:

```sh
ALL_PROXY=socks5h://127.0.0.1:40000 python3 mobile-de-snapshot.py --dry-run
```

* **curl is used when available.** Akamai in front of mobile.de answers `403 Zugriff verweigert` to
  HTTP/1.1 clients — python's `urllib` included — but serves the same request over HTTP/2. So the
  script shells out to curl when it finds it and keeps urllib as fallback.
* **ALL_PROXY** is understood by curl directly (`socks5h://` resolves names on the proxy side). Free
  IPv4-through-IPv6: install `cloudflare-warp`, `warp-cli --accept-tos mode proxy`,
  `warp-cli --accept-tos proxy port 40000` and `warp-cli --accept-tos connect` — then everything above
  works, including archive.org.

## Frontend

`timeline.html` is static — no build step, no server-side anything.

* horizontal day strip (newest left) with `+ neu` / `− verkauft` badges
* per day: **Neu im Bestand**, **Geändert**, **Nicht mehr da**, **Ganzer Bestand**
* price changes get a ▲ / ▼ delta badge, mileage and first-registration changes too
* filters: Alle / Neu / Verkauft / Geändert / **Auswertung** / **Tabelle**
* `#2026-12-01` permalink in the URL, ← → arrow keys to walk through days
* a language picker (DE/EN/RU/ES/FR, remembered) and the ◐ dark switch
* mini graphics everywhere: a price sparkline per car in the table, and in **Auswertung** the stock
  chart with arrival/departure bars, per-brand and per-price-class bar charts

### Reading a car's life

Every car gets its own little history across all snapshots:

* **eingestellt 03.06.2026 · 180 Tage** — the creation date mobile.de reports for the ad, so the age is
  real and not just our observation window; where the field is missing we fall back to
  **dabei seit TT.MM.** — the day we first saw it, and **N Snapshot-Tage** how often it appeared
* **danach weg (ab TT.MM.)** — shown on the last day it was listed, so you can see in advance what is
  about to leave
* **zuletzt gesehen TT.MM.** — on a car in the *Nicht mehr da* section
* **▲ 500 € seit 27.10.** — total price move since it appeared

### Auswertung

The business view. Everything is computed in the browser from the snapshots, nothing is invented:

* **key figures** — stock at the newest complete day with its list value and average price, how many
  cars were newly taken in, confirmed departures (per week), median time on the lot, the list value of
  everything that went away, how many price moves there were and in which direction, and the median
  age of today's stock
* **Bestandsentwicklung** — line chart of the stock per day with blue bars above the axis for arrivals
  and green bars below for departures; a yellow dot marks a day we only have page 1 of
* **Tagebuch** — every day with stock, `+`, `−`, `~`, total list value and whether it is complete
* **Marken** and **Preisklassen** — how many were seen, how many went away, average price, median time
  on the lot
* **Am längsten im Bestand** — the ten slowest movers, by true listing age
* **Standzeit** in every table is *Einstelldatum → weg*; only if an ad has no creation date it is the
  first→last sighting distance

**Departures are only counted as real when a complete snapshot proves they are gone** (see *Paging*
above): a car missing from a page-1-only archive day may simply have slipped onto page 2, so those stay
in the "weitere unsicher" note. *Standzeit*/"Alter" is the distance between first and last sighting, so
with gaps between snapshots it is a lower bound. Sale prices are unknown — everything is list price.

### Tabelle

A summary sheet of every car ever seen: Marke, Fahrzeug, EZ, km, price now, price when it appeared,
*first seen*, how many snapshot days, *last seen* and *weg seit* (`noch da` for cars still online).
Click a column header to sort; gray rows are gone cars. **CSV herunterladen** exports the same table
(`;`-separated, UTF-8 BOM, opens in Excel/LibreOffice).

### Hover, click and right-click (issue #1)

The table and the day view are interactive:

* **hover the car's name** → a preview of its first picture (original `mo-1600.jpg` quality, not a thumbnail)
* **hover the current price** → the complete price history of that car as a mini table
  (`TT.MM.JJJJ  6.700 €`, newest first) plus "von … bis …"; hovering a trend sparkline shows the same
* **hover a `+5` / `−3` badge** → which cars are behind the number; more than 12 are cut off with
  "… und 7 weitere"
* **click a row** → the detail panel: every structured field we have (Marke, Fahrzeug, Brutto/Netto + VAT,
  km, EZ, kW, Kraftstoff, Getriebe, Hubraum, Emission, Segment, Kategorie, Bilder, Schaden, first/last
  seen, price history, the day strip for that one car) and a colour marker. Ad *descriptions* are not in
  it — mobile.de answers `403` to `details.html` even with cookies and full browser headers, so there is
  nothing to show and no invented text
* **right-click a column header** (or use the ⏷ next to a filtered header) → panel to tick the values you
  want: only Opel + Fiat, only cars not older than 2015, … "Alle / Keine / Fertig" and a reset; the
  selection is remembered across reloads
* **click the small dot at the left of a row** → palette with six colours; a marked row keeps its colour
  stripe, the toolbar under the filters lists all marks for a quick jump and can clear them ("Markierungen
  zurücksetzen"). Colours and column filters live in `localStorage` (`mobile-de-marks`, `mobile-de-vfilt`),
  the language additionally in the cookie `mds-lang`
* **`noch da`** in the *weg seit* column is a link back to that car's current snapshot row
* the ◯ language picker follows maureranton.com: Deutsch, English, Русский, Español, Français — remembered,
  used everywhere including `<html lang>` and the exported CSV header

Pictures come from the local mirror under `images/` when present, otherwise straight from mobile.de's
CDN (see *Pictures* above).

### Month row

The chips above the day strip jump by month (`Oktober 2026 · 1 Tag`, …) — with 365 days the strip
gets long, the month row keeps it usable. The strip itself only shows the selected month.

`data.js` (generated by every run) holds the whole timeline as `window.MOBILE_DE`, so the page also
works from `file://` and from any dumb static host.

Deploy:

```bash
python3 -m http.server 8000        # preview at http://localhost:8000/timeline.html
# or just rsync these four files to any webspace / GitHub Pages:
#   timeline.html  data.js  snapshots/  README.md
```

## Known quirks

* **Soft hyphens (U+00AD)** are injected into the text (`Leipziger Str.31­­­­`). They are stripped;
  otherwise diffs get noisy. They are very likely a scrape watermark — do not put raw strings anywhere public.
* The vehicle list lives inside the RSC payload, so the extraction anchors on `"sellerId"`. If mobile.de
  changes that, the script exits with `2` and `no vehicles found` instead of writing an empty day.
* `robots.txt` disallows `/home/searchresults.html`, `/home/vip` and every URL with `?vc=`. This script
  only requests the dealer start page, which is allowed.
* **Never commit a dealer id.** Pass it as argument or set `MOBILE_DE_DEALER`; `data.js`, `snapshots/`
  and `images/` are gitignored anyway. That keeps the repository publishable — and the dirty work is a
  local file, not history.
* The CDN only serves `?rule=mo-640.jpg` (~44 KB) and `?rule=mo-1600.jpg` (~215 KB). Larger rules and
  a bare URI return 404/400, so `mo-1600` is "original" here.

## Paging — why a − badge can lie

The dealer page shows **20 vehicles per page**. Fetching only the start page therefore sees roughly
80 % of the stock, and a car that slips onto page 2 looks exactly like a car that was sold. Real
example from 2026-12-01: the dealer had **25** cars, start page 20; five of the cars the timeline had
already reported as *verkauft* were still online — just on page 2.

So `fetch_all()` walks `?pageNumber=2, 3, …` until the little `2/2` indicator says the last page is
reached, merges everything (deduped by ad id) and records `complete: true` in the snapshot. Only then
is a `−` really a sale.

Live days are complete from now on. **Days that came out of the Wayback Machine are not**: archive.org
never captured the parameterised URL, they keep page 1 only. Those days are marked `complete: false`,
and the frontend tags them `S1` („nur 1. Seite") and warns above the day that a `−` there may just
mean „moved to page 2". In the summary table such a „weg seit" carries a `?`.

Pictures on mobile.de vanish when the car is sold, so the timeline can end up with dead images.
Three ways to keep them — pick one, they are independent.

### 1. Local mirror (default recommendation)

```bash
python3 mobile-de-snapshot.py --mirror        # today's pictures → images/
python3 mobile-de-snapshot.py --mirror-all    # every archived day
```

Files land at `images/<a9>/<a93f…>.jpg`, never downloaded twice. As soon as `images/` is non-empty,
`data.js` gets `"local": true` and the frontend serves its own copies instead of hotlinking mobile.de.

~24 KB/day would grow to ~32 MB/year with pictures mirrored. `images/` is gitignored.

### 2. Your own archive.org item (needs your key)

`--ia` puts the pictures into *your* archive.org items using the S3-like API. **One item per month**,
named `mobile-de-photos-<YYYY-MM>` — deliberately neutral, nothing in the item metadata says whose cars
these are, so the copy can stay public even though the dealer id never enters this repository:

```bash
python3 mobile-de-snapshot.py --mirror --ia   # today only
python3 ia-seed.py                            # every archived day, oldest first
# → https://archive.org/details/mobile-de-photos-2026-12
```

`archive.json` remembers which picture already lives in which item, so nothing is uploaded twice and
a re-run only sends what appeared since. The frontend then uses those URLs whenever the local mirror
has no copy. Two things worth knowing if you write your own client: archive.org wants a real
`Content-Length` (a piped `--upload-file -` gets `411 Length Required`), and it wants `PUT`, not POST.

Keys are read from the environment or from `~/.config/internetarchive/ia.ini` — **never** from this repo:

```ini
[s3]
access = ...
secret = ...
```

`chmod 600` that file. Or `export IA_ACCESS_KEY=… IA_SECRET_KEY=…`. Get both at
<https://archive.org/account/s3.php>.

⚠️ An archive.org item is **public and permanent**. These photos belong to the dealer/photographer,
not to you — see the legal note below. Mirroring locally is the safe option; uploading is not.

### 3. Save Page Now (no key at all)

Any image URL can be handed to the Wayback crawler instead:

```bash
curl "https://web.archive.org/save/https://img.classistatic.de/api/v1/mo-prod/images/<id>?rule=mo-1600.jpg"
```

Rate-limited and anonymous captures are throttled; a logged-in cookie
(`pip install savepagenow`) gets you more. Nothing is kept locally, and you cannot choose how long it lives.

## Legal note

mobile.de's terms prohibit automated extraction, and German law protects databases (§ 87a UrhG).
Reading one page once a day for your own archive is one thing — **republishing their vehicle data or
their photos is another**. Keep `snapshots/`, `images/` and `data.js` private, or deploy the frontend
only where you are allowed to show the data. Keep your archive.org keys out of git: use
`~/.config/internetarchive/ia.ini` or environment variables.

## License

AGPLv3 — see [LICENSE](LICENSE). The network-use clause is deliberate: if you run the timeline on a
server, the people using it get the source of your modified version.
