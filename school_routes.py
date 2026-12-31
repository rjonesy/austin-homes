"""Driving distances from homes to school campuses, cached between builds."""
import json
import math
import os
import time
import urllib.error
import urllib.request

CACHE = "/workspace/school_drive.json"
ENDPOINT = "https://router.project-osrm.org/table/v1/driving/"

def coord(x):
    try:
        lat, lng = float(x["lat"]), float(x["lng"])
        if math.isfinite(lat) and math.isfinite(lng):
            return lat, lng
    except (KeyError, TypeError, ValueError):
        pass
    return None

def ctext(c):
    return "%.7f,%.7f" % c

def cache_key(h, s):
    return ctext(coord(h)) + "|" + str(s.get("id") or s.get("name")) + "|" + ctext(coord(s))

def straight(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    v = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 3958.7613 * 2 * math.atan2(math.sqrt(v), math.sqrt(1-v))

def valid(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0

def save(path, cache):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w") as f:
        json.dump(cache, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(temp, path)

def attach_school_drives(homes, schools, path=CACHE):
    cache = {}
    if os.path.exists(path):
        with open(path) as f:
            cache = json.load(f)

    missing = {}
    for h in homes:
        hc = coord(h)
        if hc is None:
            continue
        for s in schools:
            if coord(s) is None:
                continue
            k = cache_key(h, s)
            old = cache.get(k)
            if not (isinstance(old, dict) and valid(old.get("distanceMeters")) and valid(old.get("durationSeconds"))):
                missing.setdefault(ctext(hc), (h, []))[1].append(s)

    entries = list(missing.values())
    last = 0.0
    consecutive_failures = 0
    requests = 0

    def request(sources, destinations):
        nonlocal last, requests
        wait = 1.1 - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        last = time.monotonic()
        requests += 1
        points = [coord(h) for h in sources] + [coord(s) for s in destinations]
        coords = ";".join("%.7f,%.7f" % (lng, lat) for lat, lng in points)
        src = ";".join(str(i) for i in range(len(sources)))
        dst = ";".join(str(i) for i in range(len(sources), len(points)))
        url = ENDPOINT + coords + "?sources=" + src + "&destinations=" + dst + "&annotations=distance,duration"
        req = urllib.request.Request(url, headers={"User-Agent": "AustinHomes/1.0 (personal listing site)", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        if data.get("code") != "Ok":
            raise ValueError("Routing service returned " + str(data.get("code")))
        return data

    for start in range(0, len(entries), 10):
        if consecutive_failures >= 2:
            break
        batch = entries[start:start+10]
        sources = [h for h, _ in batch]
        destinations = []
        seen = set()
        for _, ss in batch:
            for s in ss:
                ident = str(s.get("id") or s.get("name")) + "|" + ctext(coord(s))
                if ident not in seen:
                    seen.add(ident)
                    destinations.append(s)
        data = None
        for attempt in range(2):
            try:
                data = request(sources, destinations)
                break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
                print("School routing request failed:", type(e).__name__, str(e))
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429):
                    break
                if attempt == 0:
                    time.sleep(2)
        if data is None:
            consecutive_failures += 1
            continue
        consecutive_failures = 0
        distances = data.get("distances") or []
        durations = data.get("durations") or []
        for i, (h, ss) in enumerate(batch):
            for s in ss:
                j = destinations.index(s)
                try:
                    dist, dur = distances[i][j], durations[i][j]
                except (IndexError, TypeError):
                    continue
                if valid(dist) and valid(dur):
                    cache[cache_key(h, s)] = {"distanceMeters": dist, "durationSeconds": dur}
        save(path, cache)

    failures = 0
    for h in homes:
        routes = {}
        hc = coord(h)
        for s in schools:
            sc = coord(s)
            sid = str(s.get("id") or s.get("name"))
            if hc is None or sc is None:
                continue
            cached = cache.get(cache_key(h, s))
            if isinstance(cached, dict) and valid(cached.get("distanceMeters")) and valid(cached.get("durationSeconds")):
                routes[sid] = {
                    "miles": round(cached["distanceMeters"] / 1609.344, 3),
                    "minutes": round(cached["durationSeconds"] / 60, 2),
                    "driving": True,
                }
            else:
                failures += 1
                routes[sid] = {"miles": round(straight(hc, sc), 3), "minutes": None, "driving": False}
                print("School driving route unavailable:", h.get("address"), "->", s.get("name"))
        h["schoolDrives"] = routes
    if cache and not os.path.exists(path):
        save(path, cache)
    print("School driving distances: %d requests, %d cached routes, %d fallbacks" % (requests, len(cache), failures))
