#!/usr/bin/env python3
"""mobile-de snapshot — fetch a dealer page, extract dealer + vehicles, store daily snapshots.

No API key, no browser, no JavaScript execution. The cookie banner never runs because
we never render the page: everything is already in the server HTML.

Usage:
    python3 mobile-de-snapshot.py SOMEDEALER           # snapshot that dealer
    MOBILE_DE_DEALER=SOMEDEALER python3 mobile-de-snapshot.py
    python3 mobile-de-snapshot.py --dry-run            # fetch + print summary, write nothing

There is no built-in dealer id — pass one, or set MOBILE_DE_DEALER. Nothing about who you
archive ends up in the source, so the repository stays publishable.

SPDX-License-Identifier: AGPL-3.0-or-later

Output:
    snapshots/<YYYY-MM-DD>.json   one full snapshot per day
    snapshots/index.json          day list incl. diff summary
    data.js                       same timeline as JS (for the static frontend)
"""

import argparse
import datetime as dt
import json
import os
import re
import concurrent.futures as futures
import socket
import sys
import tempfile
import time
import shutil
import subprocess
import urllib.request

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

DEALER = os.environ.get("MOBILE_DE_DEALER", "")      # never hard-code a real one
BASE = "https://home.mobile.de/"
HERE = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(HERE, "snapshots")

SOFT_HYPHEN = "\u00ad"          # mobile.de sprinkles these into text (canary / watermark)


# ---------------------------------------------------------------- fetch
ACCEPT_HTML = ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8")


def decode(raw: bytes) -> str:
    """bytes -> str, transparently gunzipped (we ask for gzip now)."""
    if raw[:2] == b"\x1f\x8b":
        import gzip
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")


def proxy_setup():
    """Route urllib through a SOCKS proxy if ALL_PROXY/HTTPS_PROXY says so.

    Needed on IPv6-only machines (e.g. a GCP VM without external IPv4) where
    mobile.de's picture CDN and archive.org only exist on IPv4: run Cloudflare
    WARP in proxy mode and export ALL_PROXY=socks5://127.0.0.1:40000.
    Requires the pysocks module (Debian: python3-socks), ignored if missing.
    """
    spec = (os.environ.get("ALL_PROXY") or os.environ.get("all_proxy")
            or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "")
    if not spec.startswith("socks"):
        return False
    try:
        import socks                                        # noqa: PLC0415
    except ImportError:
        print("ALL_PROXY set but python pysocks is missing — going out directly",
              file=sys.stderr)
        return False
    rest = spec.split("://", 1)[-1].rstrip("/")
    host, _, port = rest.rpartition(":")
    socks.set_default_proxy(socks.SOCKS5, host, int(port or 1080))
    socket.socket = socks.socksocket
    return True


def http_get(url, headers=None, timeout=60, binary=False):
    """GET a URL — via curl if it exists, else urllib.

    curl matters: mobile.de sits behind Akamai, which answers 403
    "Zugriff verweigert" to HTTP/1.1 clients (python's urllib) while happily
    serving the same request over HTTP/2. curl also understands ALL_PROXY=socks5h://
    on its own, which is how an IPv6-only server reaches IPv4-only hosts.
    """
    head = dict({"User-Agent": UA}, **(headers or {}))
    if shutil.which("curl"):
        cmd = ["curl", "-sS", "--fail", "--compressed", "--location",
               "--max-time", str(timeout)]
        for k, v in head.items():
            cmd += ["-H", f"{k}: {v}"]
        cmd.append(url)
        p = subprocess.run(cmd, capture_output=True)   # noqa: S603
        if p.returncode == 0:
            return p.stdout
        raise OSError(f"curl {p.returncode}: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    req = urllib.request.Request(url, headers=head)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


HEADERS = {
    # Akamai also 403s when these are missing, even then over HTTP/2.
    "Accept": ACCEPT_HTML,
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "sec-ch-ua": '"Chromium";v="126", "Not-A.Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
}


def fetch(dealer):
    """One dealer page — kept for callers that want the raw HTML only."""
    url = BASE + dealer
    return url, decode(http_get(url, headers=HEADERS))


def page_numbers(html):
    """(current, total) from the little "1/2" page indicator, or (None, None)."""
    m = re.search(r'mobile-page-indicator">(\d+)\s*/\s*(\d+)<', html)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def fetch_all(dealer, max_pages=20):
    """Every page of the dealer's stock.

    The dealer page shows 20 vehicles per page — a car that slides onto page 2
    used to look "sold" in the timeline. So we walk ?pageNumber=2, 3, … until the
    indicator says we are on the last page (we tested it: page 3 exists and is
    empty on mobile.de, page 2 usually holds the remainder).

    Returns (url, [html, …], complete) — complete is False when we could not reach
    the last page, which is the normal case for Wayback copies (only the first
    page was ever archived).
    """
    url = BASE + dealer
    pages = [decode(http_get(url, headers=HEADERS))]
    _, total = page_numbers(pages[0])
    if total == 1:
        return url, pages, True
    for n in range(2, (total or max_pages) + 1):
        try:
            html = decode(http_get(f"{url}?pageNumber={n}", headers=HEADERS))
        except OSError as e:
            print(f"  page {n}: {e} — keeping {len(pages)} page(s)")
            return url, pages, False
        cur, tot = page_numbers(html)
        if '"sellerId"' not in html and cur is None:
            break
        pages.append(html)
        if cur and tot and cur >= tot:
            return url, pages, True
        if tot and tot > n:
            continue
        if tot is None:
            break
    return url, pages, bool(total and len(pages) >= total)


# ---------------------------------------------------------------- helpers
def clean(s):
    """Strip soft hyphens and collapse whitespace."""
    if not isinstance(s, str):
        return s
    return re.sub(r"\s+", " ", s.replace(SOFT_HYPHEN, "")).strip()


def deep_clean(obj):
    if isinstance(obj, dict):
        return {k: deep_clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [deep_clean(v) for v in obj]
    return clean(obj)


def extract_ld_json(page):
    """<script type="application/ld+json"> blocks -> list of dicts."""
    out = []
    for m in re.finditer(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
                         page, re.S | re.I):
        try:
            out.append(json.loads(m.group(1).strip()))
        except json.JSONDecodeError:
            pass
    return out


def extract_flight_text(page):
    """Concatenate every self.__next_f.push([n,"..."]) string into one RSC payload."""
    parts = []
    for idx, lit in re.findall(r'self\.__next_f\.push\(\[\s*(\d+)\s*,\s*("(?:[^"\\]|\\.)*")\s*\]\)',
                               page):
        try:
            parts.append((int(idx), json.loads(lit)))
        except json.JSONDecodeError:
            pass
    parts.sort(key=lambda kv: kv[0])
    return "\n".join(text for _, text in parts)


def balanced_object(text, start):
    """start = index of an opening '{'. Return dict or None."""
    depth, i, n = 0, start, len(text)
    in_str, esc = False, False
    while i < n:
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
        i += 1
    return None


def string_mask(text):
    """bytearray: 1 if that index sits inside a JSON string."""
    mask = bytearray(len(text))
    in_str, esc = False, False
    for i, ch in enumerate(text):
        if esc:
            esc = False
            mask[i] = 1
            continue
        if in_str:
            mask[i] = 1
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
                mask[i] = 1
    return mask


def enclosing_brace(text, pos, mask):
    """Index of the '{' that opens the object containing pos (walks backwards)."""
    depth, j = 0, pos - 1
    while j >= 0:
        if mask[j]:
            j -= 1
            continue
        ch = text[j]
        if ch == "}":
            depth += 1
        elif ch == "{":
            if depth == 0:
                return j
            depth -= 1
        j -= 1
    return -1


def extract_vehicles(flight):
    """Pull every vehicle object out of the RSC payload.

    Anchor: "sellerId":<digits>  ->  enclosing '{' (string-aware)  ->  balance forward.
    """
    mask = string_mask(flight)
    seen, out = set(), []
    for m in re.finditer(r'"sellerId"\s*:\s*\d+', flight):
        open_at = enclosing_brace(flight, m.start(), mask)
        if open_at == -1:
            continue
        obj = balanced_object(flight, open_at)
        if not isinstance(obj, dict):
            continue
        if "title" not in obj or "price" not in obj:
            continue
        vid = str(obj.get("id") or "")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        out.append(obj)
    return out


# ---------------------------------------------------------------- normalise
def num(v):
    """'113.783 km' -> 113783 ; '3.100 kg' -> 3100.0"""
    if v is None:
        return None
    m = re.search(r"[\d.,]+", str(v))
    if not m:
        return None
    s = m.group(0).replace(".", "").replace(",", ".")
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def norm_vehicle(v):
    price = v.get("price") or {}
    grs = price.get("grs") or {}
    net = price.get("nt") or {}
    attr = v.get("attr") or {}
    imgs = v.get("images") if isinstance(v.get("images"), list) else []
    photos = []
    for im in imgs:
        uri = im.get("uri") if isinstance(im, dict) else None
        if not uri:
            continue
        # store the short id only — the host and rule are added by the frontend
        pid = uri.split("/images/")[-1]
        if pid not in photos:
            photos.append(pid)
    return {
        "photos": photos,
        "id": str(v.get("id") or ""),
        # epoch seconds as sent by mobile.de: the day the ad was put online.
        # Not "modified"/"renewed" — the dealer re-publishes his whole stock in
        # one batch, so those two move together and say nothing about one car.
        "created": num(v.get("created")),
        "title": clean(v.get("title")),
        "price_eur": grs.get("amount"),
        "price": clean(grs.get("localized")),
        "net_eur": net.get("amount"),
        "vat_percent": price.get("vat"),
        "segment": v.get("segment"),
        "category": v.get("category"),
        "mileage_km": num(attr.get("ml")),
        "first_reg": clean(attr.get("fr")),
        "power": clean(attr.get("pw")),
        "fuel": clean(attr.get("ft")),
        "transmission": clean(attr.get("tr")),
        "emission": clean(attr.get("emc")),
        "displacement": clean(attr.get("cc")),
        "images": len(photos) or v.get("numImages"),
        "has_damage": bool(v.get("hasDamage")),
        "is_new": bool(v.get("isNew")),
    }


def norm_dealer(ld):
    d = next((x for x in ld if x.get("@type") == "AutoDealer"), ld[0] if ld else {})
    addr = d.get("address") or {}
    geo = d.get("geo") or {}
    rating = d.get("aggregateRating") or {}
    return {
        "name": clean(d.get("name")),
        "street": clean(addr.get("streetAddress")),
        "city": clean(addr.get("addressLocality")),
        "postal": clean(addr.get("postalCode")),
        "country": addr.get("addressCountry"),
        "phone": clean(d.get("telephone")),
        "lat": geo.get("latitude"),
        "lon": geo.get("longitude"),
        "rating": rating.get("ratingValue"),
        "reviews": rating.get("reviewCount"),
        "url": d.get("url"),
    }


# ---------------------------------------------------------------- diff
def diff_days(prev, cur):
    """prev/cur = {id: vehicle}. -> summary + lists."""
    p = prev or {}
    added = [cur[i] for i in cur if i not in p]
    removed = [p[i] for i in p if i not in cur]
    changes = []
    for i, c in cur.items():
        if i not in p:
            continue
        o = p[i]
        for field, label in (("price_eur", "price"), ("mileage_km", "mileage"),
                             ("first_reg", "reg"), ("category", "category")):
            if o.get(field) != c.get(field):
                changes.append({
                    "id": i, "title": c.get("title"), "field": label,
                    "from": o.get(field), "to": c.get(field),
                })
    return {"added": added, "removed": removed, "changes": changes}


# ---------------------------------------------------------------- io
def load_snapshots():
    days = {}
    if not os.path.isdir(SNAP_DIR):
        return days
    for fn in sorted(os.listdir(SNAP_DIR)):
        if not fn.endswith(".json") or fn == "index.json":
            continue
        try:
            with open(os.path.join(SNAP_DIR, fn)) as f:
                days[fn[:-5]] = json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return days


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=False)
    os.replace(tmp, path)


def load_map(path):
    """Read a small json dict, tolerate it being missing or broken."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            obj = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    return obj if isinstance(obj, dict) else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dealer", nargs="?", default=DEALER)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--backfill", type=int, metavar="N",
                    help="seed the last N archived days from the Wayback Machine")
    ap.add_argument("--rebuild", action="store_true",
                    help="only regenerate index.json + data.js from existing snapshots")
    ap.add_argument("--mirror", action="store_true",
                    help="download today's pictures into images/ (local archive)")
    ap.add_argument("--mirror-all", action="store_true",
                    help="download pictures of every archived day")
    ap.add_argument("--small", action="store_true",
                    help="with --mirror: store the 640 px thumbnail instead of the original")
    ap.add_argument("--force", action="store_true",
                    help="with --mirror: re-download pictures that already exist")
    ap.add_argument("--ia", action="store_true",
                    help="upload today's pictures to archive.org as one item")
    ap.add_argument("--wayback", action="store_true",
                    help="ask the Wayback Machine to capture every picture we know")
    args = ap.parse_args()

    proxy_setup()

    if args.rebuild:
        print(f"rebuilt {rebuild()} days")
        return 0
    if not args.dealer:
        print("no dealer given: pass one as argument or set MOBILE_DE_DEALER", file=sys.stderr)
        return 2
    size = "small" if args.small else "big"
    if args.mirror_all:
        days = load_snapshots()
        got, wanted = mirror([days[d] for d in sorted(days)], size=size, force=args.force)
        print(f"mirrored {got} pictures ({len(wanted)} distinct) -> images/")
        rebuild()
        return 0
    if args.backfill:
        print(f"backfilling up to {args.backfill} days from web.archive.org …")
        backfill(args.dealer, args.backfill)
        return 0

    url, pages, complete = fetch_all(args.dealer)
    ld = [deep_clean(x) for x in extract_ld_json(pages[0])]
    dealer = norm_dealer(ld)
    by_id = {}
    for i, page in enumerate(pages, 1):
        for v in extract_vehicles(extract_flight_text(page)):
            nv = norm_vehicle(deep_clean(v))
            nv.setdefault("_page", i)
            by_id.setdefault(nv["id"], nv)
    vehicles = sorted(by_id.values(), key=lambda v: -(v.get("price_eur") or 0))
    print(f"  {len(pages)} page(s), {len(vehicles)} vehicles"
          + ("" if complete else "  (unvollständig)"))
    if not vehicles:
        print("no vehicles found — selectors likely changed", file=sys.stderr)
        return 2

    today = dt.date.today().isoformat()
    snap = {
        "date": today,
        "fetched_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": url,
        "dealer": dealer,
        "count": len(vehicles),
        "pages": len(pages),
        "complete": complete,      # False = we only saw part of the stock
        "vehicles": vehicles,
    }

    if args.dry_run:
        print(json.dumps({k: snap[k] for k in
                          ("date", "source", "count", "dealer")}, ensure_ascii=False, indent=1))
        for v in vehicles[:5]:
            print(f"  {v['id']}  {v.get('price')!s:>10}  {v.get('mileage_km')!s:>8} km  {v['title'][:50]}")
        return 0

    if not snap["vehicles"]:
        return 2
    days = load_snapshots()
    prev_ids = {}
    earlier = [d for d in days if d < today]
    if earlier:
        last = days[max(earlier)]
        prev_ids = {v["id"]: v for v in last.get("vehicles", [])}
    d = diff_days(prev_ids, {v["id"]: v for v in vehicles})

    os.makedirs(SNAP_DIR, exist_ok=True)
    write_json(os.path.join(SNAP_DIR, f"{today}.json"), snap)

    if args.mirror:
        got, wanted = mirror([snap], size=size, force=args.force)
        print(f"mirrored {got} pictures ({len(wanted)} distinct) -> images/")
    if args.wayback:
        saved, total, _ = wayback_save([snap], size=size)
        print(f"wayback: {saved} new captures for {total} pictures")
    rebuild()

    rc = 0
    if args.ia:
        rc = ia_upload(args.dealer, today, [snap])

    print(f"{today}: {len(vehicles)} vehicles | +{len(d['added'])} "
          f"-{len(d['removed'])} ~{len(d['changes'])} changes")
    return rc


def replay_url(src):
    """web/<ts>id_/<url> (raw capture) -> web/<ts>/<url> (human replay page)."""
    return src.replace("id_/", "/")


# ---------------------------------------------------------------- timeline
def rebuild():
    """Rewrite snapshots/index.json + data.js from every snapshot on disk."""
    days = load_snapshots()
    index = []
    previous = {}
    for date in sorted(days):
        cur = {v["id"]: v for v in days[date].get("vehicles", [])}
        dd = diff_days(previous, cur)
        index.append({
            "date": date,
            "file": f"snapshots/{date}.json",
            "count": days[date].get("count", 0),
            "added": len(dd["added"]),
            "removed": len(dd["removed"]),
            "changes": len(dd["changes"]),
            "source": replay_url(days[date].get("source", "")),
            "wayback": bool(days[date].get("wayback")),
            # a Wayback copy only ever holds page 1 — its +/− is not trustworthy
            "complete": bool(days[date].get("complete",
                                            not days[date].get("wayback"))),
            "pages": days[date].get("pages", 1),
        })
        previous = cur
    dealer = {}
    if days:
        dealer = days[max(days)].get("dealer", {})
    write_json(os.path.join(SNAP_DIR, "index.json"), {
        "dealer": dealer,
        "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "days": index,
    })
    wb = load_map(WM_MAP)          # picture id -> wayback timestamp
    ia = load_map(IA_MAP)          # picture id -> archive.org item
    out = {}
    for date, snap in days.items():
        s = dict(snap)
        s["complete"] = bool(snap.get("complete", not snap.get("wayback")))
        s["pages"] = snap.get("pages", 1)
        out[date] = s
    with open(os.path.join(HERE, "data.js"), "w") as f:
        f.write("window.MOBILE_DE = ")
        json.dump({"dealer": dealer, "days": out, "index": index,
                   "wb": wb, "ia": ia, "local": has_local_images()}, f,
                  ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    return len(index)


# ---------------------------------------------------------------- pictures
IMG_HOST = "https://img.classistatic.de/api/v1/mo-prod/images/"
IMG_DIR = os.path.join(HERE, "images")
RULES = {"small": "mo-640.jpg", "big": "mo-1600.jpg"}
IA_INI = os.path.expanduser("~/.config/internetarchive/ia.ini")
IA_MAP = os.path.join(HERE, "archive.json")   # pid -> archive.org item holding it


def photo_url(pid, size="small"):
    return IMG_HOST + pid + "?rule=" + RULES[size]


def has_local_images():
    return os.path.isdir(IMG_DIR) and bool(os.listdir(IMG_DIR))


def mirror(snaps, size="big", pause=0.2, force=False):
    """Download every picture of the given snapshot(s) into images/<pid>.jpg.

    Default size is the *original* quality the CDN serves (mo-1600.jpg, ~215 KB).
    A file is only re-downloaded if missing, empty, too small (an old 640
    thumbnail) or if force is set.

    Keeps the timeline alive even after the car is sold and the image is gone
    from mobile.de's CDN.
    """
    import time
    import urllib.error
    os.makedirs(IMG_DIR, exist_ok=True)
    wanted = []
    for s in snaps:
        for v in s.get("vehicles", []):
            wanted += v.get("photos") or []
    wanted = sorted(set(wanted))
    min_bytes = 120_000 if size == "big" else 20_000     # spot an old small copy
    got = 0
    for pid in wanted:
        dest = os.path.join(IMG_DIR, *pid.split("/")) + ".jpg"
        if not force and os.path.exists(dest) and os.path.getsize(dest) >= min_bytes:
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            blob = http_get(photo_url(pid, size), timeout=60)
        except OSError as e:
            print(f"  image failed: {pid} ({e})")
            continue
        with open(dest, "wb") as f:
            f.write(blob)
        got += 1
        time.sleep(pause)
    return got, wanted


def ia_keys():
    """Read the S3 pair from the environment or the internetarchive ini file.

    Never put these in the repository. Preferred source is
    ~/.config/internetarchive/ia.ini :

        [s3]
        access = ...
        secret = ...
    """
    access = os.environ.get("IA_ACCESS_KEY")
    secret = os.environ.get("IA_SECRET_KEY")
    if access and secret:
        return access, secret
    if os.path.exists(IA_INI):
        with open(IA_INI) as f:
            section = None
            for line in f:
                line = line.strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                elif "=" in line and section == "s3":
                    k, v = (p.strip() for p in line.split("=", 1))
                    if k == "access":
                        access = v
                    elif k == "secret":
                        secret = v
    return access, secret


def local_path(pid):
    """Path of the mirrored copy (images/<aa>/<id>.jpg) if it exists."""
    p = os.path.join(IMG_DIR, *pid.split("/")) + ".jpg"
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


def ia_upload(dealer, date, snaps, collection="opensource"):
    """Put the pictures into archive.org (S3-like API), newest ones only.

    One item per month, neutral name `mobile-de-photos-<YYYY-MM>`: nothing in the
    item metadata says whose cars these are, so the archive copy can stay public
    even though the dealer id never enters this repository. Every picture is
    uploaded once — `archive.json` remembers which item holds it.

    Needs ~/.config/internetarchive/ia.ini (or IA_ACCESS_KEY / IA_SECRET_KEY).
    Uploading dealer photos publicly is your call — see README, section Legal.
    """
    access, secret = ia_keys()
    if not (access and secret):
        print("no archive.org keys found — see README (section 'Pictures → archive.org')",
              file=sys.stderr)
        return 2
    identifier = f"mobile-de-photos-{date[:7]}"
    done = load_map(IA_MAP)                      # pid -> item that already has it
    work, seen = [], set()
    for s in snaps:
        for v in s.get("vehicles", []):
            for pid in v.get("photos") or []:
                if pid in done or pid in seen:
                    continue
                seen.add(pid)
                work.append(pid)

    def one(pid):
        """Mirror copy if we have it, else download once — then PUT it there."""
        src = photo_url(pid, "big")
        key = pid.split("/")[-1] + ".jpg"
        tmp = local_path(pid)
        temp = False
        if not tmp:
            try:
                blob = http_get(src, timeout=120)
            except OSError as e:
                return pid, f"download failed: {key} ({e})"
            tmp = os.path.join(tempfile.gettempdir(), key)
            with open(tmp, "wb") as fh:
                fh.write(blob)
            temp = True
        # 411 Length Required: they insist on a real Content-Length, so never
        # PUT from a pipe.
        put = ["curl", "--location-trusted", "--silent", "--show-error", "--fail",
               "--max-time", "300", "-X", "PUT", "--upload-file", tmp,
               "-H", f"Authorization: LOW {access}:{secret}",
               "-H", "x-archive-auto-make-bucket:1",
               "-H", "x-archive-queue-derive:0",
               "-H", f"x-archive-meta-collection:{collection}",
               "-H", f"x-archive-meta-title:mobile.de dealer pictures {date[:7]}",
               "-H", "x-archive-meta-mediatype:image",
               "-H", f"x-archive-meta-date:{date}",
               "-H", "x-archive-meta-subject:mobile.de",
               f"https://s3.us.archive.org/{identifier}/{key}"]
        # 429/503 are normal there — too many writes at once — so back off and
        # try again instead of losing the picture for good.
        for attempt in range(4):
            p = subprocess.run(put, capture_output=True)             # noqa: S603
            if p.returncode == 0:
                break
            if attempt < 3:
                time.sleep(5 * 3 ** attempt)
        if temp:
            os.unlink(tmp)
        if p.returncode != 0:
            return pid, f"upload failed: {key} {p.stderr.decode().strip()[:120]}"
        return pid, None

    uploaded = failed = 0
    # uploads are pure waiting, so a handful of threads is all it takes to fill
    # the pipe — sequential PUTs managed ~5 pictures a minute.
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        for pid, err in pool.map(one, work):
            if err:
                failed += 1
                print(f"  {err}")
            else:
                uploaded += 1
                done[pid] = identifier
                write_json(IA_MAP, done)

    print(f"archive.org item https://archive.org/details/{identifier}: "
          f"{uploaded} new pictures, {failed} failed")
    return 0 if not failed else 1


# ---------------------------------------------------------------- save to wayback
SPN = "https://web.archive.org/save/"
WM_MAP = os.path.join(HERE, "wayback.json")
COOKIE_FILE = os.environ.get(
    "IA_COOKIE_FILE", os.path.expanduser("~/.config/internetarchive/cookies.txt"))


def load_cookies():
    """Cookie string for Save Page Now, or None.

    Save Page Now refuses anonymous saves ("You need to be logged in"), so it needs
    the two logged-in cookies of an archive.org account. Put them in
    ~/.config/internetarchive/cookies.txt (0600) either as a ready Cookie header line

        logged-in-user=...; logged-in-sig=...

    or as a Netscape cookie jar (exported from the browser). Nothing here ever has to
    know your password.
    """
    if not os.path.exists(COOKIE_FILE):
        return None
    txt = open(COOKIE_FILE).read().strip()
    if not txt:
        return None
    if "logged-in-user" in txt:                      # ready-made header value
        return "; ".join(l.split(";")[0].strip() for l in txt.splitlines() if l.strip())
    pairs = []
    for line in txt.splitlines():                    # netscape jar
        if line.startswith("#") or line.count("\t") < 6:
            continue
        fields = line.split("\t")
        if fields[5].startswith(("logged-in-user", "logged-in-sig")):
            pairs.append(f"{fields[5]}={fields[6]}")
    return "; ".join(pairs) or None


def spn_post(url, cookies):
    req = urllib.request.Request(SPN + url, method="POST",
                                 headers={"User-Agent": UA,
                                          "Accept": "application/json",
                                          **({"Cookie": cookies} if cookies else {})})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def spn_status(job_id, cookies):
    req = urllib.request.Request(f"{SPN}status/{job_id}",
                                 headers={"User-Agent": UA,
                                          **({"Cookie": cookies} if cookies else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def wayback(pid, pause=4.0, size="big"):
    """Ask Wayback to capture one picture. Returns its timestamp or None."""
    import time
    cookies = load_cookies()
    if not cookies:
        print("no archive.org cookies -> cannot use Save Page Now", file=sys.stderr)
        return None
    url = photo_url(pid, size)
    try:
        job = spn_post(url, cookies)
    except Exception as e:                                  # noqa: BLE001
        print(f"  {pid}: save failed ({e})")
        return None
    job_id = job.get("job_id")
    if not job_id:
        print(f"  {pid}: {job.get('message', job)}")
        return None
    for _ in range(30):                                     # wait for the crawler
        time.sleep(pause)
        try:
            st = spn_status(job_id, cookies)
        except Exception:                                   # noqa: BLE001
            continue
        if st.get("status") == "success":
            return st.get("timestamp")
        if st.get("status") in ("error", "failure"):
            print(f"  {pid}: {st.get('status')} {st.get('message', '')}")
            return None
    return None


def wayback_save(snaps, size="big", pause=4.0):
    """Capture every picture in the Wayback Machine and remember the timestamps."""
    wm = {}
    if os.path.exists(WM_MAP):
        try:
            wm = json.load(open(WM_MAP))
        except json.JSONDecodeError:
            wm = {}
    wanted = set()
    for s in snaps:
        for v in s.get("vehicles", []):
            wanted.update(v.get("photos") or [])
    saved = 0
    for pid in sorted(wanted):
        if wm.get(pid):
            continue
        ts = wayback(pid, pause=pause, size=size)
        if ts:
            wm[pid] = ts
            saved += 1
            write_json(WM_MAP, wm)
            print(f"  {pid}: https://web.archive.org/web/{ts}/{photo_url(pid, size)}")
    write_json(WM_MAP, wm)
    return saved, len(wanted), wm


CDX = "https://web.archive.org/cdx/search/cdx"


def cdx_list(dealer, limit):
    url = (f"{CDX}?url=home.mobile.de/{dealer}&output=json&filter=statuscode:200"
           f"&collapse=timestamp:8&fl=timestamp,original&limit=-{limit}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        rows = json.load(r)
    return [(ts, orig) for ts, orig in rows[1:]]


def backfill(dealer, limit, pause=1.5):
    """Seed history from the Wayback Machine — real past days, same parser."""
    import time
    os.makedirs(SNAP_DIR, exist_ok=True)
    rows = cdx_list(dealer, limit)
    written = 0
    for ts, orig in rows:
        date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
        path = os.path.join(SNAP_DIR, f"{date}.json")
        if os.path.exists(path):
            continue
        src = f"https://web.archive.org/web/{ts}id_/{orig}"
        try:
            req = urllib.request.Request(src, headers={"User-Agent": UA,
                                                       "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=90) as r:
                blob = r.read()
            if blob[:2] == b"\x1f\x8b":                 # wayback often ignores identity
                import gzip
                blob = gzip.decompress(blob)
            page = blob.decode("utf-8", "replace")
        except Exception as e:                                  # noqa: BLE001
            print(f"  {date}: skip ({e})")
            time.sleep(pause)
            continue
        dealer_meta = norm_dealer([deep_clean(x) for x in extract_ld_json(page)])
        raw = extract_vehicles(extract_flight_text(page))
        if not raw:
            print(f"  {date}: old page layout, no vehicles")
            time.sleep(pause)
            continue
        snap = {
            "date": date,
            "fetched_at": None,
            "source": src,
            "wayback": True,
            "dealer": dealer_meta,
            "count": len(raw),
            "pages": 1,
            # only the first of the dealer's 20-per-page pages was archived,
            # so +/− of such a day can also mean "moved to page 2"
            "complete": False,
            "vehicles": sorted((norm_vehicle(deep_clean(v)) for v in raw),
                               key=lambda v: -(v.get("price_eur") or 0)),
        }
        write_json(path, snap)
        written += 1
        print(f"  {date}: {snap['count']} vehicles")
        time.sleep(pause)
    rebuild()
    return written


if __name__ == "__main__":
    sys.exit(main())
