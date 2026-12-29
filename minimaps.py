#!/usr/bin/env python3
"""Static mini-map images for feed cards.

For each home, stitches OpenStreetMap raster tiles around the home, draws a pin
centered on it, and saves a small WebP. Tiles are cached on disk so rebuilds do
not download them again. Existing images are reused when the home has not moved.
"""
import hashlib, io, json, math, os, time, urllib.request

TILE = 256
ZOOM = 15
OUT_PX = 176          # saved image size (shown at ~72-84 CSS px, crisp on retina)
UA = "AustinHomesSite/1.0 (static mini-map for a personal listings page)"
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
VERSION = "v1"


def _world(lat, lng, z):
    n = TILE * 2 ** z
    x = (lng + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def _tile(z, x, y, cache_dir):
    from PIL import Image
    n = 2 ** z
    x %= n
    path = os.path.join(cache_dir, str(z), str(x), f"{y}.png")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        try:
            return Image.open(path).convert("RGB")
        except Exception:
            pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            data = urllib.request.urlopen(req, timeout=20).read()
            im = Image.open(io.BytesIO(data)).convert("RGB")
            with open(path, "wb") as f:
                f.write(data)
            time.sleep(0.15)  # be polite to the tile server
            return im
        except Exception as e:
            err = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"tile {z}/{x}/{y} failed: {err}")


def render(lat, lng, cache_dir):
    from PIL import Image, ImageDraw
    cx, cy = _world(lat, lng, ZOOM)
    half = OUT_PX / 2
    left, top = cx - half, cy - half
    tx0, ty0 = int(left // TILE), int(top // TILE)
    tx1, ty1 = int((left + OUT_PX - 1) // TILE), int((top + OUT_PX - 1) // TILE)
    canvas = Image.new("RGB", ((tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE), (242, 239, 233))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            canvas.paste(_tile(ZOOM, tx, ty, cache_dir), ((tx - tx0) * TILE, (ty - ty0) * TILE))
    ox, oy = left - tx0 * TILE, top - ty0 * TILE
    img = canvas.crop((int(round(ox)), int(round(oy)), int(round(ox)) + OUT_PX, int(round(oy)) + OUT_PX))
    # Draw pin centered, supersampled for smooth edges.
    S = 4
    big = img.resize((OUT_PX * S, OUT_PX * S), Image.LANCZOS).convert("RGBA")
    d = ImageDraw.Draw(big)
    px, py = OUT_PX * S / 2, OUT_PX * S / 2
    r = 11 * S
    tip = py + 4 * S
    head_cy = tip - 24 * S
    d.ellipse((px - r - 2 * S, head_cy - r + 3 * S, px + r + 2 * S, head_cy + r + 7 * S), fill=(0, 0, 0, 45))
    d.polygon([(px - r * 0.78, head_cy + r * 0.55), (px + r * 0.78, head_cy + r * 0.55), (px, tip)], fill=(255, 255, 255, 255))
    d.ellipse((px - r - 1.5 * S, head_cy - r - 1.5 * S, px + r + 1.5 * S, head_cy + r + 1.5 * S), fill=(255, 255, 255, 255))
    d.polygon([(px - r * 0.62, head_cy + r * 0.5), (px + r * 0.62, head_cy + r * 0.5), (px, tip - 2 * S)], fill=(217, 91, 67, 255))
    d.ellipse((px - r, head_cy - r, px + r, head_cy + r), fill=(217, 91, 67, 255))
    d.ellipse((px - 4.2 * S, head_cy - 4.2 * S, px + 4.2 * S, head_cy + 4.2 * S), fill=(255, 255, 255, 255))
    # Pin tip sits on the home; shift so the tip, not the head, is centered.
    return big.resize((OUT_PX, OUT_PX), Image.LANCZOS).convert("RGB")


def build_minimaps(homes, out, cache_dir="/workspace/_tile_cache", quality=80):
    """homes: iterable of dicts with id, lat, lng. Returns {id: relative url}."""
    maps_dir = os.path.join(out, "maps")
    os.makedirs(maps_dir, exist_ok=True)
    index_path = os.path.join(maps_dir, "index.json")
    try:
        index = json.load(open(index_path))
    except Exception:
        index = {}
    result, made, reused, failed = {}, 0, 0, []
    wanted = set()
    for h in homes:
        hid, lat, lng = h["id"], h.get("lat"), h.get("lng")
        if lat is None or lng is None:
            continue
        key = hashlib.sha1(f"{VERSION}|{ZOOM}|{OUT_PX}|{round(lat, 6)}|{round(lng, 6)}".encode()).hexdigest()[:12]
        fname = f"{hid}.webp"
        wanted.add(fname)
        dst = os.path.join(maps_dir, fname)
        if index.get(hid) == key and os.path.exists(dst):
            reused += 1
        else:
            try:
                render(lat, lng, cache_dir).save(dst, "WEBP", quality=quality, method=6)
                index[hid] = key
                made += 1
            except Exception as e:
                failed.append((hid, str(e)))
                if not os.path.exists(dst):
                    continue
        result[hid] = f"maps/{fname}"
    for f in os.listdir(maps_dir):
        if f.endswith(".webp") and f not in wanted:
            os.remove(os.path.join(maps_dir, f))
    json.dump(index, open(index_path, "w"))
    print(f"Mini-maps: {made} rendered, {reused} reused, {len(failed)} failed" + (f" {failed}" if failed else ""))
    return result


if __name__ == "__main__":
    snap = json.load(open("/workspace/listings_snapshot.json"))
    build_minimaps(snap["homes"], "/workspace/austin-homes-site")
