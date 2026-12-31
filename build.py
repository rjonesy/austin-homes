#!/usr/bin/env python3
"""Regenerate the Austin homes static site.

Reads listings_snapshot.json, full-resolution photo galleries (/workspace/full_photos),
custom ratings (/workspace/home_ratings.json), and Travis CAD tax data (/workspace/tax_data.json).
Driving distances to school campuses are cached in /workspace/school_drive.json; each build
routes only uncached home/campus pairs.
Re-encodes hosted copies at original pixel dimensions using WebP quality=80 (never larger than
original), generates opaque iPhone home screen icons + manifest + runtime photo service worker,
and writes index.html and data.json into --out (overflowing to --photo-repo if needed).

Usage:
  python3 build.py
  python3 build.py --snapshot /workspace/listings_snapshot.json --photos /workspace/full_photos --out /workspace/austin-homes-site
"""
import argparse
import concurrent.futures
import html
import json
import os
import shutil
import sys
from datetime import date

from PIL import Image, ImageDraw, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def pretty_date(iso):
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        return f"{MONTHS[m - 1]} {d}, {y}"
    except Exception:
        return iso


def acres_text(a):
    if a in (None, ""):
        return None
    try:
        from decimal import Decimal
        value = Decimal(str(a).strip())
        if not value.is_finite():
            return str(a)
        return format(value, "f")
    except Exception:
        return str(a)


def generate_icons(out):
    """Generate clean, original, opaque app icons (180, 192, 512) with 4x supersampling."""
    S = 1024
    im = Image.new("RGB", (S, S), (30, 41, 59))  # deep slate #1E293B (opaque)
    draw = ImageDraw.Draw(im)

    # Subtle warm architectural arch / card backdrop
    pad = 136
    draw.rounded_rectangle([pad, pad, S - pad, S - pad], radius=140, fill=(38, 52, 74))

    # Minimalist crisp white house body
    bx1, by1, bx2, by2 = 272, 470, 752, 788
    draw.rounded_rectangle([bx1, by1, bx2, by2], radius=24, fill=(255, 255, 255))

    # Clean gable roof in warm terracotta #D95B43
    roof = [(204, 496), (512, 232), (820, 496), (766, 548), (512, 330), (258, 548)]
    draw.polygon(roof, fill=(217, 91, 67))
    # Fill triangle under roof so house connects cleanly
    draw.polygon([(272, 490), (512, 314), (752, 490)], fill=(255, 255, 255))

    # Warm doorway + subtle architectural window
    draw.rounded_rectangle([452, 580, 572, 788], radius=18, fill=(30, 41, 59))
    draw.rounded_rectangle([320, 540, 408, 628], radius=14, fill=(217, 91, 67))
    draw.rounded_rectangle([616, 540, 704, 628], radius=14, fill=(217, 91, 67))

    for fname, sz in [("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512)]:
        resized = im.resize((sz, sz), Image.LANCZOS)
        resized.save(os.path.join(out, fname), "PNG", optimize=True)


def write_manifest_and_sw(out):
    manifest = {
        "name": "Austin Homes",
        "short_name": "Austin Homes",
        "start_url": "/austin-homes/",
        "scope": "/austin-homes/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#ffffff",
        "icons": [
            {"src": "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        ],
    }
    with open(os.path.join(out, "manifest.webmanifest"), "w") as f:
        json.dump(manifest, f, indent=2)

    sw_js = r"""const PHOTO_CACHE = 'austin-homes-photos-v1';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== PHOTO_CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  // Only runtime-cache full-res listing photos; NEVER cache HTML or data.json so refreshes stay live
  if (url.pathname.includes('/photos/') && /\.(webp|jpe?g|png)$/i.test(url.pathname)) {
    e.respondWith(
      caches.open(PHOTO_CACHE).then(cache =>
        cache.match(req).then(hit => hit || fetch(req).then(res => {
          if (res && res.ok) cache.put(req, res.clone());
          return res;
        }))
      )
    );
  }
});
"""
    with open(os.path.join(out, "sw.js"), "w") as f:
        f.write(sw_js)


def encode_photo(task):
    """Re-encode one photo to WebP quality=80 at original pixel dimensions (never larger than original)."""
    src, dst_dir, base_name, quality = task
    orig_sz = os.path.getsize(src)
    ext = os.path.splitext(src)[1].lower()
    webp_dst = os.path.join(dst_dir, base_name + ".webp")
    orig_dst = os.path.join(dst_dir, base_name + (".jpg" if ext == ".jpeg" else ext))

    src_mtime = os.path.getmtime(src)
    for cand in (webp_dst, orig_dst):
        if os.path.exists(cand) and os.path.getsize(cand) > 500 and os.path.getmtime(cand) >= src_mtime:
            return os.path.basename(cand), orig_sz, os.path.getsize(cand)

    im = Image.open(src)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode == "P":
            im = im.convert("RGBA")
        bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")

    tmp = webp_dst + ".tmp"
    im.save(tmp, "WEBP", quality=quality, method=4)
    new_sz = os.path.getsize(tmp)
    if ext in (".jpg", ".jpeg", ".webp") and new_sz >= orig_sz:
        os.remove(tmp)
        shutil.copy2(src, orig_dst)
        return os.path.basename(orig_dst), orig_sz, orig_sz
    os.replace(tmp, webp_dst)
    if orig_dst != webp_dst and os.path.exists(orig_dst):
        os.remove(orig_dst)
    return os.path.basename(webp_dst), orig_sz, new_sz


def collect_source_photos(photos_dir, hid):
    hdir = os.path.join(photos_dir, hid)
    if os.path.isdir(hdir):
        files = sorted(
            os.path.join(hdir, f) for f in os.listdir(hdir)
            if not f.startswith(".") and os.path.splitext(f)[1].lower() in (".jpg", ".jpeg", ".png", ".webp")
        )
        if files:
            return files
    # Fallback to flat single photo
    key = hid.split("-", 1)[1] if "-" in hid else hid
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        p = os.path.join(photos_dir, key + ext)
        if os.path.exists(p):
            return [p]
    return []


def load_values(values_path, snapshot):
    """Load comps valuations; estimate any home that does not have one yet."""
    sys.path.insert(0, "/workspace")
    try:
        import value_homes
    except Exception:
        value_homes = None
    doc = json.load(open(values_path)) if values_path and os.path.exists(values_path) else {"homes": {}}
    snap = json.load(open(snapshot))
    missing = [h["id"] for h in snap["homes"] if h["id"] not in doc.get("homes", {})]
    if missing and value_homes is not None and values_path == "/workspace/home_values.json":
        argv = sys.argv
        sys.argv = ["value_homes.py", "--snapshot", snapshot]
        try:
            value_homes.main()
        finally:
            sys.argv = argv
        doc = json.load(open(values_path))
    return doc


def strip_private_tokens(value):
    """Remove access tokens from URLs before writing the public site."""
    import re
    from urllib.parse import urlsplit, urlunsplit

    if isinstance(value, dict):
        return {k: strip_private_tokens(v) for k, v in value.items()}
    if isinstance(value, list):
        return [strip_private_tokens(v) for v in value]
    if isinstance(value, str) and re.search(r"token(?:=|%3d)", value, re.I):
        if re.match(r"^https?://", value):
            parts = urlsplit(value)
            query = [q for q in parts.query.split("&") if q and not re.match(r"(?:access_)?token(?:=|%3d)", q, re.I)]
            value = urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(query), parts.fragment))
        value = re.sub(r"(?:[?&])?token(?:=|%3d)[^&#\s\"']*", "", value, flags=re.I)
    return value


FIRST_SEEN_PATH = "/workspace/first_seen.json"
BASELINE_SNAPSHOT = "/workspace/listings_snapshot.2026-12-28.bak.json"
DEFAULT_PHOTO_REPO = "/workspace/austin-homes-photos-1=https://rjonesy.github.io/austin-homes-photos-1/"


def home_key(h):
    """Match the frontend homeKey() used for hidden homes."""
    import re
    text = str(h.get("address") or "") + "|" + str(h.get("zip") or "")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def track_first_seen(homes, out):
    """Persist when each home first appeared; the original 50 homes are the baseline."""
    initial = not os.path.exists(FIRST_SEEN_PATH)
    changed = initial
    if not initial:
        with open(FIRST_SEEN_PATH) as f:
            seen = json.load(f)
    else:
        seen = {}
        if os.path.exists(BASELINE_SNAPSHOT):
            with open(BASELINE_SNAPSHOT) as f:
                base = json.load(f)
            for h in base["homes"]:
                seen[home_key(h)] = {"firstSeen": base.get("asOf") or "2026-12-28", "baseline": True}
        # Recover tracking from the previous site build if the workspace file is missing.
        previous_path = os.path.join(out, "data.json")
        if os.path.exists(previous_path):
            with open(previous_path) as f:
                previous = json.load(f)
            for h in previous.get("homes", []):
                k = home_key(h)
                if h.get("firstSeen") and k not in seen:
                    seen[k] = {"firstSeen": h["firstSeen"], "baseline": not h.get("isNew", False)}
        if not seen:
            raise RuntimeError("Cannot initialize first-seen tracking without baseline listings")

    for h in homes:
        k = home_key(h)
        if k not in seen:
            seen[k] = {"firstSeen": date.today().isoformat(), "baseline": False}
            changed = True
        h["firstSeen"] = seen[k]["firstSeen"]
        h["isNew"] = not seen[k].get("baseline", False)

    if changed:
        tmp = FIRST_SEEN_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(seen, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, FIRST_SEEN_PATH)


REMODEL_PATH = "/workspace/remodel_years.json"
RENDERINGS_PATH = "/workspace/renderings.json"


def detect_remodel_year(h):
    """Extract an explicitly dated remodel, avoiding years that describe original construction."""
    import re
    current = date.today().year
    years = []
    for field in ("remodelYear", "yearRenovated", "renovatedYear", "renovationYear"):
        try:
            y = int(h.get(field))
            if 1900 <= y <= current:
                years.append(y)
        except (TypeError, ValueError):
            pass

    year = r"((?:19|20)\d{2})"
    verb = r"(?:renovated|remodeled|remodelled|restored|refurbished|reimagined|reconstructed|modernized)"
    noun = r"(?:renovation|remodel|remodelling|remodeling|restoration|refurbishment)"
    patterns = [
        rf"\b{verb}\s+{year}\b(?!\s+(?:[a-z-]+\s+)?(?:home|house|residence|estate|property|contemporary|mansion|villa|build|construction)\b)",
        rf"\b{verb}\s+(?:in|during|throughout|back in)\s+(?:(?:early|late|spring|summer|fall|winter)\s+)?{year}\b",
        rf"\b{year}\s+(?:(?:full|complete|whole[- ]home|whole[- ]house|gut|major|extensive|comprehensive|top[- ]to[- ]bottom|luxury|interior|total)\s+)*{noun}\b",
        rf"\b{noun}\b(?:\s+(?:was|were|is|completed|finished|done|in|during|of|and|&|addition|expansion|extensive)){{0,6}}\s+{year}\b",
        rf"\b{noun}\s*\(\s*{year}\s*\)",
        rf"\bin\s+{year}\s*,?\s+(?:the\s+)?(?:home|house|property|residence|estate)\s+was\s+(?:(?:fully|completely|extensively|thoroughly|beautifully)\s+)?{verb}\b",
    ]
    texts = [str(h.get("desc") or ""), str(h.get("yearBuiltDesc") or "")]
    for t in texts:
        for pattern in patterns:
            for m in re.finditer(pattern, t, re.I):
                y = int(m.group(1))
                tail = t[m.end():m.end() + 40].lower()
                if re.match(r"\s+(?:[a-z-]+\s+)?(?:home|house|residence|estate|property|contemporary|mansion|villa)\b", tail) and not re.search(r"\b(?:in|during|throughout)\s*$", t[m.start():m.start(1)].lower()):
                    continue
                if not 1900 <= y <= current:
                    continue
                before = t[max(0, m.start() - 25):m.start()].lower()
                after = t[m.end():m.end() + 30].lower()
                if re.search(r"\b(?:not|never|will be|to be|planned|needs?)\s*$", before):
                    continue
                # "2016 renovation" is valid; avoid treating a later award as a renovation.
                if re.match(r"\s+(?:award|listing|price)", after):
                    continue
                try:
                    built = int(h.get("year"))
                except (TypeError, ValueError):
                    built = None
                if built and y < built:
                    continue
                years.append(y)
    return max(years) if years else None


def track_remodels(homes):
    saved = {}
    if os.path.exists(REMODEL_PATH):
        with open(REMODEL_PATH) as f:
            saved = json.load(f)
    changed = False
    for h in homes:
        k = home_key(h)
        detected = detect_remodel_year(h)
        previous = saved.get(k) or {}
        prior = previous.get("remodelYear") if isinstance(previous, dict) else previous
        chosen = detected or prior
        if detected and prior:
            chosen = max(int(detected), int(prior))
        if detected and chosen != prior:
            saved[k] = {"address": h.get("address"), "remodelYear": chosen, "source": "listing description"}
            changed = True
        h["remodelYear"] = chosen or None
    if changed:
        tmp = REMODEL_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(saved, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, REMODEL_PATH)


def attach_renderings(homes):
    saved = {}
    if os.path.exists(RENDERINGS_PATH):
        with open(RENDERINGS_PATH) as f:
            saved = json.load(f)
    for h in homes:
        records = saved.get(h["id"]) or {}
        flags = []
        for i, url in enumerate(h.get("photos") or []):
            filename = url.rsplit("/", 1)[-1]
            stem = os.path.splitext(filename)[0]
            flag = records.get(stem, records.get(filename, False))
            if isinstance(flag, dict):
                flag = flag.get("rendering", False)
            flags.append(bool(flag))
        h["renderings"] = flags


LISTING_DATES_PATH = "/workspace/listing_dates.json"
MLS_EVIDENCE_PATH = "/workspace/mls_evidence.json"


def track_listing_dates(homes, originals, snap, out):
    """Fill days on market from saved listing evidence and advance it with time."""
    import re
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from bs4 import BeautifulSoup

    tz = ZoneInfo("America/Chicago")
    today = datetime.now(tz).date()

    def parse_date(v):
        if not v or not isinstance(v, str):
            return None
        v = v.strip()
        try:
            d = date.fromisoformat(v[:10])
        except ValueError:
            d = None
            for fmt in ("%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y"):
                try:
                    d = datetime.strptime(v, fmt).date()
                    break
                except ValueError:
                    pass
        if d and date(1990, 1, 1) <= d <= today:
            return d
        return None

    def parse_days(v):
        if v is None or isinstance(v, bool):
            return None
        m = re.fullmatch(r"\s*(\d[\d,]*)(?:\.0+)?\s*(?:days?)?\s*", str(v), re.I)
        return int(m.group(1).replace(",", "")) if m else None

    def read_json(path):
        if not os.path.exists(path):
            return {}
        with open(path) as f:
            return json.load(f)

    saved = read_json(LISTING_DATES_PATH)
    evidence = read_json(MLS_EVIDENCE_PATH)
    previous = {h["id"]: h for h in read_json(os.path.join(out, "data.json")).get("homes", [])}
    as_of = parse_date(snap.get("asOf")) or today

    date_labels = {"listed on", "listing date", "list date", "listed date", "on market date", "date listed", "on market since"}
    day_labels = {"days on onehome", "days on market", "dom"}

    def read_detail(path, source):
        if not os.path.exists(path):
            return None
        observed = datetime.fromtimestamp(os.path.getmtime(path), tz).date()
        with open(path, errors="ignore") as f:
            soup = BeautifulSoup(f.read(), "html.parser")
        pairs = []
        for b in soup.select(".info-item-block"):
            spans = b.find_all("span", recursive=False)
            if len(spans) >= 2:
                pairs.append((spans[0].get_text(" ", strip=True), spans[1].get_text(" ", strip=True)))
        for title in soup.select(".item-title"):
            item = title.find_next_sibling(class_="item")
            if item is not None:
                for icon in item.find_all("aotf-icon"):
                    icon.decompose()
                pairs.append((title.get_text(" ", strip=True), item.get_text(" ", strip=True)))
        for x in soup(["script", "style", "svg", "noscript"]):
            x.decompose()
        lines = [l.strip() for l in soup.get_text("\n").splitlines() if l.strip()]
        for i, line in enumerate(lines[:-1]):
            label = line.rstrip(":").strip().lower()
            if label in date_labels or label in day_labels:
                pairs.append((line, lines[i + 1]))
            else:
                m = re.fullmatch(r"([^:]{2,30}):\s*(.+)", line)
                if m and (m.group(1).strip().lower() in date_labels | day_labels):
                    pairs.append((m.group(1), m.group(2)))

        explicit = days = None
        for label, value in pairs:
            key = label.strip().rstrip(":").strip().lower()
            if explicit is None and key in date_labels:
                explicit = parse_date(value)
            if days is None and key in day_labels:
                days = parse_days(value)
        return {"date": explicit, "days": days, "observed": observed, "source": source}

    def public_lookup(h, mls):
        import urllib.request
        suffix = {"drive":"dr","lane":"ln","street":"st","avenue":"ave","road":"rd",
                  "court":"ct","cove":"cv","place":"pl","boulevard":"blvd",
                  "parkway":"pkwy","circle":"cir","trail":"trl"}
        words = re.sub(r"[^a-z0-9]+", " ", str(h.get("address") or "").lower()).split()
        slug = "-".join(suffix.get(w, w) for w in words)
        url = f"https://www.realestateinaustin.com/property-search/detail/44/{mls}/{slug}-austin-tx-{h.get('zip') or ''}/"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = resp.read().decode("utf-8", "ignore")
            soup = BeautifulSoup(body, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            if not re.search(r"\bMLS\s*#?\s*" + re.escape(mls) + r"\b", title):
                return None, None
            dates = set()
            def walk(x):
                if isinstance(x, dict):
                    if x.get("@type") == "RealEstateListing":
                        d = parse_date(x.get("datePosted"))
                        if d:
                            dates.add(d)
                    for v in x.values():
                        walk(v)
                elif isinstance(x, list):
                    for v in x:
                        walk(v)
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    walk(json.loads(script.get_text()))
                except (ValueError, TypeError):
                    pass
            if len(dates) == 1:
                return dates.pop(), url
        except Exception as ex:
            print(f"Listing date lookup failed for {h.get('address')}: {type(ex).__name__}")
            if getattr(ex, "code", None) not in (404, 410):
                transient[hid] = True
        return None, None

    local = os.path.abspath(out) == os.path.abspath(HERE)
    transient = {}
    for rec in homes:
        h = originals[rec["id"]]
        hid = h["id"]
        old = dict(saved.get(hid) or {})
        prev = previous.get(hid) or {}
        if not old and prev.get("listedOn"):
            old = {k: prev.get(k) for k in ("listedOn", "listedOnBasis", "listedOnSource")}
            old["observedOn"] = prev.get("listedOnObserved")

        mls = str(h.get("mls") or (hid[4:] if hid.startswith("mls-") else "") or "")
        ev = evidence.get("mls-" + mls) or evidence.get(hid) or {}
        if not isinstance(ev, dict):
            ev = {}

        observations = []
        explicit_dates = []

        def add_observation(days, observed, source, priority):
            n = parse_days(days)
            if n is not None and observed:
                observations.append({
                    "anchor": observed - timedelta(days=n),
                    "observed": observed,
                    "source": source,
                    "priority": priority,
                })

        # Remember when a snapshot count was first recorded: later refreshes may
        # advance the snapshot's asOf while leaving an unchanged home's count alone.
        raw_days = parse_days(h.get("dom"))
        snapshot_obs = old.get("snapshot") or {}
        if raw_days is not None:
            specified = parse_date(h.get("domAsOf"))
            if specified:
                snap_observed = specified
            elif snapshot_obs.get("dom") == raw_days and parse_date(snapshot_obs.get("asOf")):
                snap_observed = parse_date(snapshot_obs["asOf"])
            else:
                snap_observed = as_of
            add_observation(raw_days, snap_observed, "listings snapshot", 2)
            snapshot_obs = {"dom": raw_days, "asOf": snap_observed.isoformat()}
        else:
            snapshot_obs = {}

        details = []
        if mls:
            details.append((f"/workspace/onehome_details/{mls}.html", "OneHome", 3))
        aln_id = hid[4:] if hid.startswith("aln-") else None
        if not aln_id:
            for u in h.get("urls") or []:
                m = re.search(r"austinluxurynetwork\.com/l/([a-zA-Z0-9]+)", str(u.get("href") or ""))
                if m:
                    aln_id = m.group(1)
                    break
        if aln_id:
            details.append((f"/workspace/aln_details/{aln_id}.html", "Austin Luxury Network", 3 if hid.startswith("aln-") else 1))

        for path, source, priority in details:
            d = read_detail(path, source)
            if not d:
                continue
            add_observation(d["days"], d["observed"], source, priority)
            if d["date"]:
                explicit_dates.append((d["observed"], priority, d["date"], source))

        # MLS evidence can provide an actual listing date or a dated day count.
        ev_date = next((d for d in (parse_date(ev.get(k)) for k in ("listedOn", "listingDate", "listDate", "datePosted")) if d), None)
        public_date = ev_date or parse_date(old.get("publicDate"))
        public_source = (ev.get("listedOnSource") or "MLS evidence") if ev_date else old.get("publicSource")
        if ev.get("domAsOf"):
            add_observation(ev.get("dom", ev.get("daysOnMarket")), parse_date(ev.get("domAsOf")), "MLS evidence", 1)

        old_anchor = parse_date(old.get("listedOn"))
        old_observed = parse_date(old.get("observedOn"))

        # Look up public dates once for new MLS listings; never use first-seen dates.
        public_checked = bool(old.get("publicChecked"))
        if mls and not public_date and not public_checked and local:
            public_date, public_source = public_lookup(h, mls)
            public_checked = hid not in transient
        elif public_date:
            public_checked = True

        chosen = None
        basis = None
        source = None
        observed = None

        manual = None
        for k in ("listingDate", "listDate"):
            manual = manual or parse_date(h.get(k))
        if h.get("listedOn") and not h.get("listedOnBasis"):
            manual = parse_date(h.get("listedOn")) or manual

        latest = max(observations, key=lambda o: (o["observed"], o["priority"])) if observations else None

        if manual:
            chosen, basis, source, observed = manual, "source", "listing snapshot", today
        else:
            use_old = bool(old_anchor and (not latest or (old_observed and old_observed > latest["observed"])))
            if use_old:
                chosen = old_anchor
                basis = old.get("listedOnBasis") or "reported days"
                source = old.get("listedOnSource") or old.get("source")
                observed = old_observed
            elif latest:
                anchor = latest["anchor"]
                observed = latest["observed"]
                matching = [(d, s) for _, _, d, s in sorted(explicit_dates, key=lambda x: (x[0], x[1]), reverse=True) if d == anchor]
                if public_date == anchor:
                    matching.insert(0, (public_date, public_source))
                if matching:
                    chosen, source = matching[0]
                    basis = "source"
                else:
                    chosen = anchor
                    basis = "reported days"
                    source = latest["source"]
            elif explicit_dates:
                observed, _, chosen, source = max(explicit_dates, key=lambda x: (x[0], x[1]))
                basis = "source"
            elif public_date:
                chosen, basis, source, observed = public_date, "source", public_source, today
            elif parse_date(h.get("listedOn")):
                chosen = parse_date(h.get("listedOn"))
                basis = h.get("listedOnBasis") or "source"
                source = "listing snapshot"
                observed = as_of

        if chosen:
            rec["listedOn"] = chosen.isoformat()
            rec["listedOnBasis"] = basis
            rec["listedOnSource"] = source
            rec["listedOnObserved"] = observed.isoformat() if observed else None
            rec["dom"] = max(0, (today - chosen).days)
        else:
            rec["listedOn"] = None
            rec["dom"] = None

        entry = {
            "address": h.get("address"),
            "listedOn": rec.get("listedOn"),
            "listedOnBasis": rec.get("listedOnBasis"),
            "listedOnSource": rec.get("listedOnSource"),
            "observedOn": rec.get("listedOnObserved"),
            "snapshot": snapshot_obs,
        }
        if public_date:
            entry["publicDate"] = public_date.isoformat()
            entry["publicSource"] = public_source
        if public_checked:
            entry["publicChecked"] = True
        saved[hid] = entry

    if local:
        tmp = LISTING_DATES_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(strip_private_tokens(saved), f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, LISTING_DATES_PATH)
    missing = [h["address"] for h in homes if h.get("dom") is None]
    if missing:
        print("Days on market unknown: " + "; ".join(missing))


def build(snapshot, photos_dir, out, ratings_path, tax_path, photo_repos, max_repo_mb, quality, values_path="/workspace/home_values.json"):
    snap = json.load(open(snapshot))
    values_doc = load_values(values_path, snapshot)
    values_map = values_doc.get("homes", {})
    ratings_doc = json.load(open(ratings_path)) if ratings_path and os.path.exists(ratings_path) else {"criteria": [], "homes": {}}
    ratings_map = ratings_doc.get("homes", {})
    tax_map = json.load(open(tax_path)) if tax_path and os.path.exists(tax_path) else {}

    # Stage encoded photos into a local cache inside out/photos first, or split if > max_repo_mb
    stage_dir = os.path.join("/workspace", "_webp_cache")
    os.makedirs(stage_dir, exist_ok=True)

    tasks = []
    home_src_counts = {}
    for h in snap["homes"]:
        hid = h["id"]
        srcs = collect_source_photos(photos_dir, hid)
        home_src_counts[hid] = len(srcs)
        h_stage = os.path.join(stage_dir, hid)
        os.makedirs(h_stage, exist_ok=True)
        for idx, src in enumerate(srcs, 1):
            tasks.append((hid, idx, src, h_stage, f"{idx:03d}"))

    orig_total = 0
    new_total = 0
    home_files = {h["id"]: [] for h in snap["homes"]}
    home_bytes = {h["id"]: 0 for h in snap["homes"]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(encode_photo, (src, h_stage, base, quality)): (hid, idx, h_stage) for (hid, idx, src, h_stage, base) in tasks}
        res_list = []
        for fut in concurrent.futures.as_completed(futs):
            hid, idx, h_stage = futs[fut]
            fname, osz, nsz = fut.result()
            orig_total += osz
            new_total += nsz
            res_list.append((hid, idx, os.path.join(h_stage, fname), fname, nsz))

    res_list.sort(key=lambda x: (x[0], x[1]))
    for hid, idx, path, fname, nsz in res_list:
        home_files[hid].append((path, fname, nsz))
        home_bytes[hid] += nsz

    # Pack homes into repo buckets (bucket 0 = main site --out, bucket 1+ = overflow --photo-repo)
    buckets = [{"dir": out, "base_url": "", "bytes": 0, "homes": []}]
    for pr in photo_repos:
        rdir, rurl = pr.split("=", 1)
        buckets.append({"dir": rdir, "base_url": rurl.rstrip("/") + "/", "bytes": 0, "homes": []})

    max_bytes = int(max_repo_mb * 1_000_000)
    home_bucket = {}
    for h in snap["homes"]:
        hid = h["id"]
        hb = home_bytes[hid]
        placed = False
        for b in buckets:
            if b["bytes"] + hb <= max_bytes or b is buckets[-1]:
                b["bytes"] += hb
                b["homes"].append(hid)
                home_bucket[hid] = b
                placed = True
                break
        if not placed:
            buckets[0]["homes"].append(hid)
            home_bucket[hid] = buckets[0]

    # Sync photos to each used bucket and clean stale files
    for b in buckets:
        p_root = os.path.join(b["dir"], "photos")
        os.makedirs(p_root, exist_ok=True)
        wanted_dirs = set(b["homes"])
        for entry in os.listdir(p_root):
            ep = os.path.join(p_root, entry)
            if os.path.isdir(ep) and entry not in wanted_dirs:
                shutil.rmtree(ep)
            elif os.path.isfile(ep):
                os.remove(ep)  # remove old flat photos/*.jpg
        for hid in b["homes"]:
            dst_h = os.path.join(p_root, hid)
            os.makedirs(dst_h, exist_ok=True)
            wanted_files = set()
            for src_p, fname, nsz in home_files[hid]:
                wanted_files.add(fname)
                dst_p = os.path.join(dst_h, fname)
                if not os.path.exists(dst_p) or os.path.getsize(dst_p) != nsz:
                    shutil.copy2(src_p, dst_p)
            for f in os.listdir(dst_h):
                if f not in wanted_files:
                    os.remove(os.path.join(dst_h, f))
        if b is not buckets[0] and b["homes"]:
            with open(os.path.join(b["dir"], ".nojekyll"), "w") as f:
                f.write("")
            with open(os.path.join(b["dir"], "index.html"), "w") as f:
                f.write('<!doctype html><meta http-equiv="refresh" content="0;url=https://rjonesy.github.io/austin-homes/">')

    homes = []
    for h in snap["homes"]:
        hid = h["id"]
        rec = dict(h)
        b = home_bucket[hid]
        urls = [f"{b['base_url']}photos/{hid}/{fname}" for (_, fname, _) in home_files[hid]]
        rec["photos"] = urls
        rec["photo"] = urls[0] if urls else None

        # Enrich with tax data & TCAD sqft fallback
        tax = tax_map.get(hid)
        sqft = rec.get("sqft")
        sqft_source = None
        if not sqft and tax and tax.get("tcadLivingArea"):
            sqft = int(tax["tcadLivingArea"])
            rec["sqft"] = sqft
            sqft_source = "TCAD"
        rec["sqftSource"] = sqft_source

        # Price per sqft (rounded to nearest dollar; omitted if price upon request or sqft unknown)
        price = rec.get("price")
        if isinstance(price, (int, float)) and price > 0 and isinstance(sqft, (int, float)) and sqft > 0:
            rec["ppsf"] = round(price / sqft)
        else:
            rec["ppsf"] = None

        # Rating & objective enrichments
        rat = ratings_map.get(hid)
        if rat:
            rec["rating"] = rat["score"]
            rec["ratingBreakdown"] = rat["breakdown"]
            if rat.get("garage") is not None:
                rec["garage"] = rat["garage"]
            if not rec.get("acres") and rat.get("acres") is not None:
                rec["acres"] = rat["acres"]
        else:
            rec["rating"] = None
            rec["ratingBreakdown"] = []

        rec["acres"] = acres_text(rec.get("acres") or (tax.get("tcadAcres") if tax else None))

        if tax:
            rec["tax"] = {
                "year": tax.get("taxYear"),
                "appraised": tax.get("appraisedValue"),
                "market": tax.get("marketValue"),
                "land": tax.get("landValue"),
                "improvement": tax.get("improvementValue"),
                "landOnly": bool(tax.get("landOnly")),
                "rate": tax.get("totalTaxRate"),
                "estAnnual": tax.get("estAnnualTax"),
                "units": tax.get("taxingUnits") or [],
            }
            rec["tax"]["pid"] = tax.get("pid")
            rec["tax"]["situs"] = (tax.get("situs") or "").strip()
            if tax.get("combined"):
                rec["tax"].update({
                    "combined": True,
                    "combinedLabel": tax.get("combinedLabel"),
                    "pids": tax.get("pids") or [],
                    "parcels": tax.get("parcels") or [],
                    "mixedTaxRates": bool(tax.get("mixedTaxRates")),
                })
            if tax.get("matchNote"):
                rec["tax"]["matchNote"] = tax["matchNote"]
            if tax.get("ownershipCombined"):
                rec["tax"]["ownershipCombined"] = True
        else:
            rec["tax"] = None

        # Comps-based valuation. Difference is computed from the CURRENT asking price,
        # so a price cut updates the badge on the next build.
        val = values_map.get(hid)
        rec["value"] = None
        rec["priceGuess"] = False
        if val and val.get("estimatedValue"):
            est = int(val["estimatedValue"])
            v = {
                "estimated": est,
                "confidence": val.get("confidence") or "low",
                "rationale": val.get("rationale") or "",
                "comps": val.get("comps") or [],
                "auto": bool(val.get("auto")),
            }
            if isinstance(price, (int, float)) and price > 0:
                v["diff"] = int(round(price - est))
                v["pct"] = round((price - est) / est * 100, 1)
            else:
                v["diff"] = None
                v["pct"] = None
                rec["priceGuess"] = True
                if rec.get("sqft"):
                    rec["ppsf"] = round(est / rec["sqft"])
                    rec["ppsfEstimated"] = True
            rec["value"] = v
        rec["sortPrice"] = price if isinstance(price, (int, float)) and price > 0 else (rec["value"]["estimated"] if rec["value"] else None)

        rec.pop("mls", None)
        homes.append(rec)

    sys.path.insert(0, HERE)
    from school_routes import attach_school_drives
    attach_school_drives(homes, snap["schools"])
    import minimaps
    mini = minimaps.build_minimaps(homes, out)
    for rec in homes:
        rec["miniMap"] = mini.get(rec["id"])

    generate_icons(out)
    write_manifest_and_sw(out)

    as_of = snap.get("asOf") or date.today().isoformat()
    track_listing_dates(homes, {h["id"]: h for h in snap["homes"]}, snap, out)
    track_first_seen(homes, out)
    track_remodels(homes)
    attach_renderings(homes)
    data = {
        "asOf": as_of,
        "updated": pretty_date(as_of),
        "criteria": ratings_doc.get("criteria") or [],
        "homes": homes,
        "schools": snap["schools"],
        "valueMethod": values_doc.get("method") or {},
    }
    # Never publish private OneHome access tokens.
    data = strip_private_tokens(data)
    published = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if "token=" in published.lower() or "token%3d" in published.lower():
        raise RuntimeError("Published data still contains a private token")

    with open(os.path.join(out, "data.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    page = TEMPLATE.replace("__UPDATED__", html.escape(pretty_date(as_of)))
    page = page.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\/"))
    with open(os.path.join(out, "index.html"), "w") as f:
        f.write(page)
    with open(os.path.join(out, ".nojekyll"), "w") as f:
        f.write("")

    total_photos = sum(len(v) for v in home_files.values())
    print(f"Built {len(homes)} homes, {len(snap['schools'])} schools, {total_photos} full-res photos, updated {pretty_date(as_of)}")
    print(f"Photo size: before={orig_total/1e6:.1f} MB -> after={new_total/1e6:.1f} MB (WebP q={quality}, saved {(1-new_total/orig_total)*100:.1f}%)")
    for i, b in enumerate(buckets):
        if b["homes"]:
            print(f"  Bucket {i} ({b['dir']}): {len(b['homes'])} homes, {b['bytes']/1e6:.1f} MB")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#ffffff">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Austin Homes">
<title>Austin homes</title>
<link rel="apple-touch-icon" sizes="180x180" href="apple-touch-icon.png">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" type="image/png" sizes="192x192" href="icon-192.png">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
  :root {
    --ink:#222222; --muted:#6a6a6a; --line:#ebebeb; --border:#dddddd;
    --accent:#d95b43; --shadow:0 2px 8px rgba(0,0,0,.08), 0 1px 2px rgba(0,0,0,.06);
    --header-h:136px;
    font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }
  * { box-sizing:border-box; }
  [hidden] { display:none !important; }
  html, body { margin:0; padding:0; background:#fff; color:var(--ink); -webkit-text-size-adjust:100%; }
  body { font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; font-size:14px; line-height:1.4; -webkit-font-smoothing:antialiased; }
  button, input, select { font-family:inherit; }
  button { color:inherit; }
  button, select, label { -webkit-tap-highlight-color:transparent; }
  button:focus-visible, a:focus-visible, select:focus-visible, .leaflet-marker-icon:focus-visible { outline:2px solid var(--ink); outline-offset:3px; }
  svg { width:16px; height:16px; flex:none; display:block; }

  header { position:sticky; top:0; z-index:1100; background:#fff; border-bottom:1px solid var(--line); padding:calc(14px + env(safe-area-inset-top)) 32px 10px; }
  .top { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(300px,1fr) .25fr; align-items:center; gap:24px; }
  @media(min-width:821px) { .search { grid-column:2; width:100%; } .brand { grid-column:1; } }
  .brand { display:flex; align-items:center; gap:12px; min-width:0; }
  .brand-icon { display:grid; place-items:center; width:40px; height:40px; border-radius:12px; background:#fff1ef; color:var(--accent); flex:none; }
  .brand-icon svg { width:22px; height:22px; }
  h1 { margin:0; font-size:18px; line-height:1.2; font-weight:700; letter-spacing:-.025em; }
  .sub { margin:3px 0 0; color:var(--muted); font-size:12px; line-height:1.35; }
  .search { max-width:480px; display:flex; align-items:center; gap:10px; width:100%; height:48px; padding:0 6px 0 18px; border:1px solid var(--border); border-radius:999px; background:#fff; box-shadow:0 3px 12px rgba(0,0,0,.08); transition:box-shadow .15s; }
  .search:focus-within { border-color:#bbb; box-shadow:0 4px 16px rgba(0,0,0,.13); }
  .search-icon { color:var(--ink); width:18px; height:18px; }
  #q { flex:1; min-width:0; border:0; outline:0; background:transparent; color:var(--ink); font-size:15px; padding:0; height:100%; }
  #q::placeholder { color:#666; opacity:1; }
  #q::-webkit-search-cancel-button { display:none; }
  #clearSearch { display:grid; place-items:center; width:32px; height:32px; border:0; border-radius:50%; background:transparent; cursor:pointer; }

  .filters { display:flex; align-items:center; justify-content:center; gap:8px; margin-top:10px; overflow-x:auto; scrollbar-width:none; padding:2px; }
  .filters::-webkit-scrollbar { display:none; }
  .filter-group { display:flex; align-items:center; gap:8px; flex:none; }
  .chip, .sort { position:relative; display:inline-flex; align-items:center; gap:6px; height:36px; padding:0 14px; border:1px solid var(--border); border-radius:999px; background:#fff; color:#444; font-size:13px; font-weight:500; white-space:nowrap; cursor:pointer; flex:none; }
  .chip:hover, .sort:hover { border-color:#767676; }
  .chip.active { background:#222; border-color:#222; color:#fff; }
  .sort { padding-right:34px; }
  .sort select { position:absolute; inset:0; width:100%; height:100%; opacity:0; border:0; outline:0; font-size:16px; cursor:pointer; appearance:none; -webkit-appearance:none; }
  .sort svg { position:absolute; right:12px; pointer-events:none; width:15px; height:15px; }
  .sort:focus-within { outline:2px solid var(--ink); outline-offset:2px; }

  .alpha { --sc:#6c4fc4; }
  .andrew { --sc:#087f8c; }
  .michael { --sc:#2d6cb5; }
  .dot { width:7px; height:7px; border-radius:50%; display:inline-block; background:var(--sc); flex:none; }

  main { display:grid; grid-template-columns:minmax(0,1fr) minmax(360px,37%); gap:24px; padding:20px 32px 0; align-items:start; }
  #list { min-width:0; padding-bottom:48px; }
  .results-head { display:flex; align-items:center; justify-content:space-between; gap:10px; margin:0 0 16px; flex-wrap:wrap; }
  .results-left { display:flex; align-items:baseline; gap:10px; flex-wrap:wrap; }
  .count { margin:0; font-size:21px; line-height:1.25; font-weight:650; letter-spacing:-.025em; }
  .sort-note { color:var(--muted); font-size:13px; white-space:nowrap; }
  .results-actions { display:flex; align-items:center; gap:8px; }
  .info-btn { display:inline-flex; align-items:center; gap:5px; height:30px; padding:0 11px; border:1px solid var(--border); border-radius:999px; background:#fff; color:#444; font-size:12px; font-weight:500; cursor:pointer; }
  .info-btn:hover { border-color:#767676; }
  .info-btn svg { width:14px; height:14px; }

  .grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:28px 20px; }
  @media (min-width:1360px) { .grid { grid-template-columns:repeat(3,minmax(0,1fr)); column-gap:18px; } }
  .card { position:relative; display:block; background:transparent; cursor:pointer; text-align:left; padding:0; color:inherit; width:100%; min-width:0; border-radius:14px; }
  .card.sel .photo { box-shadow:0 0 0 2.5px var(--ink); }

  /* Zero-animation swipeable photo container */
  .photo {
    position:relative; display:block; width:100%; aspect-ratio:4/3; overflow:hidden;
    border-radius:14px; background:#efedea; box-shadow:0 1px 4px rgba(0,0,0,.06);
    touch-action:pan-y; user-select:none; -webkit-user-select:none;
  }
  .photo, .photo * { -webkit-tap-highlight-color:transparent; -webkit-touch-callout:none; }
  .photo img {
    transition:none; animation:none;
    width:100%; height:100%; object-fit:cover; display:block;
    -webkit-user-drag:none; user-select:none; -webkit-user-select:none;
    pointer-events:none;
  }
  .photo-empty { display:grid; place-items:center; height:100%; color:#999; }

  /* Card badges, rating pill, X-out button, photo counter, desktop arrows */
  .badges-tl { position:absolute; top:10px; left:10px; z-index:4; display:flex; align-items:center; gap:6px; pointer-events:none; }
  .rating-pill {
    display:inline-flex; align-items:center; gap:4px; height:28px; padding:0 9px;
    border-radius:999px; background:rgba(24,24,27,.88); color:#fff;
    font-size:12px; font-weight:700; letter-spacing:-.01em; box-shadow:0 2px 6px rgba(0,0,0,.22);
  }
  .rating-pill svg { width:13px; height:13px; color:#fbbf24; fill:#fbbf24; }
  .badge-new { display:inline-flex; align-items:center; height:26px; padding:0 9px; border-radius:999px; background:#fff; color:var(--ink); font-size:11px; font-weight:700; box-shadow:0 2px 6px rgba(0,0,0,.15); }

  .hide-btn {
    position:absolute; top:10px; right:10px; z-index:6;
    width:34px; height:34px; border:0; border-radius:50%;
    background:rgba(255,255,255,.94); color:#222;
    display:grid; place-items:center; cursor:pointer; padding:0;
    box-shadow:0 2px 8px rgba(0,0,0,.22);
  }
.photo button { touch-action:manipulation; }
  .card, .card * { -webkit-tap-highlight-color:transparent; }
  .hide-btn:hover { background:#222; color:#fff; }
  .hide-btn svg { width:16px; height:16px; }
  .restore-btn {
    position:absolute; top:10px; right:10px; z-index:6;
    display:inline-flex; align-items:center; gap:5px; height:32px; padding:0 12px;
    border:0; border-radius:999px; background:#222; color:#fff;
    font-size:12px; font-weight:600; cursor:pointer;
    box-shadow:0 2px 8px rgba(0,0,0,.25);
  }
  .restore-btn svg { width:14px; height:14px; }

  .photo-nav {
    position:absolute; top:50%; transform:translateY(-50%); z-index:5;
    width:32px; height:32px; border:0; border-radius:50%;
    background:rgba(255,255,255,.92); color:#222;
    display:grid; place-items:center; cursor:pointer; padding:0;
    box-shadow:0 2px 6px rgba(0,0,0,.2); opacity:0;
  }
  .photo:hover .photo-nav, .photo:focus-within .photo-nav, .detail-photo .photo-nav { opacity:1; }
  .photo-nav.prev { left:10px; }
  .photo-nav.next { right:10px; }
  .photo-nav svg { width:16px; height:16px; }
  @media (hover:none) { .card .photo-nav { display:none; } }

  .photo-counter {
    position:absolute; bottom:10px; right:10px; z-index:4;
    padding:3px 8px; border-radius:999px;
    background:rgba(0,0,0,.68); color:#fff;
    font-size:11px; font-weight:600; font-variant-numeric:tabular-nums;
    pointer-events:none;
  }

  .card-body { display:block; padding:10px 1px 0; }
  .addr { display:block; font-size:15px; line-height:1.35; font-weight:650; color:var(--ink); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .metrics { display:flex; flex-wrap:wrap; align-items:center; gap:6px 12px; margin-top:4px; color:var(--muted); font-size:13px; }
  .metric { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
  .metric svg { width:18px; height:18px; color:#555; }
  .price-row { display:flex; align-items:baseline; flex-wrap:wrap; gap:6px 10px; margin-top:5px; }
  .price { font-size:15px; font-weight:700; color:var(--ink); }
  .ppsf { font-size:13px; color:var(--muted); font-weight:500; }
  .dom-inline { display:inline-flex; align-items:center; gap:3px; font-size:12px; color:var(--muted); margin-left:auto; }
  .dom-inline svg { width:13px; height:13px; }

  .card-body { display:flex; align-items:flex-start; gap:12px; }
  .card-main { flex:1; min-width:0; }
  .card-map { cursor:pointer; flex:none; display:block; width:76px; height:76px; border-radius:12px; overflow:hidden; border:1px solid var(--line); background:#e9ece8; margin-top:1px; }
  .card-map img { width:100%; height:100%; object-fit:cover; display:block; pointer-events:none; }
  @media (min-width:821px) { .card-map { width:84px; height:84px; } }
  .map-attrib { margin:22px 2px 0; color:var(--muted); font-size:11px; }
  .map-attrib a { color:inherit; }

  .val-badge { display:inline-flex; align-items:center; gap:4px; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:700; white-space:nowrap; font-variant-numeric:tabular-nums; line-height:1.45; }
  .val-badge.over { background:#fdecea; color:#a1261b; }
  .val-badge.under { background:#e6f4ec; color:#17693a; }
  .val-badge.even { background:#f1f1f1; color:#444; }
  .est-price { color:var(--ink); }
  .est-tag { font-size:12px; font-weight:600; color:var(--muted); margin-left:4px; }
  .upon-note { font-size:12px; color:var(--muted); margin-top:2px; }
  .pin.est { border-style:dashed; }

  .value-card { border:1px solid var(--line); border-radius:16px; padding:16px; margin-top:4px; }
  .value-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
  .value-k { font-size:12px; color:var(--muted); }
  .value-v { font-size:18px; font-weight:700; margin-top:2px; }
  .value-v.over { color:#a1261b; }
  .value-v.under { color:#17693a; }
  .value-why { margin:12px 0 0; font-size:14px; line-height:1.5; }
  .value-conf { display:inline-block; margin-top:10px; font-size:12px; font-weight:600; padding:2px 8px; border-radius:999px; background:#f1f1f1; color:#444; }
  .comps { margin-top:12px; border-top:1px solid var(--line); }
  .comp { padding:10px 0; border-bottom:1px solid var(--line); font-size:13px; }
  .comp-top { display:flex; justify-content:space-between; gap:10px; font-weight:600; }
  .comp-top a { color:var(--ink); }
  .comp-sub { color:var(--muted); margin-top:2px; }
  .value-note { margin-top:12px; font-size:12px; color:var(--muted); line-height:1.45; }
  .value-note button { border:0; background:none; padding:0; color:var(--ink); font:inherit; text-decoration:underline; cursor:pointer; }

  .empty { text-align:center; padding:56px 20px; border:1px dashed var(--border); border-radius:18px; }
  .empty h2 { margin:0 0 8px; font-size:20px; }
  .empty p { margin:0 0 18px; color:var(--muted); }
  .secondary { height:40px; padding:0 18px; border:1px solid var(--ink); border-radius:999px; background:#fff; color:var(--ink); font-size:14px; font-weight:600; cursor:pointer; }

  /* Map Panel & Map-Only School Controls */
  .map-panel { position:sticky; top:calc(var(--header-h) + 20px); height:calc(100dvh - var(--header-h) - 40px); min-height:460px; border-radius:18px; overflow:hidden; border:1px solid var(--line); background:#e9ece8; }
  #map { width:100%; height:100%; }
  .home-marker, .school-marker { background:none; border:0; }
  .pin { position:absolute; left:0; top:0; transform:translate(-50%,-50%); display:inline-flex; align-items:center; justify-content:center; height:28px; padding:0 10px; border-radius:999px; background:#fff; color:#222; border:1px solid rgba(0,0,0,.14); font-size:12px; font-weight:700; white-space:nowrap; box-shadow:0 2px 6px rgba(0,0,0,.18); cursor:pointer; }
  .pin.active { background:#222; color:#fff; border-color:#222; transform:translate(-50%,-50%) scale(1.08); }
  .spin { position:absolute; left:0; top:0; transform:translate(-50%,-50%); width:30px; height:30px; display:grid; place-items:center; background:var(--sc,#6c4fc4); color:#fff; border:2px solid #fff; border-radius:9px; box-shadow:0 2px 6px rgba(0,0,0,.22); cursor:pointer; }
  .spin svg { width:17px; height:17px; }
  .spin.active { box-shadow:0 0 0 3px #222,0 2px 6px rgba(0,0,0,.22); }

  .map-schools-ctrl {
    position:absolute; z-index:600; top:14px; right:14px;
    display:flex; flex-direction:column; align-items:flex-end; gap:6px;
  }
  .map-schools-btn {
    display:inline-flex; align-items:center; gap:6px; height:34px; padding:0 12px;
    border:1px solid rgba(0,0,0,.12); border-radius:999px; background:#fff; color:#222;
    font-size:12px; font-weight:600; box-shadow:0 2px 10px rgba(0,0,0,.16); cursor:pointer;
  }
  .map-schools-btn.on { background:#222; color:#fff; border-color:#222; }
  .map-schools-btn svg { width:15px; height:15px; }
  .map-schools-pop {
    background:#fff; border:1px solid var(--line); border-radius:14px;
    padding:10px 12px; box-shadow:0 6px 22px rgba(0,0,0,.18);
    display:flex; flex-direction:column; gap:8px; min-width:170px;
  }
  .map-schools-pop label { display:flex; align-items:center; gap:8px; font-size:13px; font-weight:500; cursor:pointer; }
  .map-schools-pop input { width:15px; height:15px; accent-color:#222; cursor:pointer; }

  .fit-map { position:absolute; z-index:500; top:108px; left:14px; width:36px; height:36px; display:grid; place-items:center; border:0; border-radius:12px; background:#fff; box-shadow:0 2px 10px rgba(0,0,0,.15); cursor:pointer; padding:0; }
  .preview { position:absolute; z-index:700; left:50%; bottom:24px; transform:translateX(-50%); width:calc(100% - 28px); max-width:440px; background:#fff; border-radius:16px; box-shadow:0 8px 28px rgba(0,0,0,.2); padding:10px; }
  .preview-card { display:flex; gap:12px; width:100%; min-width:0; border:0; padding:0; background:none; text-align:left; cursor:pointer; align-items:center; border-radius:12px; }
  .preview-photo { width:104px; height:104px; flex:none; border-radius:10px; object-fit:cover; display:block; background:#eee; }
  .preview-text { display:block; min-width:0; flex:1; padding-right:22px; }
  .preview-text .metrics { font-size:12px; gap:4px 8px; }
  .preview-close { position:absolute; right:6px; top:6px; width:30px; height:30px; border:0; border-radius:50%; background:#fff; display:grid; place-items:center; cursor:pointer; padding:0; }
  .preview-close:hover, .circle-close:hover { background:#f2f2f2; }
  .school-preview { display:flex; gap:12px; align-items:flex-start; padding:6px 30px 6px 6px; }
  .school-preview .school-symbol { width:40px; height:40px; border-radius:12px; display:grid; place-items:center; color:#fff; background:var(--sc); flex:none; }
  .school-preview strong { display:block; font-size:15px; }
  .school-preview p { margin:4px 0 0; color:var(--muted); font-size:13px; }
  .view-toggle { display:none; }

  /* Undo Toast */
  .toast {
    position:fixed; z-index:2500; left:50%; bottom:calc(24px + env(safe-area-inset-bottom));
    transform:translateX(-50%); display:flex; align-items:center; gap:12px;
    padding:10px 14px 10px 16px; border-radius:999px; background:#222; color:#fff;
    font-size:13px; font-weight:500; box-shadow:0 6px 24px rgba(0,0,0,.28); max-width:calc(100vw - 32px);
  }
  .toast span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .toast button { border:0; background:#fff; color:#222; border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; cursor:pointer; flex:none; }

  /* Detail Modal */
  .overlay { position:fixed; inset:0; z-index:2000; background:rgba(0,0,0,.45); display:flex; align-items:center; justify-content:center; padding:28px; }
  .detail { position:relative; width:min(880px,100%); max-height:calc(100dvh - 56px); overflow-y:auto; overscroll-behavior:contain; background:#fff; border-radius:24px; box-shadow:0 20px 60px rgba(0,0,0,.25); }
  .detail-bar { position:sticky; top:0; z-index:10; height:0; display:flex; justify-content:space-between; align-items:center; padding:0; pointer-events:none; }
  .circle-close { pointer-events:auto; position:absolute; top:14px; left:14px; width:40px; height:40px; display:grid; place-items:center; border:1px solid rgba(0,0,0,.08); border-radius:50%; background:#fff; box-shadow:var(--shadow); cursor:pointer; padding:0; }
  .detail-hide-btn { pointer-events:auto; position:absolute; top:14px; right:14px; display:inline-flex; align-items:center; gap:6px; height:38px; padding:0 14px; border:1px solid rgba(0,0,0,.08); border-radius:999px; background:#fff; color:#222; font-size:13px; font-weight:600; box-shadow:var(--shadow); cursor:pointer; }
  .detail-hide-btn:hover { background:#222; color:#fff; }
  .detail-photo { aspect-ratio:16/10; border-radius:0; box-shadow:none; }
  .detail-photo .badges-tl { top:18px; left:66px; }
  .detail-content { padding:24px 32px 36px; }
  .detail h2 { font-size:26px; line-height:1.2; letter-spacing:-.03em; margin:0 0 4px; }
  .detail-sub { color:var(--muted); font-size:14px; }
  .detail-price-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:18px 0; margin-bottom:18px; border-bottom:1px solid var(--line); }
  .detail-price { font-size:25px; font-weight:700; letter-spacing:-.025em; }
  .detail-ppsf { font-size:15px; font-weight:500; color:var(--muted); margin-left:8px; }
  .detail-dom { display:inline-flex; align-items:center; gap:5px; color:var(--muted); margin-top:4px; font-size:13px; }
  .detail-tags { display:flex; flex-wrap:wrap; gap:6px; }
  .ftag { display:inline-flex; align-items:center; justify-content:center; width:34px; height:34px; border-radius:999px; background:#f5f5f5; color:#333; }
  .ftag svg { width:18px; height:18px; }

  .stats { display:flex; flex-wrap:wrap; align-items:center; gap:10px 18px; margin:0; padding:0 0 18px; border-bottom:1px solid var(--line); }
  .stat { margin:0; display:inline-flex; align-items:center; gap:6px; white-space:nowrap; }
  .stat svg { width:18px; height:18px; color:#444; }
  .stat-v { font-size:15px; font-weight:600; line-height:1.2; }

  .detail h3 { font-size:18px; letter-spacing:-.015em; margin:24px 0 12px; display:flex; align-items:center; justify-content:space-between; gap:8px; }
  .description { margin:0; font-size:15px; line-height:1.68; color:#444; white-space:pre-line; overflow-wrap:anywhere; }

  /* Rating Breakdown */
  .rating-summary { display:flex; align-items:center; gap:10px; margin-bottom:12px; }
  .rating-big { display:inline-flex; align-items:center; gap:6px; padding:6px 12px; border-radius:999px; background:#222; color:#fff; font-size:16px; font-weight:700; }
  .rating-big svg { width:16px; height:16px; color:#fbbf24; fill:#fbbf24; }
  .breakdown { display:grid; gap:10px; }
  .br-row { display:grid; gap:4px; padding:10px 12px; border-radius:12px; background:#fafafa; border:1px solid var(--line); }
  .br-top { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:13px; font-weight:600; }
  .br-bar { height:6px; border-radius:999px; background:#e8e8e8; overflow:hidden; }
  .br-fill { height:100%; border-radius:999px; background:#222; }
  .br-note { font-size:12px; color:var(--muted); }
  .unk-badge { display:inline-block; padding:1px 6px; border-radius:999px; background:#fef3c7; color:#92400e; font-size:10px; font-weight:700; margin-left:6px; }

  /* Tax Box */
  .tax-card { padding:14px 16px; border-radius:14px; background:#fafafa; border:1px solid var(--line); }
  .tax-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-bottom:10px; }
  .tax-k { font-size:11px; color:var(--muted); }
  .tax-v { font-size:16px; font-weight:700; margin-top:2px; }
  .tax-note { font-size:12px; color:#92400e; background:#fef3c7; padding:6px 10px; border-radius:8px; margin-bottom:10px; }
  .tax-units { display:grid; gap:4px; border-top:1px solid var(--line); padding-top:8px; margin-top:8px; font-size:12px; color:#444; }
  .tax-unit { display:flex; justify-content:space-between; gap:8px; }

  /* Detail Mini-Map */
  .dmap-wrap { position:relative; width:100%; height:260px; border-radius:14px; overflow:hidden; border:1px solid var(--line); background:#e9ece8; }
  .dmap { width:100%; height:100%; }
  .dmap-cover {
    position:absolute; inset:0; z-index:650; display:flex; align-items:flex-end; justify-content:center;
    padding-bottom:14px; background:transparent; border:0; cursor:pointer;
  }
  .dmap-cover span {
    padding:7px 14px; border-radius:999px; background:rgba(24,24,27,.86); color:#fff;
    font-size:12px; font-weight:600; box-shadow:0 2px 10px rgba(0,0,0,.22);
  }
  .dmap-toggle { display:inline-flex; align-items:center; gap:6px; font-size:12px; font-weight:500; color:#444; cursor:pointer; }
  .dmap-toggle input { width:14px; height:14px; accent-color:#222; }
  .school-dists { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr)); gap:6px 16px; margin-top:12px; }
  .sdist { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:7px 10px; border-radius:10px; background:#fafafa; border:1px solid var(--line); font-size:12px; }
  .sdist-name { display:flex; align-items:center; gap:6px; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-weight:500; }
  .sdist-mi { display:inline-flex; align-items:center; flex:none; gap:4px; font-weight:700; white-space:nowrap; color:var(--ink); }
  .sdist-mi svg { width:14px; height:14px; flex:none; color:var(--muted); }
  .sdist-time { display:inline-flex; align-items:center; gap:3px; margin-left:4px; font-weight:500; color:var(--muted); }
  .sdist-mi.approximate { font-weight:500; color:var(--muted); }

  .source-links { display:flex; flex-wrap:wrap; gap:10px; margin-top:20px; }
  .source-link { display:inline-flex; align-items:center; justify-content:center; gap:8px; padding:12px 18px; border-radius:12px; background:#222; color:#fff; text-decoration:none; font-size:14px; font-weight:600; }
  .source-link:hover { background:#444; }

  /* How Rating Works Panel */
  .info-panel { width:min(520px,100%); max-height:calc(100dvh - 56px); overflow-y:auto; background:#fff; border-radius:20px; padding:22px 24px 24px; box-shadow:0 20px 60px rgba(0,0,0,.25); }
  .info-panel h2 { margin:0 0 8px; font-size:20px; }
  .info-panel p { margin:0 0 14px; color:var(--muted); font-size:13px; }
  .weight-list { display:grid; gap:6px; margin:0 0 16px; }
  .weight-row { display:flex; justify-content:space-between; padding:8px 12px; border-radius:10px; background:#fafafa; border:1px solid var(--line); font-size:13px; }
  .weight-row strong { font-variant-numeric:tabular-nums; }

  body.locked { overflow:hidden; }

  @media (min-width:821px) and (max-width:1250px) {
    .top { grid-template-columns:minmax(0,1fr) minmax(260px,380px); }
    .filters { justify-content:flex-start; }
    header { padding-left:20px; padding-right:20px; }
    main { padding:18px 20px 0; gap:20px; }
    .map-panel { top:calc(var(--header-h) + 18px); }
  }
  @media (max-width:820px) {
    header { padding:calc(12px + env(safe-area-inset-top)) max(16px,env(safe-area-inset-right)) 6px max(16px,env(safe-area-inset-left)); }
    .top { display:flex; flex-direction:column; align-items:stretch; gap:8px; }
    .brand-icon { display:none; }
    h1 { font-size:17px; }
    .sub { font-size:11px; margin-top:2px; }
    .search { height:42px; padding:0 6px 0 14px; width:100%; }
    #q { font-size:16px; }
    .filters { justify-content:flex-start; margin:8px 0 0; padding:2px 0 4px; gap:6px; flex-wrap:nowrap; overflow-x:auto; }
    #source { gap:0; border:1px solid var(--border); border-radius:999px; padding:2px; height:32px; }
    #source .chip { border:0; height:26px; padding:0 9px; font-size:12px; }
    .chip, .sort { height:32px; padding:0 10px; font-size:12px; gap:5px; }
    .sort { padding-right:26px; }
    .sort svg { right:8px; }

    main { display:block; padding:0; }
    #list { padding:14px 16px calc(110px + env(safe-area-inset-bottom)); }
    .results-head { margin-bottom:12px; }
    .count { font-size:19px; }
    .grid { grid-template-columns:minmax(0,1fr); gap:26px; }
    .addr { font-size:16px; }
    .metrics { font-size:14px; }
    .price { font-size:16px; }

    .map-panel { position:fixed; inset:0; z-index:1500; height:100vh; height:100dvh; min-height:0; border:0; border-radius:0; visibility:hidden; pointer-events:none; }
    body.map-open .map-panel { visibility:visible; pointer-events:auto; }
    .leaflet-control-zoom { margin-top:calc(62px + env(safe-area-inset-top)) !important; }
    .fit-map { top:calc(154px + env(safe-area-inset-top)); }
    .map-schools-ctrl { top:calc(14px + env(safe-area-inset-top)); right:14px; }
    .view-toggle { display:flex; position:fixed; z-index:1600; left:50%; bottom:calc(20px + env(safe-area-inset-bottom)); transform:translateX(-50%); align-items:center; gap:8px; height:46px; padding:0 22px; border:0; border-radius:999px; background:#222; color:#fff; font-size:14px; font-weight:600; box-shadow:0 4px 16px rgba(0,0,0,.25); cursor:pointer; }
    .toast { bottom:calc(76px + env(safe-area-inset-bottom)); }
    .preview { bottom:calc(78px + env(safe-area-inset-bottom)); width:calc(100% - 24px); max-width:none; }

    .overlay { display:block; padding:0; background:#fff; }
    .detail { width:100%; height:100vh; height:100dvh; max-height:none; border-radius:0; }
    .detail-bar { height:calc(52px + env(safe-area-inset-top)); background:#fff; border-bottom:1px solid var(--line); align-items:center; pointer-events:auto; padding:env(safe-area-inset-top) 12px 0; }
    .circle-close { position:static; width:38px; height:38px; box-shadow:none; border:0; background:#f5f5f5; }
    .detail-hide-btn { position:static; height:36px; box-shadow:none; border:1px solid var(--border); }
    .detail-photo { aspect-ratio:4/3; }
    .detail-photo .badges-tl { top:12px; left:12px; }
    .detail-content { padding:18px 18px calc(36px + env(safe-area-inset-bottom)); }
    .detail h2 { font-size:23px; }
    .stats { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .tax-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .school-dists { grid-template-columns:minmax(0,1fr); }
    .source-link { flex:1 1 100%; }
    .info-panel { width:calc(100% - 32px); margin:24px auto; }
  }
  .value-grid { display:flex; flex-wrap:wrap; align-items:center; gap:10px 20px; }
  .icon-value { display:flex; align-items:center; flex-wrap:wrap; gap:3px 6px; margin-top:0; min-width:0; }
  .icon-value svg { width:18px; height:18px; color:#555; }
  .value-grid .icon-value svg { width:20px; height:20px; }
  .tax-grid { display:flex; flex-wrap:wrap; align-items:center; gap:12px 20px; }
  .value-year { font-size:11px; font-weight:400; color:var(--muted); }
  .parcel-values { display:flex; flex-wrap:wrap; gap:6px 16px; margin:3px 0 4px; color:var(--ink); }
  .parcel-v { font-size:13px; font-weight:600; }
  .parcel-v svg { width:15px; height:15px; }
  .comp-facts { display:flex; flex-wrap:wrap; align-items:center; gap:4px 12px; margin-top:4px; }
  .comp-bit { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
  .comp-bit svg { width:14px; height:14px; color:#555; }
  .comp-sale { color:var(--ink); font-weight:600; }

  /* Icon-first controls */
  .sort, .sort { width:36px; padding:0; justify-content:center; }
  .sort svg, .sort svg { position:absolute; inset:0; margin:auto; width:18px; height:18px; }
  .info-btn { width:34px; height:34px; padding:0; justify-content:center; }
  .info-btn svg { width:17px; height:17px; }
  .count { display:flex; align-items:center; gap:6px; }
  .count svg { width:20px; height:20px; }
  .results-left { align-items:center; }
  .ui-icon { display:inline-flex; align-items:center; justify-content:center; vertical-align:middle; flex:none; }
  .section-icon { width:32px; height:32px; border-radius:10px; background:#f3f3f2; color:#333; }
  .section-icon svg { width:19px; height:19px; }
  .info-panel h2 svg { width:23px; height:23px; }
  .detail h3 { justify-content:flex-start; }
  .detail h3 > .dmap-toggle { margin-left:auto; }
  .detail-rating-info { margin-left:auto; }
  .map-schools-btn { width:36px; height:36px; padding:0; justify-content:center; border-radius:50%; }
  .map-schools-btn svg { width:18px; height:18px; }
  .restore-btn { width:34px; height:34px; padding:0; justify-content:center; border-radius:50%; }
  .restore-btn svg { width:17px; height:17px; }
  .detail-hide-btn { width:38px; padding:0; justify-content:center; border-radius:50%; }
  .detail-hide-btn svg { width:18px; height:18px; }
  .toast button { width:34px; height:34px; padding:0; display:grid; place-items:center; }
  .toast button svg { width:17px; height:17px; }
  #toastText { display:flex; align-items:center; gap:8px; }
  .dmap-cover span { display:grid; place-items:center; width:38px; height:38px; padding:0; border-radius:50%; }
  .dmap-cover span svg { width:18px; height:18px; }
  .dmap-toggle { position:relative; justify-content:center; width:36px; height:34px; border:1px solid var(--border); border-radius:999px; background:#fff; }
  .dmap-toggle input { position:absolute; inset:0; width:100%; height:100%; margin:0; opacity:0; cursor:pointer; }
  .dmap-toggle:has(input:checked) { background:#222; border-color:#222; color:#fff; }
  .dmap-toggle:focus-within { outline:2px solid var(--ink); outline-offset:2px; }
  .dmap-toggle svg { width:17px; height:17px; }
  .icon-reset { width:40px; padding:0; display:inline-grid; place-items:center; }
  .icon-reset svg { width:18px; height:18px; }
  .sqft-base { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
  .stat-sqft { flex-wrap:wrap; }
  .ppsf { font-weight:400; color:var(--muted); white-space:nowrap; }
  .stat .ppsf { font-size:.9em; }
  .value-meta { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:12px; }
  .value-conf { display:inline-flex; align-items:center; margin:0; padding:5px 8px; }
  .value-conf svg { width:18px; height:18px; }
  .detail-diff { display:flex; align-items:center; gap:6px; }
  .detail-diff svg { width:20px; height:20px; color:#555; }
  .detail-diff.over, .detail-diff.over *, .val-badge.over { color:#a1261b; }
  .detail-diff.under, .detail-diff.under *, .val-badge.under { color:#17693a; }
  .unk-badge { display:inline-flex; align-items:center; padding:1px 4px; vertical-align:middle; }
  .unk-badge svg { width:13px; height:13px; }
  .combined-note { display:flex; align-items:center; gap:6px; font-size:13px; font-weight:600; margin-bottom:10px; }
  .badge-new { background:#1d4ed8; color:#fff; letter-spacing:.04em; }
  .preview-photo-wrap { position:relative; display:block; flex:none; width:104px; height:104px; }
  .preview-photo-wrap .badge-new { position:absolute; top:5px; left:5px; height:20px; padding:0 6px; font-size:10px; }
  .preview-text .metric-sqft { white-space:normal; flex-wrap:wrap; }
  @media (max-width:820px) {
    .sort, .sort { width:32px; padding:0; }
    .detail-hide-btn { width:38px; height:38px; }
    body .view-toggle { width:48px; height:48px; padding:0; justify-content:center; border-radius:50%; }
    .view-toggle svg { width:21px; height:21px; }
  }

  .photo, .photo *, .photo button { touch-action:pan-y; }
  .photo { -webkit-touch-callout:none; }
  .detail .metrics.stats { margin:0; gap:6px 12px; padding:0 0 18px; border-bottom:1px solid var(--line); }
  .rating-pill svg, .rating-big svg { color:currentColor; fill:currentColor; }
  .rendering-label {
    position:absolute; left:10px; bottom:10px; z-index:4; pointer-events:none;
    padding:3px 8px; border-radius:999px; background:rgba(24,24,27,.82); color:#fff;
    font-size:11px; font-weight:600; line-height:1.4;
  }

  .detail .detail-info-end { display:flex; justify-content:flex-end; margin-top:6px; }
  .detail .detail-info-end .info-btn { width:36px; height:36px; border:0; background:transparent; color:#888; }
  .detail .detail-info-end .info-btn svg { width:16px; height:16px; }
  .detail-photo .rendering-label { top:auto; bottom:42px; left:10px; }
  .preview-photo-wrap .rendering-label { left:5px; bottom:5px; font-size:9px; padding:1px 5px; }
  .votes { display:inline-flex; align-items:center; gap:4px; pointer-events:auto; flex:none; }
  .vote-btn {
    width:32px; height:32px; padding:0; border:0; border-radius:50%;
    display:inline-grid; place-items:center; cursor:pointer;
    background:rgba(255,255,255,.94); color:#333;
    box-shadow:0 2px 6px rgba(0,0,0,.18); touch-action:manipulation;
  }
  .vote-btn svg { width:16px; height:16px; }
  .vote-btn.active.up { background:#17693a; color:#fff; }
  .vote-btn.active.down { background:#a1261b; color:#fff; }
  .tuning-actions { display:flex; justify-content:flex-end; gap:8px; margin-top:14px; }
  .tuning-actions button:disabled { opacity:.4; cursor:default; }
  .weight-change { color:var(--muted); font-weight:400; }
  #voteExport { width:100%; min-height:100px; margin-top:10px; font:12px monospace; }
  #feedback {
    position:fixed; z-index:2700; left:50%; bottom:0; transform:translateX(-50%);
    width:min(560px,100%); max-height:65dvh; overflow-y:auto;
    background:#fff; border-radius:20px 20px 0 0;
    padding:12px 16px calc(16px + env(safe-area-inset-bottom));
    box-shadow:0 -6px 28px rgba(0,0,0,.2);
  }
  .feedback-head { display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:10px; }
  .feedback-title { display:flex; align-items:center; gap:8px; min-width:0; font-size:14px; font-weight:600; }
  .feedback-title svg { width:17px; height:17px; }
  .feedback-title > span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .feedback-close { width:34px; height:34px; flex:none; display:grid; place-items:center; border:0; border-radius:50%; background:#f3f3f3; cursor:pointer; }
  .feedback-chips { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px; }
  .feedback-chip { border:1px solid var(--border); border-radius:999px; padding:7px 11px; background:#fff; font-size:13px; cursor:pointer; }
  .feedback-chip[aria-pressed="true"] { background:#222; color:#fff; border-color:#222; }
  #feedbackOther { width:100%; height:40px; padding:0 12px; border:1px solid var(--border); border-radius:10px; font-size:16px; }

  .quick-like { width:36px; padding:0; justify-content:center; }
  .quick-like svg { width:16px; height:16px; }
  .quick-like.active { background:#17693a; border-color:#17693a; }
  .quick-new { font-size:11px; font-weight:700; letter-spacing:.03em; }
  .quick-new.active { background:#1d4ed8; border-color:#1d4ed8; }
  @media(max-width:820px) { .quick-like { width:32px; padding:0; } }
 

  /* Price and year directly below the address */
  .price-row { align-items:center; flex-wrap:nowrap; gap:6px; margin-top:5px; }
  .price-row .price { white-space:nowrap; }
  .price-year { display:inline-flex; align-items:center; margin-left:auto; color:var(--muted); font-size:14px; white-space:nowrap; }
  #grid .card-main > .price-row { justify-content:flex-start; flex-wrap:nowrap; gap:6px; white-space:nowrap; }
  #grid .card-main > .price-row > *, #grid .price-year > * { flex:none; }
  #grid .card-main .price-year { margin-left:0; gap:6px; font-size:14px; }
  .card-main > .metrics { margin-top:6px; }
  .preview-text .price-year { font-size:12px; }

  @media (max-width:820px) {
    .preview-card { gap:10px; align-items:flex-start; }
    .preview-card .preview-photo-wrap { width:88px; }
    .preview-card .preview-photo { width:88px; height:100px; }
    .preview-card .preview-text { padding-right:0; }
    .preview-card .preview-text > .addr { padding-right:24px; }
    .preview-card .price-row { gap:5px; }
  }

  #sort { display:none; }
  #sortMenu { position:fixed; z-index:1800; width:240px; max-width:calc(100vw - 24px); max-height:calc(100dvh - 24px); overflow:auto; padding:8px; background:#fff; color:#222; border:1px solid var(--line); border-radius:14px; box-shadow:0 8px 28px rgba(0,0,0,.18); }
  #sortOptions { display:flex; flex-direction:column; gap:1px; }
  #sortOptions button { display:flex; justify-content:space-between; align-items:center; width:100%; min-height:38px; border:0; border-radius:8px; background:transparent; color:inherit; font:inherit; font-size:14px; text-align:left; padding:8px 10px; cursor:pointer; }
  #sortOptions button[aria-checked="true"] { background:#f1f1f1; font-weight:650; }
  #sortOptions button[aria-checked="true"]::after { content:"✓"; margin-left:8px; }
  .lot-filter { display:flex; align-items:center; gap:10px; margin-top:8px; padding:12px 10px 4px; border-top:1px solid var(--line); }
  #lotMinLabel { display:flex; align-items:center; color:#444; }
  #lotMinLabel svg { width:20px; height:20px; }
  #lotMin { flex:1; min-width:0; height:40px; padding:0 10px; border:1px solid var(--border); border-radius:8px; background:#fff; color:#222; font:inherit; font-size:16px; }
  #map .pin.unseen { background:#e31c5f; color:#fff; border:2px solid #fff; font-weight:750; box-shadow:0 0 0 1px #e31c5f,0 2px 7px rgba(0,0,0,.25); }
  #map .pin.unseen::after { content:""; position:absolute; top:-5px; right:-5px; width:10px; height:10px; box-sizing:border-box; border-radius:50%; background:#e31c5f; border:2px solid #fff; box-shadow:0 0 0 1px #e31c5f; pointer-events:none; }
  #map .pin.seen { background:#eeece9; color:#666; border-color:#c9c7c3; box-shadow:0 1px 3px rgba(0,0,0,.12); }
  #map .pin.active { background:#222; color:#fff; border:2px solid #fff; transform:translate(-50%,-50%) scale(1.18); box-shadow:0 0 0 2px #222,0 3px 10px rgba(0,0,0,.3); }
  #map .pin.est { border-style:dashed; }
</style>
</head>
<body>
<header id="header">
  <div class="top">
    <div class="brand">
      <div class="brand-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 11 9-8 9 8"/><path d="M5 10v11h14V10M10 21v-7h4v7"/></svg></div>
      <div>
        <h1>Austin homes</h1>
        <p class="sub">__UPDATED__</p>
      </div>
    </div>
    <div class="search" role="search">
      <svg class="search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>
      <input id="q" type="search" placeholder="Search address" aria-label="Search address" autocomplete="off" enterkeyhint="search">
      <button id="clearSearch" type="button" aria-label="Clear search" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
    </div>
  </div>
  <div class="filters" aria-label="Filters">
    <div class="filter-group quick-filters" role="group" aria-label="Quick filters">
      <button class="chip quick-like" id="likedFilter" type="button" aria-pressed="false" aria-label="Liked homes" title="Liked homes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v11H3V10z"/><path d="M7 10l5-8a2 2 0 0 1 2 2.4L13 9h6a2 2 0 0 1 2 2.4l-2 8A2 2 0 0 1 17 21H7"/></svg></button>
      <button class="chip quick-new" id="newFilter" type="button" aria-pressed="false" aria-label="New unviewed homes" title="New unviewed homes">NEW</button>
    </div>
    <button class="sort" id="sortBtn" type="button" aria-label="Sort and filter homes" title="Sort and filter homes" aria-haspopup="dialog" aria-expanded="false" aria-controls="sortMenu"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 4v16m-3-3 3 3 3-3M17 20V4m-3 3 3-3 3 3"/></svg></button>
    <button class="chip" id="hiddenToggle" type="button" hidden aria-pressed="false"></button>
  </div>
</header>
<div id="sortMenu" role="dialog" aria-label="Sort and filter homes" tabindex="-1" hidden>
  <select id="sort" aria-label="Sort homes" title="Sort homes" hidden>
        <option value="rating" selected>My rating</option>
        <option value="price-asc">Price, low to high</option>
        <option value="price-desc">Price, high to low</option>
        <option value="ppsf-asc">$/sqft, low to high</option>
        <option value="ppsf-desc">$/sqft, high to low</option>
        <option value="dom">Newest on market</option>
        <option value="under">Most under valued first</option>
      </select>
  <div id="sortOptions" role="radiogroup" aria-label="Sort homes"></div>
  <div class="lot-filter">
    <label for="lotMin" aria-label="Minimum lot size" title="Minimum lot size" id="lotMinLabel"></label>
    <select id="lotMin" aria-label="Minimum lot size" title="Minimum lot size">
      <option value="0">Any size</option>
      <option value="0.2">0.2+ ac</option>
      <option value="0.3">0.3+ ac</option>
      <option value="0.4" selected>0.4+ ac</option>
      <option value="0.5">0.5+ ac</option>
      <option value="0.75">0.75+ ac</option>
      <option value="1">1+ ac</option>
      <option value="2">2+ ac</option>
    </select>
  </div>
</div>

<main>
  <section id="list" aria-label="Homes">
    <div class="results-head">
      <div class="results-left">
        <h2 class="count" id="count" aria-live="polite"></h2>
      </div>
      <div class="results-actions">
        <button class="info-btn" id="restoreAllBtn" type="button" aria-label="Restore all" title="Restore all" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5"/></svg></button>
      </div>
    </div>
    <div class="grid" id="grid"></div>
    <p class="map-attrib">&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors.</p>
    <div class="empty" id="empty" hidden><h2>No homes found</h2><p id="emptyMsg">Try another address or clear the filters.</p><button class="secondary icon-reset" id="reset" type="button" aria-label="Clear filters" title="Clear filters"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 4h18l-7 8v6l-4 2v-8z"/><path d="m17 16 4 4m0-4-4 4"/></svg></button></div>
  </section>
  <aside class="map-panel" id="mapPanel" aria-label="Map of homes and schools">
    <div id="map"></div>
    <button class="fit-map" id="fitMap" type="button" title="Show all pins" aria-label="Show all pins"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5"/><circle cx="12" cy="12" r="3"/></svg></button>
    <div class="map-schools-ctrl" id="mapSchoolsCtrl">
      <button class="map-schools-btn on" id="mapSchoolsBtn" type="button" aria-expanded="false" aria-label="Schools" title="Schools">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v6c3 3 9 3 12 0v-6M22 9v7"/></svg>
      </button>
      <div class="map-schools-pop" id="mapSchoolsPop" hidden>
        <label title="Show all schools"><input type="checkbox" id="schoolsOn" aria-label="Show all schools" title="Show all schools" checked><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v6c3 3 9 3 12 0v-6M22 9v7"/></svg></label>
        <label class="alpha"><input type="checkbox" class="sg" data-g="Alpha School" checked><span class="dot"></span>Alpha School</label>
        <label class="andrew"><input type="checkbox" class="sg" data-g="St. Andrew's" checked><span class="dot"></span>St. Andrew’s</label>
        <label class="michael"><input type="checkbox" class="sg" data-g="St. Michael's" checked><span class="dot"></span>St. Michael’s</label>
      </div>
    </div>
    <div class="preview" id="preview" hidden aria-live="polite"></div>
  </aside>
</main>
<button class="view-toggle" id="viewToggle" type="button" aria-pressed="false"></button>
<div id="feedback" role="dialog" aria-label="Reasons for your vote" hidden></div>
<div class="toast" id="toast" hidden role="status" aria-live="polite">
  <span id="toastText"></span>
  <button id="toastUndo" type="button" aria-label="Undo" title="Undo"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5"/></svg></button>
</div>
<div class="overlay" id="overlay" hidden>
  <div class="detail" id="detail" role="dialog" aria-modal="true" aria-labelledby="detailTitle" tabindex="-1"></div>
</div>
<div class="overlay" id="infoOverlay" hidden>
  <div class="info-panel" id="infoPanel" role="dialog" aria-modal="true" aria-labelledby="infoTitle" tabindex="-1">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:6px">
      <h2 id="infoTitle" style="margin:0" role="img" aria-label="How My Rating works" title="How My Rating works"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg></h2>
      <button class="preview-close" style="position:static" id="closeInfo" type="button" aria-label="Close"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
    </div>
    <p>Each home is scored out of 100 across 9 weighted criteria using listing facts, TCAD records, and a visual review of the photos. Unknown facts receive a modest partial score rather than zero.</p>
    <div class="weight-list" id="weightList"></div>
    <div class="tuning-actions">
      <button type="button" class="info-btn" id="copyVotes" aria-label="Copy votes" title="Copy votes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg></button>
      <button type="button" class="info-btn" id="resetVotes" aria-label="Reset votes and ratings" title="Reset votes and ratings"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5"/></svg></button>
    </div>
    <textarea id="voteExport" aria-label="Votes export" readonly hidden></textarea>
  </div>
</div>
<div class="overlay" id="valueOverlay" hidden>
  <div class="info-panel" role="dialog" aria-modal="true" aria-labelledby="valueTitle" tabindex="-1">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:6px">
      <h2 id="valueTitle" style="margin:0" role="img" aria-label="How the value estimate works" title="How the value estimate works"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20V4m0 16h16M8 15l4-5 3 3 5-7"/><circle cx="20" cy="6" r=".5"/></svg></h2>
      <button class="preview-close" style="position:static" id="closeValue" type="button" aria-label="Close"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
    </div>
    <div id="valueInfoText"></div>
  </div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const DATA = __DATA__;
const $ = id => document.getElementById(id);
const HIDDEN_STORAGE_KEY = 'austin_homes_hidden_v1';
const VIEWED_STORAGE_KEY = 'austin_homes_viewed_v1';
function loadViewed() {
  try {
    const saved = JSON.parse(localStorage.getItem(VIEWED_STORAGE_KEY) || '[]');
    return new Set(Array.isArray(saved) ? saved : []);
  } catch (e) { return new Set(); }
}

// Consistent 1.8px inline SVG icons
const ICONS = {
  network: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="m10.8 7.2-4.6 8.6m7-8.6 4.6 8.6M7.5 18h9"/></svg>',
  car: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 11 1.5-4.5A2 2 0 0 1 8.4 5h7.2a2 2 0 0 1 1.9 1.5L19 11"/><path d="M4 11h16a1 1 0 0 1 1 1v5H3v-5a1 1 0 0 1 1-1ZM5 17v3m14-3v3M7 14h.01M17 14h.01"/></svg>',
  estimated: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20V4m0 16h16M8 15l4-5 3 3 5-7"/><circle cx="20" cy="6" r=".5"/></svg>',
  comparison: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v18M7 21h10M5 7h14M8 7l-1 0M5 7l-3 7h6L5 7Zm14 0-3 7h6l-3-7Z"/></svg>',
  asking: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12V3h9l9 9-9 9-9-9Z"/><circle cx="7.5" cy="7.5" r="1.5"/></svg>',
  appraised: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 9 9-6 9 6H3Zm1 11h16M6 12v5m4-5v5m4-5v5m4-5v5"/></svg>',
  taxRate: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m8.5 15.5 7-7"/><circle cx="9" cy="9" r=".8"/><circle cx="15" cy="15" r=".8"/></svg>',
  annualTax: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 3h14v18l-3-2-4 2-4-2-3 2V3Zm8.5 4.5H10a1.5 1.5 0 0 0 0 3h4a1.5 1.5 0 0 1 0 3h-4.5M12 6v9M9 17h6"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  bed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 20v-8a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v8"/><path d="M4 10V6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v4"/><path d="M5.5 10V8.5A1.5 1.5 0 0 1 7 7h3a1 1 0 0 1 1 1v2M13 10V8a1 1 0 0 1 1-1h3a1.5 1.5 0 0 1 1.5 1.5V10M2 16h20"/></svg>',
  bath: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12h16v3a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5v-3Zm2 0V6a2 2 0 0 1 2-2h1a2 2 0 0 1 2 2v1M7 20l-1 2m11-2 1 2"/></svg>',
  sqft: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15.5 3.5a1.5 1.5 0 0 1 2.1 0l2.9 2.9a1.5 1.5 0 0 1 0 2.1L9.3 20.7a1.5 1.5 0 0 1-2.1 0l-4-4a1.5 1.5 0 0 1 0-2.1Z"/><path d="m7 11.5 2.5 2.5m1-6 2.5 2.5m1-6 2.5 2.5"/></svg>',
  acres: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22v-7m0 0-5-2 5-10 5 10-5 2Zm-7 7h14"/></svg>',
  dom: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  garage: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10 12 4l9 6v10H3V10Zm4 10v-6h10v6M7 17h10"/></svg>',
  year: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/></svg>',
  star: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>',
  pool: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="16.5" cy="6" r="2.3"/><path d="M3 13.5c2.5-1.5 5-2.5 8.5-2.5l3.5 1.5 5.5 1M11.5 11 9.5 4.5 5 6"/><path d="M2 17c1.7 0 1.7-1 3.3-1s1.7 1 3.4 1 1.6-1 3.3-1 1.6 1 3.3 1 1.7-1 3.4-1 1.6 1 3.3 1M2 21c1.7 0 1.7-1 3.3-1s1.7 1 3.4 1 1.6-1 3.3-1 1.6 1 3.3 1 1.7-1 3.4-1 1.6 1 3.3 1"/></svg>',
  view: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 18 6-9 4 5 3-4 5 8H3Z"/></svg>',
  water: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12c2 2 4 2 6 0s4-2 6 0 4 2 6 0M2 17c2 2 4 2 6 0s4-2 6 0 4 2 6 0M2 7c2 2 4 2 6 0s4-2 6 0 4 2 6 0"/></svg>',
  cap: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v6c3 3 9 3 12 0v-6M22 9v7"/></svg>',
  map: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15m6-12v15"/></svg>',
  list: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/></svg>',
  prev: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>',
  next: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>',
  restore: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5"/></svg>',
  home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 11 9-8 9 8"/><path d="M5 10v11h14V10M10 21v-7h4v7"/></svg>',
  about: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H5v18h14V8z"/><path d="M14 3v5h5M8 12h8M8 16h6"/></svg>',
  hide: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3l18 18M10.6 6.1A10 10 0 0 1 12 6c6 0 10 6 10 6a17 17 0 0 1-3 3.5M6.2 6.2C3.8 7.8 2 12 2 12s4 6 10 6a10 10 0 0 0 5.8-2.2"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>',
  info: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/></svg>',
  move: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2v20M2 12h20M9 5l3-3 3 3M9 19l3 3 3-3M5 9l-3 3 3 3M19 9l3 3-3 3"/></svg>',
  layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 10 5-10 5L2 8z"/><path d="m2 12 10 5 10-5M2 16l10 5 10-5"/></svg>',
  unknown: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .9-1 1.7M12 17h.01"/></svg>',
  sold: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg>',
  remodel: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m13.5 12.5-8 8a1.8 1.8 0 0 1-2.5-2.5l8-8"/><path d="m8 5 3-3 10 10-3 3-5-5-2 2-3-3 2-2z"/></svg>',
  office: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="2.5" width="12" height="8.5" rx="1.2"/><path d="M12 11v4M9 15h6M2 15h20M4.5 15v6.5M19.5 15v6.5"/></svg>',
  up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v11H3V10z"/><path d="M7 10l5-8a2 2 0 0 1 2 2.4L13 9h6a2 2 0 0 1 2 2.4l-2 8A2 2 0 0 1 17 21H7"/></svg>',
  down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 14V3h4v11z"/><path d="M17 14l-5 8a2 2 0 0 1-2-2.4L11 15H5a2 2 0 0 1-2-2.4l2-8A2 2 0 0 1 7 3h10"/></svg>',
  copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg>',
  ext: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
};

function homeKey(h) {
  return ((h.address || '') + '|' + (h.zip || '')).toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
}
function loadHidden() {
  try { return new Set(JSON.parse(localStorage.getItem(HIDDEN_STORAGE_KEY) || '[]')); }
  catch (e) { return new Set(); }
}
function saveHidden(set) {
  try { localStorage.setItem(HIDDEN_STORAGE_KEY, JSON.stringify([...set])); } catch (e) {}
}

const LOT_STORAGE_KEY = 'austin_homes_min_lot_v1';
function loadMinLot() {
  try {
    const saved = localStorage.getItem(LOT_STORAGE_KEY);
    if (saved != null && saved !== '') {
      const n = Number(saved);
      if ([0, 0.2, 0.3, 0.4, 0.5, 0.75, 1, 2].includes(n)) return n;
    }
  } catch (e) {}
  return 0.4;
}
const state = {
  minLot: loadMinLot(),
  source: 'all', likedOnly: false, newOnly: false, q: '', sort: 'rating',
  selected: null, school: null, hovered: null,
  mapOpen: false, detailOpen: false, detailId: null, detailSchoolsOn: true,
  schoolsOn: true, groups: { 'Alpha School': true, "St. Andrew's": true, "St. Michael's": true },
  hidden: loadHidden(), viewed: loadViewed(), showHidden: false,
  photoIdx: {}, // homeId -> current gallery index
  suppressClickUntil: 0,
};
const mobile = window.matchMedia('(max-width:820px)');

// Bounded LRU image cache. Displayed image changes only when the latest requested photo is ready.
const decodedCache = new Map();
const MAX_CACHE = 80;
function preloadPhoto(url, priority) {
  if (!url) return null;
  if (decodedCache.has(url)) {
    const v = decodedCache.get(url);
    decodedCache.delete(url);
    decodedCache.set(url, v);
    if (priority && 'fetchPriority' in v) v.fetchPriority = priority;
    return v;
  }
  const img = new Image();
  img.decoding = 'async';
  if (priority && 'fetchPriority' in img) img.fetchPriority = priority;
  img.src = url;
  decodedCache.set(url, img);
  if (img.decode) img.decode().catch(() => {});
  if (decodedCache.size > MAX_CACHE) {
    const oldest = decodedCache.keys().next().value;
    decodedCache.delete(oldest);
  }
  return img;
}
function preloadAround(h, idx) {
  const arr = h && h.photos;
  if (!arr || arr.length <= 1) return;
  const n = arr.length;
  for (const offset of [1, 2, 3, -1]) {
    if (offset === -1 || offset < n) preloadPhoto(arr[(idx + offset + n) % n]);
  }
}

const galleryRequests = new WeakMap();
function renderingLabel(h, idx) {
  return h.renderings && idx >= 0 && h.renderings[idx]
    ? '<span class="rendering-label"' + labels('Architectural rendering, not a real photo') + '>Rendering</span>'
    : '';
}
function updateRenderingLabel(photo, h, idx) {
  if (!photo) return;
  let label = photo.querySelector('.rendering-label');
  const rendering = !!(h.renderings && h.renderings[idx]);
  if (!rendering) {
    if (label) label.remove();
  } else if (!label) {
    photo.insertAdjacentHTML('beforeend', renderingLabel(h, idx));
  }
}
function showGalleryImage(img, url) {
  if (!img || !url) return;
  const request = {};
  galleryRequests.set(img, request);
  const apply = () => {
    if (galleryRequests.get(img) !== request) return;
    img.loading = 'eager';
    if (img.getAttribute('src') !== url) img.src = url;
    img.removeAttribute('aria-busy');
  };
  const loader = preloadPhoto(url, 'high');
  if (loader.complete && loader.naturalWidth > 0) {
    apply();
    return;
  }
  img.setAttribute('aria-busy', 'true');
  const cleanup = () => {
    loader.removeEventListener('load', done);
    loader.removeEventListener('error', failed);
  };
  const done = () => { cleanup(); apply(); };
  const failed = () => {
    cleanup();
    if (decodedCache.get(url) === loader) decodedCache.delete(url);
    apply();
  };
  loader.addEventListener('load', done);
  loader.addEventListener('error', failed);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}
function money(n) { return n == null ? 'Upon request' : '$' + Number(n).toLocaleString(); }
function moneyShort(n) {
  if (n == null) return 'Ask';
  const value = Number(n);
  const a = Math.abs(value);
  const sign = value < 0 ? '\u2212' : '';
  let out;
  if (a >= 1e6 || Math.round(a / 1000) >= 1000) {
    const hundredths = Math.floor(a / 10000 + 0.5 + 1e-9);
    out = '$' + String(hundredths / 100) + 'M';
  } else if (a >= 1000) {
    out = '$' + Math.round(a / 1000) + 'K';
  } else {
    out = '$' + a.toLocaleString('en-US');
  }
  return sign + out;
}
function displayMoney(n) { return n == null ? 'Upon request' : moneyShort(n); }
function roundedPpsf(n) { return (Math.floor(Number(n) / 10 + 0.5) * 10).toLocaleString('en-US'); }

// Shorten currency in displayed prose only; DATA retains the original text.
function currencyText(value) {
  if (value == null) return '';
  const text = String(value);
  return text.replace(/\$\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?:\s*(million|thousand)\b|([MKmk])\b)?/g,
    (match, num, word, unit, offset) => {
      const suffix = (word || unit || '').toLowerCase();
      const n = Number(num.replace(/,/g, '')) * ((suffix === 'm' || suffix === 'million') ? 1e6 : (suffix === 'k' || suffix === 'thousand') ? 1000 : 1);
      const after = text.slice(offset + match.length);
      const per = /^\s*(?:(?:-|–|to|and)\s*\$\s*[\d,.]+)?\s*(?:per\s*|\/\s*)(?:sf|sq\.?\s*ft\.?|sqft|square[ -]f(?:ee|oo)t)\b/i;
      if (!suffix && per.test(after)) return '$' + roundedPpsf(n);
      return moneyShort(n);
    });
}
function displayText(value) { return currencyText(areaText(value)); }
function exactPrice(h) { return isGuess(h) ? money(h.value.estimated) : (h.price != null ? money(h.price) : (h.priceLabel || 'Upon request')); }
function listingPrice(h) {
  if (h.price != null) return displayMoney(h.price);
  return h.priceLabel ? currencyText(h.priceLabel) : 'Upon request';
}
function schoolClass(g) { return g === 'Alpha School' ? 'alpha' : g === "St. Andrew's" ? 'andrew' : 'michael'; }
function hasCoords(h) { return h.lat != null && h.lng != null; }
function haversineMi(lat1, lon1, lat2, lon2) {
  const R = 3958.7613, toRad = d => d * Math.PI / 180;
  const dLat = toRad(lat2 - lat1), dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat/2)**2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon/2)**2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function isHidden(h) { return state.hidden.has(homeKey(h)); }
function labels(label) { return ' aria-label="' + esc(label) + '" title="' + esc(label) + '"'; }
function namedIcon(icon, label, cls) {
  return '<span class="ui-icon' + (cls ? ' ' + cls : '') + '" role="img"' + labels(label) + '>' + ICONS[icon] + '</span>';
}
function sectionHead(icon, label, right) {
  return '<h3>' + namedIcon(icon, label, 'section-icon') + (right || '') + '</h3>';
}
function isNew(h) { return !!(h.isNew && !state.viewed.has(homeKey(h))); }
function newBadgeHtml(h) {
  return isNew(h) ? '<span class="badge-new" data-new-id="' + esc(h.id) + '" title="Newly added listing">NEW</span>' : '';
}
function saveViewed() {
  try { localStorage.setItem(VIEWED_STORAGE_KEY, JSON.stringify([...state.viewed])); } catch (e) {}
}
function removeNewBadges(h) {
  document.querySelectorAll('.badge-new[data-new-id]').forEach(el => {
    if (el.dataset.newId === String(h.id)) el.remove();
  });
}
function markViewed(h) {
  loadViewed().forEach(k => state.viewed.add(k));
  state.viewed.add(homeKey(h));
  saveViewed();
  removeNewBadges(h);
  syncHighlight();
}
function ppsfHtml(h) {
  if (!h.ppsf) return '';
  const label = (h.ppsfEstimated ? 'Estimated price per square foot: ' : 'Price per square foot: ') + '$' + Number(h.ppsf).toLocaleString();
  return '<span class="ppsf" role="img"' + labels(label) + '>(' + (h.ppsfEstimated ? '~' : '') + '$' + roundedPpsf(h.ppsf) + ')</span>';
}
window.addEventListener('storage', e => {
  if (e.key !== VIEWED_STORAGE_KEY) return;
  state.viewed = loadViewed();
  DATA.homes.forEach(h => { if (!isNew(h)) removeNewBadges(h); });
  syncHighlight();
});
function hiddenCount() { return DATA.homes.filter(isHidden).length; }

function displaySqft(v) {
  const n = Number(String(v).replace(/,/g, ''));
  return Number.isFinite(n) ? (Math.floor(n / 100 + 0.5) * 100).toLocaleString('en-US') : String(v);
}
function displayAcres(v) {
  const text = String(v).replace(/,/g, '').trim();
  const m = /^(\d*)(?:\.(\d+))?$/.exec(text);
  if (m && (m[1] || m[2])) {
    const frac = m[2] || '';
    let tenths = Number(m[1] || 0) * 10 + Number(frac[0] || 0);
    if (Number(frac[1] || 0) >= 5) tenths++;
    return (tenths / 10).toFixed(1);
  }
  const n = Number(text);
  return Number.isFinite(n) ? n.toFixed(1) : String(v);
}

// Round area mentions only when displaying text; stored values remain exact.
function areaText(value) {
  if (value == null) return '';
  const text = String(value);
  const unit = /(?:acres?|ac|sq\.?\s*ft\.?|sqft|square[ -]f(?:ee|oo)t|sf)\b/iy;
  const number = /\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+/g;
  const adj = /^(?:gated|private|wooded|hilly|pristine|lush|level|flat|usable|rolling|Hill|Country|waterfront|beautiful|secluded|prime|heavily|landscaped|park-like)\b[\s-]*/i;
  return text.replace(number, (match, offset) => {
    const prev = offset ? text[offset - 1] : '';
    if (prev && /[\w$.,/]/.test(prev)) return match;
    let rest = text.slice(offset + match.length);
    const eat = () => { rest = rest.replace(/^[\s+±–-]*/, ''); };
    eat();
    // Lists and ranges such as "0.35 and 0.30 acres".
    while (true) {
      const next = /^(?:(?:and|to)\s+)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)/i.exec(rest);
      if (!next) break;
      const consumed = text.length - (offset + match.length) - rest.length;
      const between = text.slice(offset + match.length, offset + match.length + consumed) + (next[0].match(/^(?:and|to)\s*/i)?.[0] || '');
      if (!/^\s*(?:,|–|-)\s*$/.test(between) && !/^\s*(?:and|to)\s*$/i.test(between)) break;
      rest = rest.slice(next[0].length);
      eat();
    }
    let count = 0;
    while (count++ < 5) {
      unit.lastIndex = 0;
      if (unit.exec(rest)) break;
      const a = adj.exec(rest);
      if (!a) break;
      rest = rest.slice(a[0].length);
    }
    unit.lastIndex = 0;
    const u = unit.exec(rest);
    if (!u) return match;
    const after = rest.slice(u[0].length);
    const before = text.slice(Math.max(0, offset - 30), offset);
    // Preserve rating and filtering thresholds.
    if (/^\s*(?:\+\s*)?(?:ac(?:res?)?\s*)?\+?\s*target/i.test(rest) ||
        /^\s*\+/.test(after) ||
        /(?:target(?:\s+of)?|threshold(?:\s+of)?|minimum(?:\s+of)?|criterion(?:\s+of)?)\s*$/i.test(before) ||
        (match === '0.75' && /(?:just under|meets|over|above|under)\s*$/i.test(before))) return match;
    return /^ac/i.test(u[0]) ? displayAcres(match) : displaySqft(match);
  });
}

// Keep elapsed days current if the visitor opens the site after the last build.
(function () {
  const parts = new Intl.DateTimeFormat('en-US', {timeZone:'America/Chicago', year:'numeric', month:'2-digit', day:'2-digit'}).formatToParts(new Date());
  const part = k => Number(parts.find(p => p.type === k).value);
  const today = Date.UTC(part('year'), part('month') - 1, part('day'));
  DATA.homes.forEach(h => {
    if (!h.listedOn) return;
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(h.listedOn);
    if (m) h.dom = Math.max(0, Math.round((today - Date.UTC(+m[1], +m[2] - 1, +m[3])) / 86400000));
  });
})();

function metricsHtml(h, compact) {
  const items = [];
  const detail = compact === 'detail';
  const add = (icon, value, label) => items.push('<span class="metric" role="img"' + labels(label) + '>' + ICONS[icon] + (value === '' ? '' : esc(value)) + '</span>');
  if (h.beds != null) add('bed', h.beds, h.beds + ' bedrooms');
  if (h.baths != null) add('bath', h.baths, h.baths + ' bathrooms' + (detail && h.bathNote ? ' (' + h.bathNote + ')' : ''));
  if (h.sqft) items.push('<span class="metric metric-sqft"><span class="sqft-base"' + a11y(displaySqft(h.sqft) + ' square feet' + (h.sqftSource ? ' (from ' + h.sqftSource + ')' : '')) + '>' + ICONS.sqft + esc(displaySqft(h.sqft)) + '</span>' + ppsfHtml(h) + '</span>');
  if (h.acres) add('acres', displayAcres(h.acres) + ' ac', displayAcres(h.acres) + ' acres');
  if (detail) {
    if (h.year) add('year', h.year, 'Year built: ' + h.year);
    if (h.remodelYear) add('remodel', h.remodelYear, 'Remodeled: ' + h.remodelYear + (h.year ? ' (built ' + h.year + ')' : ''));
  }
  if (compact === true && h.dom != null) add('dom', h.dom, h.dom + ' days on market');
  if (detail) {
    if (h.garage != null) add('garage', h.garage, h.garage + '-car garage');
    if (h.pool) add('pool', '', 'Pool');
    if (h.view) add('view', '', 'View');
    if (h.waterfront) add('water', '', 'Waterfront');
    if (h.dom != null) add('dom', h.dom, h.dom + ' days on market');
    const office = (h.ratingBreakdown || []).find(b => b.key === 'office');
    if (h.office || (office && !office.unknown && office.score > 0 && !/\bno office\b|\bwithout.*office\b/i.test(office.note || ''))) {
      add('office', '', office && office.note ? 'Office: ' + office.note : 'Office');
    }
    (h.sources || []).forEach(src => {
      const short = src === 'Austin Luxury Network' ? 'ALN' : (src === 'Unlock MLS' ? 'MLS' : src);
      add('network', short, 'Source: ' + src);
    });
  }
  return '<div class="metrics' + (detail ? ' stats' : '') + '">' + items.join('') + '</div>';
}

function yearItems(h) {
  const items = [];
  const add = (icon, value, label) => items.push('<span class="metric" role="img"' + labels(label) + '>' + ICONS[icon] + esc(value) + '</span>');
  if (h.remodelYear) add('remodel', h.remodelYear, 'Remodeled: ' + h.remodelYear + (h.year ? ' (built ' + h.year + ')' : ''));
  else if (h.year) add('year', h.year, 'Year built: ' + h.year);
  return items;
}

function moneyM(n) {
  if (n == null) return '';
  return moneyShort(n);
}
function isGuess(h) { return !!(h.priceGuess && h.value && h.value.estimated); }
function priceText(h) { return isGuess(h) ? '~' + moneyM(h.value.estimated) : listingPrice(h); }
function pinText(h) { return isGuess(h) ? '~' + moneyM(h.value.estimated) : moneyShort(h.price); }
function valueDifference(h) {
  const v = h.value;
  if (!v) return 0;
  const price = isGuess(h) ? h.value.estimated : (h.price != null ? Number(h.price) : null);
  if (price != null && Number.isFinite(price) && v.estimated != null) return price - Number(v.estimated);
  return Number(v.diff || 0);
}
function supportedValueKind(h) {
  const v = h.value;
  if (!v || isGuess(h) || !v.estimated) return 'even';
  const ratio = valueDifference(h) / Number(v.estimated);
  if (ratio > 0.02 + 1e-12) return 'over';
  if (ratio < -0.02 - 1e-12) return 'under';
  return 'even';
}
function differenceText(h) {
  return moneyShort(h.value.estimated);
}

function valueDifferenceLabel(h) {
  const d = valueDifference(h);
  const v = h.value;
  if (d === 0) return 'Asking price is equal to the estimated value of ' + money(v.estimated);
  return 'Asking price is ' + money(Math.abs(d)) + ' ' + (d > 0 ? 'over' : 'under') + ' the estimated value of ' + money(v.estimated);
}
function valueBadge(h) {
  const v = h.value;
  if (!v || v.pct == null || isGuess(h)) return '';
  const kind = supportedValueKind(h);
  return '<span class="val-badge ' + kind + '" role="img"' + labels(valueDifferenceLabel(h)) + '>' + esc(differenceText(h)) + '</span>';
}

function priceRowHtml(h, feed) {
  const years = yearItems(h);
  if (feed && h.dom != null) years.push('<span class="metric" role="img"' + labels(h.dom + ' days on market') + '>' + ICONS.dom + esc(h.dom) + '</span>');
  const year = years.length ? '<span class="price-year">' + years.join('') + '</span>' : '';
  const price = isGuess(h)
    ? '<span class="price est-price" role="group"' + labels('Estimated value: ' + exactPrice(h) + '; asking price is upon request') + '>~' + esc(moneyM(h.value.estimated)) + '</span>'
    : '<span class="price"' + (h.price != null ? a11y('Asking price: ' + exactPrice(h)) : '') + '>' + esc(listingPrice(h)) + '</span>';
  return '<div class="price-row">' + price + valueBadge(h) + year + '</div>';
}

function matchesLot(h) {
  if (!state.minLot) return true;
  if (h.acres == null || String(h.acres).trim() === '') return true;
  const acres = Number(String(h.acres).replace(/,/g, '').trim());
  if (!Number.isFinite(acres) || acres <= 0) return true;
  return acres >= state.minLot;
}
function visible() {
  const q = state.q.trim().toLowerCase();
  const rows = DATA.homes.filter(h => {
    if (!matchesLot(h)) return false;
    const hid = isHidden(h);
    if (state.showHidden ? !hid : hid) return false;
    if (state.likedOnly && !(votes[homeKey(h)] && votes[homeKey(h)].vote === 1)) return false;
    if (state.newOnly && !isNew(h)) return false;
    if (q && !(h.address + ' ' + (h.city || '') + ' ' + (h.zip || '')).toLowerCase().includes(q)) return false;
    return true;
  });
  rows.sort((a, b) => {
    if (state.sort === 'rating') return (b.rating ?? -1) - (a.rating ?? -1) || (a.sortPrice ?? 9e9) - (b.sortPrice ?? 9e9);
    if (state.sort === 'price-asc') return (a.sortPrice ?? 9e9) - (b.sortPrice ?? 9e9);
    if (state.sort === 'price-desc') return (b.sortPrice ?? -1) - (a.sortPrice ?? -1);
    if (state.sort === 'under') {
      const ua = a.value && a.value.pct != null ? a.value.pct : 9e9;
      const ub = b.value && b.value.pct != null ? b.value.pct : 9e9;
      return ua - ub;
    }
    if (state.sort === 'ppsf-asc') return (a.ppsf ?? 9e9) - (b.ppsf ?? 9e9);
    if (state.sort === 'ppsf-desc') return (b.ppsf ?? -1) - (a.ppsf ?? -1);
    if (state.sort === 'dom') return (a.dom ?? 9e9) - (b.dom ?? 9e9);
    return 0;
  });
  return rows;
}

function getIdx(id) { return state.photoIdx[id] || 0; }

function setCardPhoto(cardEl, h, newIdx) {
  const n = (h.photos || []).length;
  if (!n) return;
  const idx = ((newIdx % n) + n) % n;
  state.photoIdx[h.id] = idx;
  const photo = cardEl.querySelector('.photo');
  const img = photo && photo.querySelector('img');
  const cnt = cardEl.querySelector('.photo-counter');
  if (cnt) cnt.textContent = (idx + 1) + ' / ' + n;
  updateRenderingLabel(photo, h, idx);
  showGalleryImage(img, h.photos[idx]);
  preloadAround(h, idx);
}

function cardHtml(h, i) {
  const photos = h.photos || [];
  const idx = getIdx(h.id) % Math.max(1, photos.length);
  const src = photos[idx] || h.photo;
  const ratingBadge = h.rating != null
    ? '<span class="rating-pill" title="My rating ' + h.rating + ' out of 100" aria-label="Rating ' + h.rating + ' out of 100">' + ICONS.star + h.rating + '</span>'
    : '';
  const newBadge = newBadgeHtml(h);
  const actionBtn = state.showHidden
    ? '<button class="restore-btn" type="button" data-action="restore" data-id="' + esc(h.id) + '" aria-label="Restore ' + esc(h.address) + '" title="Restore home">' + ICONS.restore + '</button>'
    : '<button class="hide-btn" type="button" data-action="hide" data-id="' + esc(h.id) + '" aria-label="Hide ' + esc(h.address) + '" title="Hide home">' + ICONS.close + '</button>';
  const navBtns = photos.length > 1
    ? '<button class="photo-nav prev" type="button" data-action="prev" data-id="' + esc(h.id) + '" aria-label="Previous photo">' + ICONS.prev + '</button>'
      + '<button class="photo-nav next" type="button" data-action="next" data-id="' + esc(h.id) + '" aria-label="Next photo">' + ICONS.next + '</button>'
      + '<span class="photo-counter">' + (idx + 1) + ' / ' + photos.length + '</span>'
    : '';
  return '<article class="card' + (state.selected === h.id ? ' sel' : '') + '" data-id="' + esc(h.id) + '" tabindex="0">' +
    '<div class="photo" data-photo-id="' + esc(h.id) + '">' +
      (src ? '<img src="' + esc(src) + '" alt="' + esc(h.address) + '" draggable="false" loading="' + (i < 4 ? 'eager' : 'lazy') + '" decoding="async">' : ('<div class="photo-empty">' + namedIcon('home', 'No photo') + '</div>')) +
      '<div class="badges-tl">' + ratingBadge + voteHtml(h) + newBadge + '</div>' +
      renderingLabel(h, idx) +
      actionBtn + navBtns +
    '</div>' +
    '<div class="card-body">' +
      '<div class="card-main">' +
        '<span class="addr">' + esc(h.address) + '</span>' +
        priceRowHtml(h, true) +
        metricsHtml(h, false) +
      '</div>' +
      (h.miniMap ? '<span class="card-map" tabindex="0" role="button" aria-label="Open map and schools" title="Open map and schools"><img src="' + esc(h.miniMap) + '" alt="" loading="lazy" decoding="async" draggable="false"></span>' : '') +
    '</div>' +
  '</article>';
}

// Handle touch taps on release so every tap registers without waiting for a synthesized click.
function attachSwipe(photoEl, getHome, onSwitch) {
  const controls = 'button, a, input, select, textarea, [role="button"]';
  const isFeed = !photoEl.classList.contains('detail-photo');
  function isControl(target) {
    const c = target && target.closest ? target.closest(controls) : null;
    return !!c && photoEl.contains(c);
  }
  let touch = null, mouse = null;
  let ignoreClickUntil = 0;

  function direction(x) {
    const rect = photoEl.getBoundingClientRect();
    if (!rect.width) return 0;
    const pos = (x - rect.left) / rect.width;
    const side = isFeed ? 0.40 : 0.33;
    return pos < side ? -1 : pos >= 1 - side ? 1 : 0;
  }
  function swipe(delta) {
    onSwitch(delta);
  }

  photoEl.addEventListener('touchstart', e => {
    if (isControl(e.target)) { touch = null; return; }
    const t = e.changedTouches[0];
    if (e.touches.length > 1) {
      // A second finger cancels pinch gestures; neither finger should become a tap.
      if (touch) touch.cancelled = true;
      return;
    }
    touch = { id:t.identifier, x:t.clientX, y:t.clientY, dx:0, dy:0, max:0, swiped:false, cancelled:false };
    ignoreClickUntil = 0;
    const h = getHome();
    if (h) preloadAround(h, getIdx(h.id));
  }, { passive:true });

  photoEl.addEventListener('touchmove', e => {
    if (!touch || touch.cancelled) return;
    const t = Array.from(e.changedTouches).find(t => t.identifier === touch.id);
    if (!t) return;
    touch.dx = t.clientX - touch.x;
    touch.dy = t.clientY - touch.y;
    touch.max = Math.max(touch.max, Math.hypot(touch.dx, touch.dy));
    if (!touch.swiped && Math.abs(touch.dx) > 10 && Math.abs(touch.dx) > Math.abs(touch.dy) * 1.15) {
      if (e.cancelable) e.preventDefault();
      if (Math.abs(touch.dx) >= 28) {
        touch.swiped = true;
        swipe(touch.dx < 0 ? 1 : -1);
      }
    }
  }, { passive:false });

  photoEl.addEventListener('touchend', e => {
    if (!touch) return;
    const t = Array.from(e.changedTouches).find(t => t.identifier === touch.id);
    if (!t) return;
    const g = touch;
    touch = null;
    g.dx = t.clientX - g.x;
    g.dy = t.clientY - g.y;
    g.max = Math.max(g.max, Math.hypot(g.dx, g.dy));

    const consume = () => {
      if (e.cancelable) e.preventDefault();
      e.stopPropagation();
      ignoreClickUntil = Date.now() + 800;
    };

    if (g.cancelled) { consume(); return; }
    if (g.swiped) { consume(); return; }

    const h = getHome();
    if (!h) return;
    if (Math.abs(g.dx) >= 22 && Math.abs(g.dx) > Math.abs(g.dy) * 1.15) {
      consume();
      swipe(g.dx < 0 ? 1 : -1);
      return;
    }
    if (g.max <= 20) {
      if (!$('feedback').hidden) {
        consume();
        closeFeedback();
        return;
      }
      const dir = direction(g.x);
      const multi = h.photos && h.photos.length > 1;
      if (multi && dir) {
        consume();
        onSwitch(dir);
      } else if (isFeed) {
        consume();
        launchDetail(h.id);
      } else {
        consume();
      }
      return;
    }
    // A vertical or otherwise larger movement is never a tap.
    ignoreClickUntil = Date.now() + 500;
  }, { passive:false });

  photoEl.addEventListener('touchcancel', () => {
    touch = null;
    ignoreClickUntil = Date.now() + 500;
  });

  photoEl.addEventListener('pointerdown', e => {
    if (e.pointerType === 'touch') return;
    ignoreClickUntil = 0;
    mouse = { x:e.clientX, y:e.clientY, moved:false };
  });
  photoEl.addEventListener('pointermove', e => {
    if (e.pointerType !== 'touch' && mouse && Math.hypot(e.clientX - mouse.x, e.clientY - mouse.y) > 10) mouse.moved = true;
  });

  photoEl.addEventListener('click', e => {
    if (isControl(e.target)) return;
    if (Date.now() < ignoreClickUntil || e.pointerType === 'touch') {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const g = mouse;
    mouse = null;
    if (g && g.moved) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const h = getHome();
    if (!h || !h.photos || h.photos.length <= 1) return;
    const dir = direction(e.clientX);
    if (dir) {
      e.preventDefault();
      e.stopPropagation();
      onSwitch(dir);
    }
  });
  photoEl.addEventListener('dblclick', e => {
    if (!isControl(e.target)) e.preventDefault();
  });
}

// Keep preload observation active so returning to a card warms the photos again.
const cardObserver = ('IntersectionObserver' in window) ? new IntersectionObserver(entries => {
  entries.forEach(en => {
    if (!en.isIntersecting) return;
    const id = en.target.dataset.id;
    const h = DATA.homes.find(x => x.id === id);
    if (h) preloadAround(h, getIdx(id));
  });
}, { rootMargin: '250px 0px' }) : null;

// Hide / Restore + Undo Toast
let toastTimer = null, lastHiddenHome = null;
function showToast(msg, undoHome) {
  lastHiddenHome = undoHome;
  $('toastText').textContent = msg;
  $('toastUndo').hidden = !undoHome;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; lastHiddenHome = null; }, 5000);
}
let undoRestoreNew = false;
function hideHome(id) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  undoRestoreNew = !state.viewed.has(homeKey(h));
  markViewed(h);
  state.hidden.add(homeKey(h));
  saveHidden(state.hidden);
  if (state.selected === id) clearPreview();
  if (state.detailOpen && state.detailId === id) requestCloseDetail();
  render(false);
  showToast(h.address, h);
  $('toastText').insertAdjacentHTML('afterbegin', ICONS.hide);
  $('toastText').setAttribute('aria-label', 'Hidden ' + h.address);
  $('toastText').title = 'Hidden ' + h.address;
}
function restoreHome(id) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  state.hidden.delete(homeKey(h));
  saveHidden(state.hidden);
  if (state.showHidden && hiddenCount() === 0) state.showHidden = false;
  if (state.detailOpen && state.detailId === id) openDetail(id);
  render(false);
  showToast(h.address, null);
  $('toastText').insertAdjacentHTML('afterbegin', ICONS.restore);
  $('toastText').setAttribute('aria-label', 'Restored ' + h.address);
  $('toastText').title = 'Restored ' + h.address;
}
$('toastUndo').addEventListener('click', () => {
  if (lastHiddenHome) {
    const h = lastHiddenHome;
    $('toast').hidden = true;
    lastHiddenHome = null;
    if (undoRestoreNew) {
      state.viewed.delete(homeKey(h));
      saveViewed();
    }
    undoRestoreNew = false;
    restoreHome(h.id);
    syncHighlight();
  }
});
$('restoreAllBtn').addEventListener('click', () => {
  state.hidden.clear();
  saveHidden(state.hidden);
  state.showHidden = false;
  render(true);
});

// Main Leaflet Map
let map = null, homeLayer = null, schoolLayer = null, detailMap = null;
const homeMarkers = new Map();
let schoolMarkers = [];
if (typeof L !== 'undefined') {
  map = L.map('map', { zoomControl: true }).setView([30.292, -97.812], 12);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap', maxZoom: 19 }).addTo(map);
  homeLayer = L.layerGroup().addTo(map);
  schoolLayer = L.layerGroup().addTo(map);
  map.on('click', () => { clearPreview(); $('mapSchoolsPop').hidden = true; $('mapSchoolsBtn').setAttribute('aria-expanded', 'false'); });
}

function markerIcon(html, className) { return L.divIcon({ className, html, iconSize:[0,0], iconAnchor:[0,0] }); }
function syncHighlight() {
  homeMarkers.forEach((m, id) => {
    const active = id === state.selected || id === state.hovered;
    const el = m.getElement();
    const h = DATA.homes.find(x => x.id === id);
    const seen = !!h && state.viewed.has(homeKey(h));
    if (el) {
      const pin = el.querySelector('.pin');
      pin.classList.toggle('active', active);
      pin.classList.toggle('seen', seen);
      pin.classList.toggle('unseen', !seen);
    }
    m.setZIndexOffset(active ? 2000 : seen ? 0 : 600);
  });
  schoolMarkers.forEach(({marker, school}) => {
    const el = marker.getElement();
    if (el) el.querySelector('.spin').classList.toggle('active', state.school === school.id);
  });
  document.querySelectorAll('.card').forEach(c => c.classList.toggle('sel', c.dataset.id === state.selected));
}
function hover(id) { if (state.hovered !== id) { state.hovered = id; syncHighlight(); } }
function drawHomes(rows) {
  if (!map) return;
  homeLayer.clearLayers();
  homeMarkers.clear();
  rows.forEach(h => {
    if (!hasCoords(h)) return;
    const m = L.marker([h.lat, h.lng], {
      icon: markerIcon('<span class="pin' + (isGuess(h) ? ' est' : '') + '"' + a11y(h.address + ', ' + (isGuess(h) ? 'Estimated value: ' + exactPrice(h) + ' (asking price upon request)' : 'Asking price: ' + exactPrice(h))) + '>' + esc(pinText(h)) + '' + '</span>', 'home-marker'),
      title: h.address + ', ' + (isGuess(h) ? 'Estimated value: ' + exactPrice(h) + ' (upon request)' : exactPrice(h)),
      keyboard: true
    }).addTo(homeLayer);
    m.on('click', () => showHomePreview(h.id));
    m.on('mouseover', () => hover(h.id));
    m.on('mouseout', () => hover(null));
    homeMarkers.set(h.id, m);
  });
  syncHighlight();
}
function visibleSchools() { return state.schoolsOn ? DATA.schools.filter(s => state.groups[s.group]) : []; }
function drawSchools() {
  if (!map) return;
  schoolLayer.clearLayers();
  schoolMarkers = [];
  visibleSchools().forEach(s => {
    const m = L.marker([s.lat, s.lng], {
      icon: markerIcon('<span class="spin ' + schoolClass(s.group) + '">' + ICONS.cap + '</span>', 'school-marker'),
      title: s.name, zIndexOffset: 500, keyboard: true
    }).addTo(schoolLayer);
    m.on('click', () => showSchoolPreview(s.id));
    schoolMarkers.push({ marker: m, school: s });
  });
  syncHighlight();
}
function fitMap() {
  if (!map || $('map').clientWidth === 0) return;
  const bounds = visible().filter(hasCoords).map(h => [h.lat, h.lng]);
  visibleSchools().forEach(s => bounds.push([s.lat, s.lng]));
  if (!bounds.length) return;
  map.invalidateSize({ pan: false });
  map.fitBounds(bounds, { paddingTopLeft: [40, mobile.matches ? 80 : 60], paddingBottomRight: [40, mobile.matches ? 100 : 48], maxZoom: 15, animate: false });
}
function clearPreview() {
  state.selected = null; state.school = null;
  $('preview').hidden = true; $('preview').innerHTML = '';
  syncHighlight();
}
function closePreviewButton() { return '<button class="preview-close" id="closePreview" type="button" aria-label="Close preview">' + ICONS.close + '</button>'; }
function showHomePreview(id) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  state.selected = id; state.school = null;
  $('preview').innerHTML =
    '<button class="preview-card" type="button" id="previewCard">' +
    '<span class="preview-photo-wrap">' + (h.photo ? '<img class="preview-photo" src="' + esc(h.photo) + '" alt="' + esc(h.address) + '">' : '<span class="preview-photo"></span>') + newBadgeHtml(h) + renderingLabel(h, (h.photos || []).indexOf(h.photo)) + '</span>' +
    '<span class="preview-text"><span class="addr">' + esc(h.address) + '</span>' + priceRowHtml(h) + metricsHtml(h, true) + '</span></button>' +
    closePreviewButton();
  $('preview').hidden = false;
  $('previewCard').addEventListener('click', () => launchDetail(h.id));
  $('closePreview').addEventListener('click', clearPreview);
  syncHighlight();
}
function showSchoolPreview(id) {
  const s = DATA.schools.find(x => x.id === id);
  if (!s) return;
  state.selected = null; state.school = id;
  $('preview').innerHTML = '<div class="school-preview ' + schoolClass(s.group) + '"><span class="school-symbol">' + ICONS.cap + '</span><div><strong>' + esc(s.name) + '</strong><p>' + esc(s.address) + '</p></div></div>' + closePreviewButton();
  $('preview').hidden = false;
  $('closePreview').addEventListener('click', clearPreview);
  syncHighlight();
}

// Detail View (full-res instant swipe gallery, rating breakdown, TCAD tax box, cooperative mini-map + school distances)
function destroyDetailMap() {
  if (detailMap) { try { detailMap.remove(); } catch (e) {} detailMap = null; }
}
function initDetailMap(h) {
  destroyDetailMap();
  if (typeof L === 'undefined' || !hasCoords(h)) return;
  const el = $('detailMap');
  if (!el) return;
  detailMap = L.map(el, {
    zoomControl: true, scrollWheelZoom: false, dragging: false, touchZoom: false, doubleClickZoom: false, boxZoom: false
  }).setView([h.lat, h.lng], 13);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap', maxZoom: 19 }).addTo(detailMap);
  L.marker([h.lat, h.lng], {
    icon: markerIcon('<span class="pin active' + (isGuess(h) ? ' est' : '') + '"' + a11y(h.address + ', ' + (isGuess(h) ? 'Estimated value: ' + exactPrice(h) + ' (asking price upon request)' : 'Asking price: ' + exactPrice(h))) + '>' + esc(pinText(h)) + '' + '</span>', 'home-marker'),
    zIndexOffset: 2000
  }).addTo(detailMap);
  const dSchoolLayer = L.layerGroup().addTo(detailMap);
  function renderDetailSchools() {
    dSchoolLayer.clearLayers();
    if (!state.detailSchoolsOn) return;
    DATA.schools.forEach(s => {
      L.marker([s.lat, s.lng], {
        icon: markerIcon('<span class="spin ' + schoolClass(s.group) + '">' + ICONS.cap + '</span>', 'school-marker'),
        title: s.name
      }).bindTooltip(s.name, { direction: 'top', offset: [0, -14] }).addTo(dSchoolLayer);
    });
  }
  renderDetailSchools();
  const tog = $('detailSchoolsToggle');
  if (tog) {
    tog.checked = state.detailSchoolsOn;
    tog.addEventListener('change', () => { state.detailSchoolsOn = tog.checked; renderDetailSchools(); });
  }
  const cover = $('dmapCover');
  if (cover) {
    cover.addEventListener('click', () => {
      cover.hidden = true;
      detailMap.dragging.enable();
      detailMap.touchZoom.enable();
      detailMap.doubleClickZoom.enable();
    });
  }
  setTimeout(() => { if (detailMap) detailMap.invalidateSize({ pan: false }); }, 80);
}

function fmtMonth(iso) {
  if (!iso) return '';
  const m = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const p = String(iso).split('-');
  return p.length >= 2 ? m[Number(p[1]) - 1] + ' ' + p[0] : iso;
}
function a11y(label) {
  return ' role="group" aria-label="' + esc(label) + '" title="' + esc(label) + '"';
}
function iconValue(cls, icon, label, value, suffix, display) {
  const shown = display === undefined ? value : display;
  const year = suffix != null && suffix !== '' ? '<span class="value-year">' + esc(suffix) + '</span>' : '';
  return '<div class="' + cls + ' icon-value"' + a11y(label + ': ' + value + (year ? ' (' + suffix + ')' : '')) + '>' +
    ICONS[icon] + '<span class="icon-value-text">' + esc(shown) + '</span>' + year + '</div>';
}

function valueSectionHtml(h) {
  const v = h.value;
  if (!v) return '';
  const guess = isGuess(h);
  let diffHtml;
  if (guess) {
    diffHtml = '<div>' + iconValue('value-v', 'asking', 'Asking price: upon request', '?') + '</div>';
  } else if (v.pct != null) {
    const kind = supportedValueKind(h);
    const label = valueDifferenceLabel(h);
    diffHtml = '<div class="value-v detail-diff ' + kind + '" role="img"' + labels(label) + '>' + ICONS.comparison + '<span>' + esc(differenceText(h)) + '</span></div>';
  } else {
    diffHtml = '';
  }
  const comps = (v.comps || []).map(c => {
    const name = c.url ? '<a href="' + esc(c.url) + '" target="_blank" rel="noopener noreferrer">' + esc(c.address) + '</a>' : esc(c.address);
    const bits = [];
    if (c.soldDate) bits.push('<span class="comp-bit" role="group"' + labels('Sold ' + fmtMonth(c.soldDate)) + '>' + ICONS.sold + esc(fmtMonth(c.soldDate)) + '</span>');
    if (c.lastListPrice) bits.push('<s class="comp-bit comp-list"' + a11y('Last list price: ' + money(c.lastListPrice)) + '>' + esc(displayMoney(c.lastListPrice)) + '</s>');
    if (c.estSalePrice) bits.push('<span class="comp-bit comp-sale"' + a11y('Estimated sale price: ' + money(c.estSalePrice)) + '>~' + esc(displayMoney(c.estSalePrice)) + '</span>');
    if (c.sqft) bits.push('<span class="comp-bit"' + a11y(displaySqft(c.sqft) + ' square feet') + '>' + ICONS.sqft + esc(displaySqft(c.sqft)) + '</span>');
    if (c.acres) bits.push('<span class="comp-bit"' + a11y(displayAcres(c.acres) + ' acres') + '>' + ICONS.acres + esc(displayAcres(c.acres)) + ' ac</span>');
    return '<div class="comp"><div class="comp-top"><span>' + name + '</span></div><div class="comp-sub comp-facts">' + bits.join('') + '</div>' + (c.note ? '<div class="comp-sub">' + esc(displayText(c.note)) + '</div>' : '') + '</div>';
  }).join('');
  const confidence = v.confidence === 'high' ? 'High' : v.confidence === 'medium' ? 'Medium' : 'Low';
  const level = v.confidence === 'high' ? 3 : v.confidence === 'medium' ? 2 : 1;
  const confidenceIcon = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
    [0,1,2].map(i => '<rect x="' + (3 + i * 7) + '" y="' + (15 - i * 6) + '" width="4" height="' + (6 + i * 6) + '" rx="1" opacity="' + (i < level ? '1' : '.22') + '"/>').join('') + '</svg>';
  return sectionHead('estimated', 'Value estimate') +
    '<div class="value-card">' +
      '<div class="value-grid">' +
        '<div>' + iconValue('value-v', 'estimated', 'Estimated value', money(v.estimated), null, displayMoney(v.estimated)) + '</div>' +
        diffHtml +
      '</div>' +
      '<p class="value-why">' + esc(displayText(v.rationale)) + '</p>' +
      '<div class="value-meta"><span class="value-conf" role="img"' + labels('Confidence: ' + confidence) + '>' + confidenceIcon + '</span>' +
      '</div>' +
      (comps ? '<div class="comps"><div class="value-k" style="margin-top:10px">' + namedIcon('home', 'Comparable closed sales. Texas does not disclose sale prices; struck-through = last list price; ~ = estimated sale price.') + '</div>' + comps + '</div>' : '') +
      '<div class="detail-info-end">' +
      '<button type="button" class="info-btn detail-value-info" data-value-info' + labels('How the value estimate works') + '>' + ICONS.info + '</button>' +
      '</div>' +
    '</div>';
}

function detailHtml(h) {
  const photos = h.photos || [];
  const idx = getIdx(h.id) % Math.max(1, photos.length);
  const src = photos[idx] || h.photo;
  const hiddenNow = isHidden(h);
  const hideBtnHtml = hiddenNow
    ? '<button class="detail-hide-btn" id="detailHideBtn" type="button"' + labels('Restore home') + '>' + ICONS.restore + '</button>'
    : '<button class="detail-hide-btn" id="detailHideBtn" type="button"' + labels('Hide home') + '>' + ICONS.hide + '</button>';

  // Rating breakdown
  let ratingSection = '';
  if (h.rating != null && h.ratingBreakdown && h.ratingBreakdown.length) {
    ratingSection = '<h3>' + namedIcon('star', 'My rating', 'section-icon') + '<span class="rating-big" title="My rating: ' + h.rating + ' out of 100">' + h.rating + ' / 100</span></h3>' +
      '<div class="breakdown">' + h.ratingBreakdown.map(b => {
        const pct = Math.round((b.score / b.max) * 100);
        return '<div class="br-row"><div class="br-top"><span>' + esc(b.label) + (b.unknown ? '<span class="unk-badge" role="img"' + labels('Unknown') + '>' + ICONS.unknown + '</span>' : '') + '</span><span>' + b.score + ' / ' + b.max + '</span></div>' +
          '<div class="br-bar"><div class="br-fill" style="width:' + pct + '%"></div></div>' +
          '<div class="br-note">' + esc(displayText(b.note)) + '</div></div>';
      }).join('') + '</div>' + '<div class="detail-info-end"><button type="button" class="info-btn detail-rating-info" data-rating-info' + labels('How rating works') + '>' + ICONS.info + '</button></div>';
  }
  if (!ratingSection) ratingSection = '<div class="detail-info-end"><button type="button" class="info-btn detail-rating-info" data-rating-info' + labels('How rating works') + '>' + ICONS.info + '</button></div>';

  // Tax section
  let taxSection = sectionHead('annualTax', 'Property tax (Travis CAD)');
  if (h.tax && h.tax.appraised != null) {
    const t = h.tax;
    const mktNote = (t.market && t.market !== t.appraised) ? '<div class="tax-note">' + iconValue('parcel-v', 'estimated', 'Travis CAD market value (appraised value reflects cap/limitation)', money(t.market), null, displayMoney(t.market)) + '</div>' : '';
    const landNote = t.landOnly ? '<div class="tax-note">Appraised as land only (new construction / tear-down lot).</div>' : '';
    let unitsHtml = (t.units && t.units.length)
      ? '<div class="tax-units">' + t.units.map(u => '<div class="tax-unit"><span>' + esc(u.name) + '</span><span>' + Number(u.rate).toFixed(4) + '%</span></div>').join('') + '</div>'
      : '';
    let combinedNote = '';
    if (t.combined && t.parcels && t.parcels.length) {
      combinedNote = '<div class="combined-note"' + a11y(t.combinedLabel || ('Combined value of ' + t.parcels.length + ' Travis CAD parcels')) + '>' + ICONS.layers + esc(t.parcels.length) + '</div>';
      unitsHtml = '<div class="tax-units">' + t.parcels.map(p =>
        '<div style="margin-bottom:8px"><div class="tax-unit"><strong>' + esc(p.situs) + ' (Parcel ' + esc(p.pid) + ')</strong></div>' +
        '<div class="parcel-values">' +
          iconValue('parcel-v', 'appraised', 'Appraised value', money(p.appraisedValue), null, displayMoney(p.appraisedValue)) +
          iconValue('parcel-v', 'taxRate', 'Total tax rate', p.totalTaxRate ? Number(p.totalTaxRate).toFixed(4) + '%' : 'Unavailable') +
        '</div>' +
        (p.taxingUnits || []).map(u => '<div class="tax-unit" style="padding-left:10px"><span>' + esc(u.name) + '</span><span>' + Number(u.rate).toFixed(4) + '%</span></div>').join('') +
        '</div>'
      ).join('') + '</div>';
    }
    if (t.mixedTaxRates) {
      combinedNote += '<div class="tax-note">These parcels have different tax rates. The combined rate is weighted by the appraised value of each parcel. Estimated annual tax adds together the tax calculated for each parcel.</div>';
    }
    if (t.matchNote) {
      combinedNote += '<div style="font-size:12px;color:#666;margin-bottom:10px">' + esc(displayText(t.matchNote)) + '</div>';
    }
    if (t.ownershipCombined) {
      combinedNote += '<div style="font-size:12px;color:#666;margin-bottom:10px">Whole-property value across all ownership shares.</div>';
    }
    taxSection += '<div class="tax-card">' + landNote + mktNote + combinedNote +
      '<div class="tax-grid">' +
        iconValue('tax-v', 'appraised', (t.combined ? 'Combined ' : '') + 'Appraised value', money(t.appraised), t.year, displayMoney(t.appraised)) +
        iconValue('tax-v', 'taxRate', (t.mixedTaxRates ? 'Weighted ' : '') + 'Total tax rate', t.rate ? Number(t.rate).toFixed(4) + '%' : 'Unavailable', t.year) +
        iconValue('tax-v', 'annualTax', 'Estimated annual tax (pre-exemptions)', t.estAnnual ? money(t.estAnnual) + '/yr' : 'Unavailable', null, t.estAnnual ? displayMoney(t.estAnnual) + '/yr' : 'Unavailable') +
      '</div>' + unitsHtml + '</div>';
  } else {
    taxSection += '<div class="tax-card"><div class="br-note">Appraisal and tax rate unavailable from Travis CAD.</div></div>';
  }

  // Location mini-map + school distances
  let mapSection = '';
  if (hasCoords(h)) {
    const dists = DATA.schools.map(s => {
      const route = (h.schoolDrives || {})[String(s.id || s.name)];
      if (route && route.driving === true && Number.isFinite(route.minutes)) return { s, minutes: route.minutes, driving: true };
      const miles = route && Number.isFinite(route.miles) ? route.miles : haversineMi(h.lat, h.lng, s.lat, s.lng);
      // Approximate fallback: 1.3 road factor at 30 mph.
      return { s, minutes: miles * 1.3 / 30 * 60, driving: false };
    }).sort((a, b) => a.minutes - b.minutes);
    mapSection = sectionHead('map', 'Location & schools', '<label class="dmap-toggle" title="Show schools"><input type="checkbox" id="detailSchoolsToggle" aria-label="Show schools" title="Show schools" checked>' + ICONS.cap + '</label>') +
      '<div class="dmap-wrap"><div class="dmap" id="detailMap"></div><button class="dmap-cover" id="dmapCover" type="button"' + labels('Tap map to interact') + '><span>' + ICONS.move + '</span></button></div>' +
      '<div class="school-dists">' + dists.map(d => {
        const minutes = Math.max(1, Math.round(d.minutes));
        const label = d.driving ? 'Driving time to ' + d.s.name + ': ' + minutes + ' minutes' : 'Approximate driving time to ' + d.s.name + ': ' + minutes + ' minutes; driving route unavailable';
        return '<div class="sdist ' + schoolClass(d.s.group) + '"><span class="sdist-name"><i class="dot"></i>' + esc(d.s.name) + '</span><span class="sdist-mi' + (d.driving ? '' : ' approximate') + '"' + a11y(label) + '>' + ICONS.car + '<span>' + (d.driving ? '' : '≈') + minutes + ' min</span></span></div>';
      }
      ).join('') + '</div>';
  }

  function shortSource(src) { return src === 'Austin Luxury Network' ? 'ALN' : (src === 'Unlock MLS' ? 'MLS' : src); }
  const links = (h.urls || []).map(u => '<a class="source-link" href="' + esc(u.href) + '" target="_blank" rel="noopener noreferrer"' + labels(u.label) + '>' + esc(shortSource(u.label)) + ICONS.ext + '</a>').join('');
  const navBtns = photos.length > 1
    ? '<button class="photo-nav prev" id="dPrev" type="button" aria-label="Previous photo">' + ICONS.prev + '</button>'
      + '<button class="photo-nav next" id="dNext" type="button" aria-label="Next photo">' + ICONS.next + '</button>'
      + '<span class="photo-counter" id="dCounter">' + (idx + 1) + ' / ' + photos.length + '</span>'
    : '';

  return '<div class="detail-bar"><button class="circle-close" id="closeDetail" type="button" aria-label="Close details">' + ICONS.close + '</button>' + hideBtnHtml + '</div>' +
    '<div class="photo detail-photo" id="detailPhoto">' +
      (src ? '<img id="detailImg" src="' + esc(src) + '" alt="' + esc(h.address) + '" draggable="false">' : ('<div class="photo-empty">' + namedIcon('home', 'No photo') + '</div>')) +
      '<div class="badges-tl">' + (h.rating != null ? '<span class="rating-pill">' + ICONS.star + h.rating + '</span>' : '') + voteHtml(h) + '</div>' +
      renderingLabel(h, idx) +
      navBtns +
    '</div>' +
    '<div class="detail-content">' +
      '<h2 id="detailTitle">' + esc(h.address) + '</h2>' +
      '<div class="detail-sub">' + esc([h.city, h.zip].filter(Boolean).join(', TX ')) + '</div>' +
      '<div class="detail-price-row">' +
        '<div><div>' + (isGuess(h)
          ? '<span class="detail-price" role="group"' + labels('Asking price upon request. The price shown is the comps-based estimate: ' + exactPrice(h) + '.') + '>~' + esc(moneyM(h.value.estimated)) + '</span>'
          : '<span class="detail-price"' + (h.price != null ? a11y('Asking price: ' + exactPrice(h)) : '') + '>' + esc(listingPrice(h)) + '</span>') + '</div>' +
        '</div>' +
      '</div>' +
      metricsHtml(h, 'detail') +
      (h.desc ? sectionHead('about', 'About this home') + '<p class="description">' + esc(displayText(h.desc)) + '</p>' : '') +
      ratingSection +
      taxSection +
      mapSection +
      valueSectionHtml(h) +
      (links ? '<div class="source-links">' + links + '</div>' : '') +
    '</div>';
}

let detailReturnFocus = null;
document.addEventListener('keydown', e => {
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('#grid .card-map')) {
    e.preventDefault();
    e.stopPropagation();
    const c = e.target.closest('.card');
    if (c) launchDetail(c.dataset.id, true);
  }
});
function openDetail(id, toMap) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  detailReturnFocus = document.activeElement;
  state.detailId = id;
  state.detailOpen = true;
  state.hovered = null;
  markViewed(h);
  $('detail').innerHTML = detailHtml(h);
  $('overlay').hidden = false;
  $('detail').scrollTop = 0;
  syncView();
  preloadAround(h, getIdx(id));

  function stepDetail(delta) {
    const n = (h.photos || []).length;
    if (n <= 1) return;
    const next = (((getIdx(h.id) + delta) % n) + n) % n;
    state.photoIdx[h.id] = next;
    const img = $('detailImg');
    const cnt = $('dCounter');
    if (cnt) cnt.textContent = (next + 1) + ' / ' + n;
    updateRenderingLabel($('detailPhoto'), h, next);
    showGalleryImage(img, h.photos[next]);
    const card = document.querySelector('.card[data-id="' + CSS.escape(h.id) + '"]');
    if (card) setCardPhoto(card, h, next);
    preloadAround(h, next);
  }
  if ($('dPrev')) $('dPrev').addEventListener('click', e => { e.stopPropagation(); stepDetail(-1); });
  if ($('dNext')) $('dNext').addEventListener('click', e => { e.stopPropagation(); stepDetail(1); });
  attachSwipe($('detailPhoto'), () => h, stepDetail);

  $('closeDetail').addEventListener('click', () => requestCloseDetail());
  $('detailHideBtn').addEventListener('click', () => {
    if (isHidden(h)) restoreHome(h.id);
    else hideHome(h.id);
  });
  initDetailMap(h);
  $('closeDetail').focus({ preventScroll: true });
  if (toMap) jumpDetailToMap();
}
function jumpDetailToMap() {
  const detail = $('detail');
  const wrap = detail.querySelector('.dmap-wrap');
  if (!wrap) return;
  const heading = wrap.previousElementSibling;
  const target = heading && heading.tagName === 'H3' ? heading : wrap;
  const bar = detail.querySelector('.detail-bar');
  const offset = (bar ? bar.getBoundingClientRect().height : 0) + 8;
  detail.scrollTo({
    top: detail.scrollTop + target.getBoundingClientRect().top - detail.getBoundingClientRect().top - detail.clientTop - offset,
    behavior: 'instant'
  });
  if (detailMap) detailMap.invalidateSize({ pan: false });
}
function closeDetail() {
  if (!state.detailOpen) return;
  if (typeof feedbackId !== 'undefined' && feedbackId != null && feedbackId === state.detailId && !$('feedback').hidden) {
    closeFeedback();
  }
  if (state.newOnly) setTimeout(() => { if (state.newOnly) render(false); }, 0);
  destroyDetailMap();
  state.detailOpen = false;
  state.detailId = null;
  $('overlay').hidden = true;
  $('detail').innerHTML = '';
  syncView();
  if (detailReturnFocus && document.contains(detailReturnFocus)) detailReturnFocus.focus({ preventScroll: true });
}
function requestCloseDetail() {
  if (history.state && history.state.homesView === 'detail') history.back();
  else closeDetail();
}
function syncHistory(kind) {
  try {
    if (kind === 'detail') history.pushState({ homesView: 'detail' }, '');
    else if (kind === 'map') history.pushState({ homesView: 'map' }, '');
  } catch (e) {}
}
function launchDetail(id, toMap) { openDetail(id, toMap); syncHistory('detail'); }
function setMapOpen(on) {
  state.mapOpen = on;
  syncView();
  if (on && map) setTimeout(() => { map.invalidateSize({ pan: false }); fitMap(); }, 60);
}
function toggleView() {
  if (state.mapOpen) {
    if (history.state && history.state.homesView === 'map') history.back();
    else setMapOpen(false);
  } else {
    setMapOpen(true);
    syncHistory('map');
  }
}
function syncView() {
  const mapVisible = mobile.matches && state.mapOpen;
  document.body.classList.toggle('map-open', mapVisible);
  document.body.classList.toggle('locked', state.detailOpen || mapVisible || !$('infoOverlay').hidden || !$('valueOverlay').hidden);
  $('viewToggle').innerHTML = mapVisible ? ICONS.list : ICONS.map;
  $('viewToggle').setAttribute('aria-label', mapVisible ? 'Show list' : 'Show map');
  $('viewToggle').title = mapVisible ? 'Show list' : 'Show map';
  $('viewToggle').setAttribute('aria-pressed', String(mapVisible));
}
window.addEventListener('popstate', () => {
  const view = history.state && history.state.homesView;
  if (state.detailOpen && view !== 'detail') closeDetail();
  if (state.mapOpen && view !== 'map' && view !== 'detail') setMapOpen(false);
});

function render(refit) {
  const hc = hiddenCount();
  $('hiddenToggle').hidden = hc === 0 && !state.showHidden;
  $('hiddenToggle').innerHTML = ICONS.hide + '<span>' + hc + '</span>';
  $('hiddenToggle').setAttribute('aria-label', 'Hidden homes (' + hc + ')');
  $('hiddenToggle').title = 'Hidden homes (' + hc + ')';
  $('hiddenToggle').classList.toggle('active', state.showHidden);
  $('hiddenToggle').setAttribute('aria-pressed', String(state.showHidden));
  $('restoreAllBtn').hidden = !(state.showHidden && hc > 0);

  const rows = visible();
  const countLabel = rows.length + (state.showHidden ? ' hidden' : '') + (rows.length === 1 ? ' home' : ' homes');
  $('count').innerHTML = (state.showHidden ? ICONS.hide : ICONS.home) + '<span>' + rows.length + '</span>';
  $('count').setAttribute('aria-label', countLabel);
  $('count').title = countLabel;
  $('sort').title = 'Sort homes: ' + $('sort').selectedOptions[0].textContent;
  document.querySelector('.sort').title = 'Sort and filter homes: ' + $('sort').selectedOptions[0].textContent;
  $('lotMin').value = String(state.minLot);
  document.querySelectorAll('#sortOptions button').forEach(b => b.setAttribute('aria-checked', String(b.dataset.sort === state.sort)));
  $('clearSearch').hidden = !state.q;
  for (const [id,on] of [['likedFilter',state.likedOnly],['newFilter',state.newOnly]]) {
    $(id).classList.toggle('active',on);
    $(id).setAttribute('aria-pressed',String(on));
  }
  document.querySelectorAll('#source button').forEach(b => {
    const on = b.dataset.v === state.source;
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', String(on));
  });

  if (cardObserver) cardObserver.disconnect();
  $('grid').innerHTML = rows.map(cardHtml).join('');
  $('empty').hidden = rows.length > 0;
  $('emptyMsg').textContent = state.showHidden ? 'No hidden homes match your filters.' : (state.likedOnly || state.newOnly ? 'No homes match these filters.' : 'Try another address.');

  // Attach swipe & IntersectionObserver to every rendered card
  document.querySelectorAll('#grid .card').forEach(cardEl => {
    const id = cardEl.dataset.id;
    const h = DATA.homes.find(x => x.id === id);
    if (!h) return;
    const photoEl = cardEl.querySelector('.photo');
    if (photoEl) {
      attachSwipe(photoEl, () => h, delta => setCardPhoto(cardEl, h, getIdx(id) + delta));
    }
    if (cardObserver) cardObserver.observe(cardEl);
  });

  drawHomes(rows);
  if (refit) fitMap();
  syncHeader();
}

// Feed interactions
$('grid').addEventListener('click', e => {
  const btn = e.target.closest('button[data-action]');
  if (btn) {
    e.stopPropagation();
    const id = btn.dataset.id;
    const act = btn.dataset.action;
    const h = DATA.homes.find(x => x.id === id);
    if (!h) return;
    if (act === 'hide') hideHome(id);
    else if (act === 'restore') restoreHome(id);
    else if (act === 'prev' || act === 'next') {
      const card = btn.closest('.card');
      if (card) setCardPhoto(card, h, getIdx(id) + (act === 'next' ? 1 : -1));
    }
    return;
  }
  if (Date.now() < state.suppressClickUntil) return;
  const c = e.target.closest('.card');
  if (c) launchDetail(c.dataset.id, !!e.target.closest('.card-map'));
});
$('grid').addEventListener('keydown', e => {
  const c = e.target.closest('.card');
  if (!c) return;
  const h = DATA.homes.find(x => x.id === c.dataset.id);
  if (!h) return;
  if (e.key === 'Enter' || e.key === ' ') { if (e.target === c) { e.preventDefault(); launchDetail(h.id); } }
  else if (e.key === 'ArrowRight') { e.preventDefault(); setCardPhoto(c, h, getIdx(h.id) + 1); }
  else if (e.key === 'ArrowLeft') { e.preventDefault(); setCardPhoto(c, h, getIdx(h.id) - 1); }
});
$('grid').addEventListener('mouseover', e => {
  const c = e.target.closest('.card');
  if (c && window.matchMedia('(hover:hover)').matches) {
    hover(c.dataset.id);
    const h = DATA.homes.find(x => x.id === c.dataset.id);
    if (h) preloadAround(h, getIdx(h.id));
  }
});
$('grid').addEventListener('mouseout', e => {
  const c = e.target.closest('.card');
  if (c && !c.contains(e.relatedTarget)) hover(null);
});

$('q').addEventListener('input', e => { state.q = e.target.value; render(true); });
$('q').addEventListener('keydown', e => { if (e.key === 'Enter') $('q').blur(); });
$('clearSearch').addEventListener('click', () => { $('q').value = ''; state.q = ''; render(true); $('q').focus(); });
$('sort').addEventListener('change', e => {
  state.sort = e.target.value;
  render(false);
});
(function () {
  const button = $('sortBtn'), menu = $('sortMenu');
  $('lotMinLabel').innerHTML = ICONS.acres;
  Array.from($('sort').options).forEach(o => {
    const b = document.createElement('button');
    b.type = 'button';
    b.dataset.sort = o.value;
    b.setAttribute('role', 'radio');
    b.textContent = o.textContent;
    b.setAttribute('aria-checked', String(o.value === state.sort));
    b.addEventListener('click', () => {
      $('sort').value = o.value;
      $('sort').dispatchEvent(new Event('change'));
      close(true);
    });
    $('sortOptions').appendChild(b);
  });
  function close(restoreFocus) {
    menu.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    if (restoreFocus) button.focus();
  }
  button.addEventListener('click', () => {
    if (!menu.hidden) { close(false); return; }
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    const r = button.getBoundingClientRect();
    const width = menu.getBoundingClientRect().width;
    const left = Math.max(12, Math.min(r.left + r.width / 2 - width / 2, window.innerWidth - width - 12));
    menu.style.left = left + 'px';
    menu.style.top = (r.bottom + 8) + 'px';
    menu.style.maxHeight = Math.max(180, window.innerHeight - r.bottom - 20) + 'px';
    menu.focus({preventScroll:true});
  });
  $('lotMin').addEventListener('change', e => {
    const n = Number(e.target.value);
    state.minLot = Number.isFinite(n) && n >= 0 ? n : 0.4;
    saveMinLot();
    clearPreview();
    render(true);
  });
  document.addEventListener('click', e => {
    if (!menu.hidden && !menu.contains(e.target) && !button.contains(e.target)) close(false);
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !menu.hidden) {
      e.stopImmediatePropagation();
      close(true);
    }
  }, true);
  document.addEventListener('focusin', e => {
    if (!menu.hidden && !menu.contains(e.target) && !button.contains(e.target)) close(false);
  });
  window.addEventListener('resize', () => close(false));
})();
function saveMinLot() {
  try { localStorage.setItem(LOT_STORAGE_KEY, String(state.minLot)); } catch (e) {}
}
document.querySelectorAll('#source button').forEach(b => b.addEventListener('click', () => { state.source = b.dataset.v; render(true); }));
$('hiddenToggle').addEventListener('click', () => { state.showHidden = !state.showHidden; render(true); });
$('likedFilter').addEventListener('click', () => { state.likedOnly = !state.likedOnly; state.selected && clearPreview(); render(true); });
$('newFilter').addEventListener('click', () => { state.likedOnly ? null : null; state.newOnly = !state.newOnly; if (state.selected) clearPreview(); render(true); });
$('reset').addEventListener('click', () => { state.minLot = 0; saveMinLot(); clearPreview(); state.q = ''; state.source = 'all'; state.likedOnly = false; state.newOnly = false; state.showHidden = false; $('q').value = ''; render(true); });

// Map-only Schools Control
$('mapSchoolsBtn').addEventListener('click', e => {
  e.stopPropagation();
  const pop = $('mapSchoolsPop');
  pop.hidden = !pop.hidden;
  $('mapSchoolsBtn').setAttribute('aria-expanded', String(!pop.hidden));
});
$('mapSchoolsPop').addEventListener('click', e => e.stopPropagation());
function changeSchools() {
  $('schoolsOn').checked = state.schoolsOn;
  document.querySelectorAll('.sg').forEach(c => { c.checked = !!state.groups[c.dataset.g]; });
  $('mapSchoolsBtn').classList.toggle('on', state.schoolsOn && Object.values(state.groups).some(Boolean));
  if (state.school && !visibleSchools().some(s => s.id === state.school)) clearPreview();
  drawSchools();
}
$('schoolsOn').addEventListener('change', e => {
  state.schoolsOn = e.target.checked;
  if (state.schoolsOn && !Object.values(state.groups).some(Boolean)) {
    Object.keys(state.groups).forEach(g => { state.groups[g] = true; });
  }
  changeSchools();
});
document.querySelectorAll('.sg').forEach(c => c.addEventListener('change', () => {
  if (!state.schoolsOn) {
    Object.keys(state.groups).forEach(g => { state.groups[g] = false; });
    state.groups[c.dataset.g] = true;
    state.schoolsOn = true;
  } else {
    state.groups[c.dataset.g] = c.checked;
  }
  changeSchools();
}));

// How Rating Works panel
$('weightList').innerHTML = (DATA.criteria || []).map(c =>
  '<div class="weight-row"><span>' + esc(c.label) + '</span><strong title="Points">' + c.max + '</strong></div>'
).join('') + '<div class="weight-row" style="background:#222;color:#fff;border-color:#222"><span>∑</span><strong title="Total points" aria-label="Total: 100 points">100</strong></div>';
function openRatingInfo() { $('infoOverlay').hidden = false; syncView(); $('closeInfo').focus(); }
$('detail').addEventListener('click', e => {
  if (e.target.closest('.card-map, .detail-mini-map')) {
    e.stopPropagation();
    jumpDetailToMap();
  }
});
$('detail').addEventListener('click', e => { if (e.target.closest('[data-rating-info]')) openRatingInfo(); });

// Value estimate explanation
(function () {
  const m = DATA.valueMethod || {};
  const src = (m.sources || []).map(s => '<li><a href="' + esc(s.url) + '" target="_blank" rel="noopener noreferrer">' + esc(s.label) + '</a></li>').join('');
  $('valueInfoText').innerHTML = [m.summary, m.salePriceNote, m.tcadNote, m.badgeNote, 'Homes priced upon request show the estimated value as a guessed price, marked with ~.', m.disclaimer]
    .filter(Boolean).map(t => '<p>' + esc(t === m.badgeNote ? 'The badge shows the estimated value. Red means the asking price is more than 2% above it, green means more than 2% below it, and neutral means within 2%.' : currencyText(t)) + '</p>').join('') + (src ? '<p><strong>Sources</strong></p><ul>' + src + '</ul>' : '');
})();
function openValueInfo() { $('valueOverlay').hidden = false; syncView(); $('closeValue').focus(); }
$('closeValue').addEventListener('click', () => { $('valueOverlay').hidden = true; syncView(); });
$('valueOverlay').addEventListener('click', e => { if (e.target === $('valueOverlay')) { $('valueOverlay').hidden = true; syncView(); } });
$('detail').addEventListener('click', e => { if (e.target.closest('[data-value-info]')) openValueInfo(); });
$('closeInfo').addEventListener('click', () => { $('infoOverlay').hidden = true; syncView(); });
$('infoOverlay').addEventListener('click', e => { if (e.target === $('infoOverlay')) { $('infoOverlay').hidden = true; syncView(); } });

$('fitMap').addEventListener('click', fitMap);
$('viewToggle').addEventListener('click', toggleView);
$('overlay').addEventListener('click', e => { if (e.target === $('overlay')) requestCloseDetail(); });

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (!$('valueOverlay').hidden) { $('valueOverlay').hidden = true; syncView(); }
    else if (!$('infoOverlay').hidden) { $('infoOverlay').hidden = true; syncView(); }
    else if (state.detailOpen) requestCloseDetail();
    else if (!$('preview').hidden) clearPreview();
    else if (mobile.matches && state.mapOpen) toggleView();
  }
  if (state.detailOpen && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) {
    const btn = e.key === 'ArrowRight' ? $('dNext') : $('dPrev');
    if (btn) { e.preventDefault(); btn.click(); }
  }
});

function syncHeader() {
  document.documentElement.style.setProperty('--header-h', $('header').getBoundingClientRect().height + 'px');
}
if (window.ResizeObserver) new ResizeObserver(syncHeader).observe($('header'));
mobile.addEventListener('change', () => {
  syncView();
  setTimeout(() => { if (map) { map.invalidateSize({ pan: false }); if (!mobile.matches || state.mapOpen) fitMap(); } }, 50);
});
window.addEventListener('resize', () => { syncHeader(); if (map) map.invalidateSize({ pan: false }); });

// Register runtime photo cache service worker
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('sw.js').catch(() => {});
}

// Give every accessible icon control a matching tooltip, including dynamically rendered ones.
function fillControlTitles(root) {
  const selector = 'button, a[href], select, input';
  const els = [];
  if (root.nodeType === 1 && root.matches(selector)) els.push(root);
  if (root.querySelectorAll) els.push(...root.querySelectorAll(selector));
  for (const el of els) {
    const label = el.getAttribute('aria-label');
    if (label && !el.hasAttribute('title')) el.setAttribute('title', label);
  }
}
new MutationObserver(records => {
  for (const rec of records) rec.addedNodes.forEach(fillControlTitles);
}).observe(document.body, { childList: true, subtree: true });

// Personal votes and on-device rating tuning
const VOTES_STORAGE_KEY = 'austin_homes_votes_v1';
const VOTE_REASONS = {
  moveInReady: ['Move-in ready', 'Needs work'],
  lotSize: ['Great yard', 'Yard'],
  bedrooms: ['Bedrooms', 'Bedrooms'],
  office: ['Office', 'Office'],
  garage: ['Garage', 'Garage'],
  hillView: ['Great view', 'View'],
  statelyPresence: ['Great presence', 'Street presence'],
  neighborhood: ['Neighborhood', 'Neighborhood'],
  kidFriendly: ['Kid friendly', 'Not kid friendly'],
  style: ['Style / design', 'Style / design'],
  layout: ['Great layout', 'Layout'],
  price: ['Good value', 'Price / value'],
  condition: ['Great condition', 'Condition']
};
const EXTRA_FACTORS = {
  style: {key:'style', label:'Style / design'},
  layout: {key:'layout', label:'Layout'},
  price: {key:'price', label:'Price / value'},
  condition: {key:'condition', label:'Condition'}
};
function loadVotes() {
  try {
    const v = JSON.parse(localStorage.getItem(VOTES_STORAGE_KEY) || '{}');
    if (!v || typeof v !== 'object' || Array.isArray(v)) return {};
    return Object.fromEntries(Object.entries(v).filter(([,x]) => x && (x.vote === 1 || x.vote === -1)).map(([k,x]) =>
      [k, {...x, reasons:Array.isArray(x.reasons) ? x.reasons.filter(r => VOTE_REASONS[r]) : [], other:typeof x.other === 'string' ? x.other : ''}]));
  } catch (e) { return {}; }
}
let votes = loadVotes();
let tunedWeights = {};
const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));

function styleTags(h) {
  const text = ((h.desc || '') + ' ' + (h.ratingBreakdown || []).map(b => b.note || '').join(' ')).toLowerCase();
  const groups = {
    traditional: /traditional|classic|timeless|limestone|french|tudor|colonial|georgian|mediterranean|tuscan|historic/,
    modern: /modern|contemporary|minimalist|sleek|architectural/,
    midcentury: /mid[- ]century|midcentury|retro/,
    transitional: /transitional/,
    rustic: /rustic|farmhouse|ranch|warm wood/,
    custom: /custom|architect|designed by|designer|craftsmanship/
  };
  return Object.keys(groups).filter(k => groups[k].test(text));
}
const homeStyles = new Map();
function extraFactor(h, key, voted) {
  if (key === 'price') {
    if (!h.value || h.value.pct == null || isGuess(h)) return .5;
    return clamp(.5 - h.value.pct / 60, 0, 1);
  }
  if (key === 'condition') {
    const b = (h.ratingBreakdown || []).find(x => x.key === 'moveInReady');
    let value = b && b.max ? b.score / b.max : .5;
    const recent = h.remodelYear || h.year;
    if (recent) value = .75 * value + .25 * clamp((Number(recent) - 1950) / 76, 0, 1);
    return clamp(value, 0, 1);
  }
  const text = (h.desc || '').toLowerCase();
  if (key === 'layout') {
    const checks = [
      /open[- ](?:concept|plan|floor)|open floor/,
      /single[- ](?:story|storey|level)|one[- ](?:story|level)|main[- ]level|main floor/,
      /primary suite|primary bedroom|master suite/,
      /guest (?:house|suite|quarters)|casita|separate living/,
      /split|separate bedrooms|private bedrooms/,
      /floor plan|layout|flow/
    ];
    let v = .35 + checks.reduce((n,re) => n + (re.test(text) ? .1 : 0), 0);
    if ((h.beds || 0) >= 5) v += .05;
    if ((h.baths || 0) >= 4) v += .05;
    return clamp(v, 0, 1);
  }
  if (!homeStyles.has(h.id)) homeStyles.set(h.id, styleTags(h));
  const tags = homeStyles.get(h.id);
  let base = .4 + Math.min(3, tags.length) * .1;
  if (/dated|unattractive|tired/.test(text)) base -= .15;
  let affinity = 0, count = 0;
  for (const item of (voted || [])) {
    if (!item.v.reasons.includes('style')) continue;
    const other = homeStyles.get(item.h.id) || styleTags(item.h);
    const union = new Set([...tags, ...other]);
    const overlap = tags.filter(t => other.includes(t)).length;
    const similarity = union.size ? overlap / union.size : .5;
    affinity += item.v.vote * (similarity - .5);
    count++;
  }
  return clamp(base + (count ? affinity / count : 0), 0, 1);
}
function criterionFraction(h, key, voted) {
  if (EXTRA_FACTORS[key]) return extraFactor(h, key, voted);
  const b = (h.ratingBreakdown || []).find(x => x.key === key);
  return b && b.max ? clamp(b.score / b.max, 0, 1) : .5;
}

for (const h of DATA.homes) {
  h.baseRating = h.rating;
  h.baseBreakdown = (h.ratingBreakdown || []).map(b => ({...b}));
}

function applyTuning() {
  const criteria = DATA.criteria || [];
  const voted = DATA.homes.filter(h => votes[homeKey(h)]).map(h => ({h, v:votes[homeKey(h)]}));
  const activeExtras = Object.keys(EXTRA_FACTORS).filter(k => voted.some(x => x.v.reasons.includes(k)));
  const keys = [...criteria.map(c => c.key), ...activeExtras];
  const base = Object.fromEntries(keys.map(k => [k, (criteria.find(c => c.key === k) || {max:0}).max]));
  tunedWeights = {...base};

  if (voted.length && keys.length) {
    // Learn from relative strengths so one highly rated home doesn't raise every weight equally.
    const averages = {};
    for (const k of keys) {
      averages[k] = DATA.homes.reduce((s,h) => s + criterionFraction(h,k,voted), 0) / Math.max(1,DATA.homes.length);
    }
    const signal = Object.fromEntries(keys.map(k => [k,0]));
    for (const {h,v} of voted) {
      const chosen = [...new Set(v.reasons)].filter(k => keys.includes(k));
      const generalShare = chosen.length ? .2 : 1;
      for (const k of keys) {
        if (!EXTRA_FACTORS[k]) {
          const b = h.baseBreakdown.find(x => x.key === k);
          if (!b || b.unknown) continue;
          let relative = criterionFraction(h,k,voted) - averages[k];
          signal[k] += generalShare * v.vote * relative * Math.max(.65, base[k] / 10);
        }
      }
      // An explicit reason identifies what drove the decision, whether the home pleased or disappointed him.
      for (const k of chosen) signal[k] += .8 * 1.5 / chosen.length;
    }
    // Negative and positive evidence are smoothed by several virtual unobserved votes.
    const denominator = voted.length + 3;
    const desired = keys.map(k => base[k] + 5 * signal[k] / denominator * Math.min(3, Math.sqrt(voted.length)));
    const lower = keys.map(k => EXTRA_FACTORS[k] ? 0 : base[k] * .65);
    const upper = keys.map(k => EXTRA_FACTORS[k] ? 10 : base[k] * 1.35);

    // Bounded projection preserves a total of 100.
    let lo = -100, hi = 100;
    for (let i=0; i<60; i++) {
      const mid=(lo+hi)/2;
      const sum=desired.reduce((s,v,j)=>s+clamp(v+mid,lower[j],upper[j]),0);
      if(sum>100) hi=mid; else lo=mid;
    }
    const shift=(lo+hi)/2;
    keys.forEach((k,j)=> tunedWeights[k]=clamp(desired[j]+shift,lower[j],upper[j]));
  }

  for (const h of DATA.homes) {
    if (!voted.length) {
      h.rating = h.baseRating;
      h.ratingBreakdown = h.baseBreakdown.map(b => ({...b}));
      continue;
    }
    let weighted = 0, original = 0;
    for (const k of keys) {
      const f=criterionFraction(h,k,voted);
      weighted += f * tunedWeights[k];
      original += f * base[k];
    }
    const own = votes[homeKey(h)];
    const direct = own ? own.vote * 3 : 0;
    h.rating = h.baseRating == null ? null : clamp(Math.round(h.baseRating + weighted - original + direct),0,100);
    h.ratingBreakdown = keys.map(k => {
      const b=h.baseBreakdown.find(x=>x.key===k);
      const max=tunedWeights[k];
      const f=criterionFraction(h,k,voted);
      let note=b ? b.note : '';
      if (!b) {
        if(k==='price') note=h.value && h.value.pct!=null && !isGuess(h) ? 'Asking price compared with estimated value: '+differenceText(h) : 'No comparable asking price';
        if(k==='style') { const tags=styleTags(h); note=tags.length ? 'Listing description: '+tags.join(', ') : 'Limited style details in listing'; }
        if(k==='layout') note='Estimated from layout details in the listing, bedrooms, and bathrooms';
        if(k==='condition') note='Estimated from move-in readiness, construction year, and renovation year';
      }
      return {...(b||{}), key:k, label:b ? b.label : EXTRA_FACTORS[k].label,
        score:Math.round(f*max*10)/10, max:Math.round(max*10)/10, note};
    });
  }
  renderWeights();
}

function saveVotes() {
  try { localStorage.setItem(VOTES_STORAGE_KEY,JSON.stringify(votes)); } catch(e) {}
}
function voteHtml(h) {
  const v=votes[homeKey(h)];
  return '<span class="votes">' + [[1,'up','Thumbs up'],[-1,'down','Thumbs down']].map(([n,icon,label]) => {
    const active=!!v && v.vote===n;
    const l=label+': '+h.address;
    return '<button type="button" class="vote-btn'+(active?' active '+icon:'')+'" data-vote="'+n+'" data-id="'+esc(h.id)+'" aria-pressed="'+active+'"'+labels(l)+'>'+ICONS[icon]+'</button>';
  }).join('')+'</span>';
}
function numberText(n) { return String(Math.round(n*10)/10); }
function renderWeights() {
  const list=$('weightList');
  if(!list) return;
  const criteria=DATA.criteria||[];
  const entries=Object.keys(tunedWeights).map(k=>{
    const base=criteria.find(c=>c.key===k);
    return {k,label:base?base.label:EXTRA_FACTORS[k].label,base:base?base.max:0,w:tunedWeights[k]};
  });
  list.innerHTML=entries.map(e=>{
    const changed=Math.abs(e.w-e.base)>=.05;
    return '<div class="weight-row"><span>'+esc(e.label)+'</span><strong title="'+(changed?'Original: '+e.base+' → tuned: '+numberText(e.w):'Points')+'">'+(changed?'<span class="weight-change">'+numberText(e.base)+' → </span>':'')+numberText(e.w)+'</strong></div>';
  }).join('')+'<div class="weight-row" style="background:#222;color:#fff;border-color:#222"><span>∑</span><strong title="Total points" aria-label="Total: 100 points">100</strong></div>';

  // Round displayed weights so the visible rows also add up to 100.
  if(entries.length) {
    const rounded=entries.map(e=>Math.round(e.w*10)/10);
    const diff=Math.round((100-rounded.reduce((a,b)=>a+b,0))*10)/10;
    if(diff) {
      let idx=0;
      rounded.forEach((v,i)=>{if(v>rounded[idx])idx=i;});
      const strong=list.children[idx].querySelector('strong');
      const e=entries[idx];
      strong.innerHTML=(Math.abs(e.w-e.base)>=.05?'<span class="weight-change">'+numberText(e.base)+' → </span>':'')+numberText(rounded[idx]+diff);
    }
  }
  if($('copyVotes')) $('copyVotes').disabled=Object.keys(votes).length===0;
  if($('resetVotes')) $('resetVotes').disabled=Object.keys(votes).length===0;
}

function refreshTunedViews() {
  if (state.likedOnly || state.newOnly) {
    const y = window.scrollY;
    const current = $('detail').scrollTop;
    const rows = visible();
    const ids = rows.map(h => String(h.id));
    const existing = Array.from($('grid').querySelectorAll(':scope > .card')).map(c => c.dataset.id);
    if (ids.length !== existing.length || ids.some(id => !existing.includes(id))) {
      if (state.selected && !ids.includes(String(state.selected))) clearPreview();
      render(false);
    }
    $('detail').scrollTop = current;
    window.scrollTo(window.scrollX,y);
  }
  const y=window.scrollY;
  const grid=$('grid');
  const cards=new Map(Array.from(grid.querySelectorAll(':scope > .card')).map(c=>[c.dataset.id,c]));
  const rows=visible();
  if(rows.length!==cards.size || rows.some(h=>!cards.has(String(h.id)))) {
    render(false);
  } else {
    for(const h of rows) {
      const card=cards.get(String(h.id));
      grid.appendChild(card);
      const pill=card.querySelector('.rating-pill');
      if(pill && h.rating!=null) {
        pill.innerHTML=ICONS.star+h.rating;
        pill.title='My rating '+h.rating+' out of 100';
        pill.setAttribute('aria-label',pill.title);
      }
      const old=card.querySelector('.votes');
      if(old) old.outerHTML=voteHtml(h);
    }
  }
  if(state.detailOpen) {
    const h=DATA.homes.find(x=>x.id===state.detailId);
    if(h) {
      const temp=document.createElement('div');
      temp.innerHTML=detailHtml(h);
      for(const selector of ['.rating-pill','.votes','.rating-big','.breakdown','.detail-tags']) {
        const old=$('detail').querySelector(selector);
        const fresh=temp.querySelector(selector);
        if(old&&fresh) old.replaceWith(fresh);
      }
      // Newly added factors may appear after a vote.
      const oldRating=Array.from($('detail').querySelectorAll('.detail-content > h3')).find(x=>x.querySelector('.rating-big'));
      if(!oldRating && h.ratingBreakdown.length) {
        // Existing rated homes already have a rating section.
      }
    }
  }
  window.scrollTo(window.scrollX,y);
}

let feedbackId=null;
const DOWNVOTE_HIDES_KEY='austin_homes_downvote_hides_v1';
let pendingDownvote=null;

function savePendingDownvote() {
  try { localStorage.setItem(DOWNVOTE_HIDES_KEY,JSON.stringify({migrated:true,pending:pendingDownvote})); } catch(e) {}
}
function isDownvoted(h) {
  return !!(votes[homeKey(h)] && votes[homeKey(h)].vote===-1);
}
function finishDownvote() {
  const id=pendingDownvote;
  if(id==null) return;
  pendingDownvote=null;
  savePendingDownvote();
  const h=DATA.homes.find(x=>x.id===id);
  if(h && isDownvoted(h) && !isHidden(h)) hideHome(h.id);
}
function unhideRemovedDownvote(keys) {
  let changed=false;
  for(const k of keys) {
    if(state.hidden.delete(k)) changed=true;
  }
  if(!changed) return;
  saveHidden(state.hidden);
  if(lastHiddenHome && keys.includes(homeKey(lastHiddenHome))) {
    lastHiddenHome=null;
    undoRestoreNew=false;
    $('toast').hidden=true;
  }
  if(state.showHidden && hiddenCount()===0) state.showHidden=false;
}
function closeFeedback() {
  feedbackId=null;
  $('feedback').hidden=true;
  finishDownvote();
}
function feedbackHome() { return DATA.homes.find(h=>h.id===feedbackId); }
function showFeedback(h) {
  const v=votes[homeKey(h)];
  if(!v) { closeFeedback(); return; }
  feedbackId=h.id;
  $('toast').hidden=true;
  $('feedback').innerHTML=
    '<div class="feedback-head"><span class="feedback-title"'+labels(v.vote>0?'What did you like?':'What did you dislike?')+'>'+(v.vote>0?ICONS.up:ICONS.down)+'<span>'+esc(h.address)+'</span></span>'+
    '<button type="button" class="feedback-close" id="feedbackClose" aria-label="Done" title="Done">'+ICONS.close+'</button></div>'+
    '<div class="feedback-chips">'+Object.entries(VOTE_REASONS).map(([k,names])=>
      '<button type="button" class="feedback-chip" data-reason="'+k+'" aria-pressed="'+v.reasons.includes(k)+'">'+esc(names[v.vote>0?0:1])+'</button>'
    ).join('')+'</div>'+
    '<input id="feedbackOther" type="text" maxlength="160" placeholder="Other" aria-label="Other reason" enterkeyhint="done" value="'+esc(v.other)+'">';
  $('feedback').hidden=false;
}

document.addEventListener('click',e=>{
  const btn=e.target.closest('[data-vote]');
  if(btn) {
    e.preventDefault();
    e.stopPropagation();
    const h=DATA.homes.find(x=>x.id===btn.dataset.id);
    if(!h)return;
    const k=homeKey(h);
    const direction=Number(btn.dataset.vote);
    const wasDown=isDownvoted(h);
    if(pendingDownvote!=null) {
      if(pendingDownvote===h.id) {
        pendingDownvote=null;
        savePendingDownvote();
      } else {
        closeFeedback();
      }
    }
    if(votes[k] && votes[k].vote===direction) {
      delete votes[k];
      closeFeedback();
    } else {
      votes[k]={vote:direction,address:h.address,reasons:[],other:''};
    }
    if(wasDown && !isDownvoted(h)) unhideRemovedDownvote([k]);
    if(isDownvoted(h)) {
      pendingDownvote=h.id;
      savePendingDownvote();
    }
    saveVotes();
    applyTuning();
    refreshTunedViews();
    if(state.detailOpen && state.detailId===h.id) {
      const hideBtn=$('detailHideBtn');
      if(hideBtn) {
        const label=isHidden(h)?'Restore home':'Hide home';
        hideBtn.setAttribute('aria-label',label);
        hideBtn.title=label;
        hideBtn.innerHTML=isHidden(h)?ICONS.restore:ICONS.hide;
      }
    }
    if(votes[k])showFeedback(h);
    return;
  }
  const reason=e.target.closest('[data-reason]');
  if(reason) {
    e.stopPropagation();
    const h=feedbackHome();
    if(!h||!votes[homeKey(h)])return;
    const v=votes[homeKey(h)];
    const k=reason.dataset.reason;
    v.reasons=v.reasons.includes(k)?v.reasons.filter(r=>r!==k):[...v.reasons,k];
    reason.setAttribute('aria-pressed',String(v.reasons.includes(k)));
    saveVotes();
    applyTuning();
    refreshTunedViews();
    return;
  }
  if(e.target.closest('#feedbackClose')) {closeFeedback();return;}
  if(!$('feedback').hidden && !e.target.closest('#feedback')) closeFeedback();
},true);

document.addEventListener('input',e=>{
  if(e.target.id!=='feedbackOther')return;
  const h=feedbackHome();
  if(!h||!votes[homeKey(h)])return;
  votes[homeKey(h)].other=e.target.value;
  saveVotes();
});
document.addEventListener('keydown',e=>{
  if($('feedback').hidden)return;
  if(e.key==='Escape' || (e.key==='Enter' && e.target.id==='feedbackOther')) {
    e.preventDefault();
    e.stopPropagation();
    closeFeedback();
  }
},true);

function votesText() {
  return JSON.stringify(Object.entries(votes).map(([k,v])=>({
    home:v.address||k,
    vote:v.vote>0?'+':'-',
    ...(v.reasons.length?{reasons:v.reasons.map(r=>VOTE_REASONS[r][v.vote>0?0:1])}:{}),
    ...(v.other.trim()?{other:v.other.trim()}:{})
  })));
}
$('copyVotes').addEventListener('click',async()=>{
  const text=votesText();
  const out=$('voteExport');
  let copied=false;
  try {
    if(navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      copied=true;
    }
  } catch(e) {}
  if(!copied) {
    out.hidden=false;
    out.value=text;
    out.focus();
    out.select();
    try {copied=document.execCommand('copy');} catch(e) {}
  }
  const b=$('copyVotes');
  b.innerHTML=copied?ICONS.sold:ICONS.copy;
  b.title=copied?'Votes copied':'Select and copy votes';
  b.setAttribute('aria-label',b.title);
  if(copied)out.hidden=true;
  setTimeout(()=>{b.innerHTML=ICONS.copy;b.title='Copy votes';b.setAttribute('aria-label','Copy votes');},2000);
});
$('resetVotes').addEventListener('click',()=>{
  const down=DATA.homes.filter(isDownvoted).map(homeKey);
  pendingDownvote=null;
  savePendingDownvote();
  unhideRemovedDownvote(down);
  votes={};
  saveVotes();
  closeFeedback();
  $('voteExport').hidden=true;
  applyTuning();
  refreshTunedViews();
});
window.addEventListener('storage',e=>{
  if(e.key===HIDDEN_STORAGE_KEY) {
    state.hidden=loadHidden();
    if(state.showHidden && hiddenCount()===0) state.showHidden=false;
    if(state.selected) {
      const selected=DATA.homes.find(h=>h.id===state.selected);
      if(selected && isHidden(selected)!==state.showHidden) clearPreview();
    }
    render(false);
  }
  if(e.key===VOTES_STORAGE_KEY) {
    votes=loadVotes();
    // Another tab stores its own hidden state; don't reapply or overwrite it here.
    if(pendingDownvote!=null) {
      const h=DATA.homes.find(x=>x.id===pendingDownvote);
      if(!h || !isDownvoted(h)) pendingDownvote=null;
    }
    state.hidden=loadHidden();
    applyTuning();
    refreshTunedViews();
    closeFeedback();
  }
});

// Apply existing downvotes once, and finish a downvote interrupted by reloading.
(function() {
  let saved=null;
  try { saved=JSON.parse(localStorage.getItem(DOWNVOTE_HIDES_KEY)||'null'); } catch(e) {}
  let changed=false;
  for(const h of DATA.homes) {
    const initial=!saved || !saved.migrated;
    if(isDownvoted(h) && (initial || (saved && saved.pending===h.id))) {
      state.hidden.add(homeKey(h));
      changed=true;
    }
  }
  if(changed) saveHidden(state.hidden);
  savePendingDownvote();
})();

// Initial render
applyTuning();
changeSchools();
render(true);
syncView();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default="/workspace/listings_snapshot.json")
    ap.add_argument("--photos", default="/workspace/full_photos")
    ap.add_argument("--out", default=HERE)
    ap.add_argument("--ratings", default="/workspace/home_ratings.json")
    ap.add_argument("--tax", default="/workspace/tax_data.json")
    ap.add_argument("--values", default="/workspace/home_values.json")
    ap.add_argument("--photo-repo", action="append", default=[], help="Overflow photo repo DIR=BASE_URL (defaults to the local overflow repo when present)")
    ap.add_argument("--max-repo-mb", type=float, default=800.0)
    ap.add_argument("--quality", type=int, default=80)
    args = ap.parse_args()
    if not args.photo_repo and os.path.isdir(DEFAULT_PHOTO_REPO.split("=", 1)[0]):
        args.photo_repo = [DEFAULT_PHOTO_REPO]
    build(args.snapshot, args.photos, args.out, args.ratings, args.tax, args.photo_repo, args.max_repo_mb, args.quality, args.values)


if __name__ == "__main__":
    main()
