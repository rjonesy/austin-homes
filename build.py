#!/usr/bin/env python3
"""Regenerate the Austin homes static site.

Reads the merged listings snapshot (homes + schools) and one photo per home,
writes index.html, data.json and photos/*.jpg (about 800px wide) into the
site folder (this script's folder by default).

Usage:
  python3 build.py
  python3 build.py --snapshot /workspace/listings_snapshot.json --photos /workspace/web_photos --out /workspace/austin-homes-site
"""
import argparse
import html
import json
import os
import shutil
from datetime import date

from PIL import Image, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def pretty_date(iso):
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        return f"{MONTHS[m - 1]} {d}, {y}"
    except Exception:
        return iso


def photo_key(home):
    return home["id"].split("-", 1)[1]


def find_photo(photos_dir, key):
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        p = os.path.join(photos_dir, key + ext)
        if os.path.exists(p):
            return p
    return None


def write_photo(src, dst, width=800):
    im = Image.open(src)
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if im.width > width:
        h = round(im.height * width / im.width)
        im = im.resize((width, h), Image.LANCZOS)
    im.save(dst, "JPEG", quality=78, optimize=True, progressive=True)


def acres_text(a):
    if a in (None, ""):
        return None
    try:
        return "%g" % round(float(a), 2)
    except Exception:
        return str(a)


def build(snapshot, photos_dir, out):
    snap = json.load(open(snapshot))
    os.makedirs(os.path.join(out, "photos"), exist_ok=True)
    homes = []
    kept = set()
    missing = []
    for h in snap["homes"]:
        rec = dict(h)
        key = photo_key(h)
        src = find_photo(photos_dir, key)
        if src:
            name = key + ".jpg"
            write_photo(src, os.path.join(out, "photos", name))
            kept.add(name)
            rec["photo"] = "photos/" + name
        else:
            rec["photo"] = None
            missing.append(h["id"])
        rec["acres"] = acres_text(h.get("acres"))
        rec.pop("mls", None)
        homes.append(rec)
    # drop photos of homes no longer listed
    for f in os.listdir(os.path.join(out, "photos")):
        if f.endswith(".jpg") and f not in kept:
            os.remove(os.path.join(out, "photos", f))

    as_of = snap.get("asOf") or date.today().isoformat()
    data = {"asOf": as_of, "updated": pretty_date(as_of), "homes": homes, "schools": snap["schools"]}
    with open(os.path.join(out, "data.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    page = TEMPLATE.replace("__UPDATED__", html.escape(pretty_date(as_of)))
    # inline the data so the page also works if data.json is cached oddly; data.json stays as the data file
    page = page.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    with open(os.path.join(out, "index.html"), "w") as f:
        f.write(page)
    with open(os.path.join(out, ".nojekyll"), "w") as f:
        f.write("")
    print(f"built {len(homes)} homes, {len(snap['schools'])} schools, {len(kept)} photos, updated {pretty_date(as_of)}")
    if missing:
        print("missing photos:", ", ".join(missing))


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Westlake &amp; Rollingwood homes</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
  :root { --ink:#1c1c1c; --muted:#5c6570; --line:#e4e1db; --paper:#f7f5f1; --card:#fff; --accent:#1f4d3a; --school:#8a4b12; }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; font-family: "Iowan Old Style", Palatino, "Palatino Linotype", Georgia, serif; color:var(--ink); background:var(--paper); }
  header { padding: 14px 18px 10px; border-bottom: 1px solid var(--line); background:#fff; }
  h1 { margin:0; font-size: 22px; font-weight: 600; letter-spacing: -0.02em; }
  .sub { margin: 4px 0 0; color: var(--muted); font-size: 14px; font-family: ui-sans-serif, system-ui, sans-serif; }
  .controls { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; align-items:center; font-family: ui-sans-serif, system-ui, sans-serif; }
  input[type=search], select { border:1px solid var(--line); background:#fff; border-radius:8px; padding:8px 10px; font: inherit; font-size:16px; }
  input[type=search] { flex: 1 1 160px; min-width: 0; }
  .seg { display:flex; border:1px solid var(--line); border-radius:8px; overflow:hidden; }
  .seg button { border:0; background:#fff; padding:8px 10px; font: inherit; font-size:13px; cursor:pointer; color:var(--ink); }
  .seg button.on { background: var(--accent); color:#fff; }
  .schools { display:flex; flex-wrap:wrap; gap:8px 12px; align-items:center; font-size:13px; }
  .schools label { display:flex; gap:5px; align-items:center; cursor:pointer; }
  main { display:grid; grid-template-columns: minmax(320px, 46%) 1fr; height: calc(100% - 118px); }
  #list { overflow:auto; padding: 12px; }
  #map { height:100%; min-height: 280px; }
  .grid { display:grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; cursor:pointer; text-align:left; padding:0; font: inherit; color:inherit; width:100%; }
  .card.sel { outline: 2px solid var(--accent); }
  .card img { width:100%; aspect-ratio: 3 / 2; object-fit: cover; display:block; background:#ddd; }
  .body { padding: 10px 12px 12px; }
  .price { font-size: 20px; font-weight: 650; }
  .addr { margin-top: 2px; font-size: 15px; }
  .meta { margin-top: 4px; color: var(--muted); font-size: 13px; font-family: ui-sans-serif, system-ui, sans-serif; }
  .tags { margin-top: 6px; display:flex; flex-wrap:wrap; gap:4px; font-family: ui-sans-serif, system-ui, sans-serif; }
  .tag { font-size: 11px; border: 1px solid var(--line); border-radius: 999px; padding: 2px 7px; color: var(--muted); }
  .tag.new { color: var(--accent); border-color: #b7d0c4; }
  .detail { background:#fff; border:1px solid var(--line); border-radius:12px; padding:12px; margin-bottom:12px; }
  .detail h2 { margin:0 0 4px; font-size:20px; }
  .detail p { margin: 8px 0; font-size: 14px; line-height: 1.45; }
  .detail a { color: var(--accent); }
  .detail img { width:100%; aspect-ratio: 3 / 2; object-fit: cover; border-radius: 8px; display:block; margin-bottom: 8px; }
  .close { float:right; border:1px solid var(--line); background:#fff; border-radius:8px; padding:4px 8px; font: 13px ui-sans-serif, system-ui, sans-serif; cursor:pointer; }
  .count { font-family: ui-sans-serif, system-ui, sans-serif; font-size: 13px; color: var(--muted); margin: 0 0 8px; }
  .leaflet-div-icon { background: transparent; border: 0; }
  .pin { background:#1f4d3a; color:#fff; border-radius: 999px; padding: 2px 6px; font: 600 11px ui-sans-serif, system-ui, sans-serif; white-space: nowrap; box-shadow: 0 1px 2px rgba(0,0,0,.25); display:inline-block; }
  .pin.mls { background:#1d4e89; }
  .pin.both { background:#5b3a8c; }
  .spin { background:#8a4b12; color:#fff; border-radius: 4px; padding: 2px 6px; font: 600 11px ui-sans-serif, system-ui, sans-serif; white-space: nowrap; display:inline-block; }
  @media (max-width: 820px) {
    main { display:flex; flex-direction:column; height: auto; }
    #map { height: 46vh; min-height: 300px; order: -1; width: 100%; }
    #list { overflow: visible; }
    .grid { grid-template-columns: 1fr; }
    html, body { height: auto; }
    .card img { aspect-ratio: 3 / 2; height: auto; }
  }
</style>
</head>
<body>
<header>
  <h1>Westlake &amp; Rollingwood homes</h1>
  <p class="sub">From Amy Rung’s Austin Luxury Network list and Unlock MLS Monday search, updated __UPDATED__.</p>
  <div class="controls">
    <input id="q" type="search" placeholder="Search address" aria-label="Search address">
    <div class="seg" id="source">
      <button data-v="all" class="on">All</button>
      <button data-v="aln">Luxury Network</button>
      <button data-v="mls">Unlock MLS</button>
    </div>
    <select id="sort" aria-label="Sort">
      <option value="price-asc">Price, low to high</option>
      <option value="price-desc">Price, high to low</option>
      <option value="dom">Newest on market</option>
    </select>
    <div class="schools">
      <label><input type="checkbox" id="schoolsOn" checked> Schools</label>
      <label><input type="checkbox" class="sg" data-g="Alpha School" checked> Alpha</label>
      <label><input type="checkbox" class="sg" data-g="St. Andrew's" checked> St. Andrew’s</label>
      <label><input type="checkbox" class="sg" data-g="St. Michael's" checked> St. Michael’s</label>
    </div>
  </div>
</header>
<main>
  <section id="list"></section>
  <div id="map"></div>
</main>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const DATA = __DATA__;
const state = { source: 'all', q: '', sort: 'price-asc', selected: null, schoolsOn: true, groups: { 'Alpha School': true, "St. Andrew's": true, "St. Michael's": true } };
const map = L.map('map', { scrollWheelZoom: true });
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap', maxZoom: 19 }).addTo(map);
let layer = L.layerGroup().addTo(map);

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function moneyShort(n) {
  if (n == null) return 'Request';
  if (n >= 1000000) return '$' + (n/1000000).toFixed(n % 1000000 === 0 ? 0 : 2).replace(/\.00$/, '') + 'M';
  return '$' + n.toLocaleString();
}
function visible() {
  const q = state.q.trim().toLowerCase();
  let rows = DATA.homes.filter(h => {
    if (state.source === 'aln' && !h.sources.includes('Austin Luxury Network')) return false;
    if (state.source === 'mls' && !h.sources.includes('Unlock MLS')) return false;
    if (q && !(h.address + ' ' + (h.city || '')).toLowerCase().includes(q)) return false;
    return true;
  });
  rows.sort((a,b) => {
    if (state.sort === 'dom') {
      const da = a.dom == null ? 9999 : a.dom;
      const db = b.dom == null ? 9999 : b.dom;
      return da - db;
    }
    const pa = a.price == null ? (state.sort === 'price-asc' ? 1e12 : -1) : a.price;
    const pb = b.price == null ? (state.sort === 'price-asc' ? 1e12 : -1) : b.price;
    return state.sort === 'price-desc' ? pb - pa : pa - pb;
  });
  return rows;
}
function facts(h) {
  const bits = [];
  if (h.beds != null) bits.push(h.beds + ' bd');
  if (h.bathNote) bits.push(h.bathNote.replace(', ', ' + ') + ' ba');
  else if (h.baths != null) bits.push(h.baths + ' ba');
  if (h.sqft) bits.push(h.sqft.toLocaleString() + ' sqft');
  if (h.acres) bits.push(h.acres + ' ac');
  if (h.dom != null) bits.push(h.dom + ' days on market');
  return bits.join(' · ');
}
function yn(v) { return v ? 'Yes' : 'No'; }
function detailHtml(sel) {
  let html = '<div class="detail" id="detail"><button class="close" id="closeDetail" type="button">Close</button>';
  if (sel.photo) html += '<img src="' + esc(sel.photo) + '" alt="' + esc(sel.address) + '">';
  html += '<h2>' + esc(sel.priceLabel) + '</h2><div class="addr">' + esc(sel.address) + (sel.city ? ', ' + esc(sel.city) : '') + (sel.zip ? ' ' + esc(sel.zip) : '') + '</div>';
  html += '<p class="meta">' + esc(facts(sel)) + '</p>';
  if (sel.desc) html += '<p>' + esc(sel.desc) + '</p>';
  const extras = [];
  if (sel.pool != null) extras.push('Pool: ' + yn(sel.pool));
  if (sel.view != null) extras.push('View: ' + yn(sel.view));
  if (sel.waterfront != null) extras.push('Waterfront: ' + yn(sel.waterfront));
  if (sel.year) extras.push('Built ' + esc(sel.year));
  if (extras.length) html += '<p class="meta">' + extras.join(' · ') + '</p>';
  html += '<div class="tags">';
  for (const s of sel.sources) html += '<span class="tag">' + esc(s) + '</span>';
  if (sel.recent) html += '<span class="tag new">Listed in the last 2 weeks</span>';
  html += '</div>';
  html += '<p>' + sel.urls.map(u => '<a href="' + esc(u.href) + '" target="_blank" rel="noopener">' + esc(u.label) + '</a>').join(' · ') + '</p></div>';
  return html;
}
function render() {
  const rows = visible();
  const list = document.getElementById('list');
  const sel = DATA.homes.find(h => h.id === state.selected);
  let html = '<p class="count">' + rows.length + (rows.length === 1 ? ' home' : ' homes') + '</p>';
  if (sel) html += detailHtml(sel);
  html += '<div class="grid">';
  for (const h of rows) {
    html += '<button class="card' + (h.id === state.selected ? ' sel' : '') + '" data-id="' + esc(h.id) + '">';
    if (h.photo) html += '<img src="' + esc(h.photo) + '" alt="' + esc(h.address) + '" loading="lazy" decoding="async">';
    html += '<div class="body"><div class="price">' + esc(h.priceLabel) + '</div><div class="addr">' + esc(h.address) + '</div><div class="meta">' + esc(facts(h)) + '</div><div class="tags">';
    for (const s of h.sources) html += '<span class="tag">' + esc(s) + '</span>';
    if (h.recent) html += '<span class="tag new">Listed in the last 2 weeks</span>';
    html += '</div></div></button>';
  }
  html += '</div>';
  list.innerHTML = html;
  list.querySelectorAll('.card').forEach(btn => btn.addEventListener('click', () => select(btn.dataset.id, true)));
  const close = document.getElementById('closeDetail');
  if (close) close.addEventListener('click', () => { state.selected = null; render(); });
  drawMap(rows);
}
function select(id, pan) {
  state.selected = state.selected === id && pan ? null : id;
  render();
  const h = DATA.homes.find(x => x.id === state.selected);
  if (pan && h && h.lat != null) map.panTo([h.lat, h.lng]);
  const d = document.getElementById('detail');
  if (d && state.selected) d.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}
function drawMap(rows) {
  layer.clearLayers();
  const bounds = [];
  rows.forEach(h => {
    if (h.lat == null) return;
    const cls = h.sources.length > 1 ? 'both' : (h.sources[0] === 'Unlock MLS' ? 'mls' : '');
    const icon = L.divIcon({ className: '', html: '<div class="pin ' + cls + '">' + moneyShort(h.price) + '</div>', iconSize: [54, 20], iconAnchor: [27, 10] });
    const m = L.marker([h.lat, h.lng], { icon }).addTo(layer);
    m.bindPopup('<strong>' + esc(h.priceLabel) + '</strong><br>' + esc(h.address));
    m.on('click', () => select(h.id, false));
    bounds.push([h.lat, h.lng]);
  });
  if (state.schoolsOn) {
    DATA.schools.forEach(s => {
      if (!state.groups[s.group]) return;
      const icon = L.divIcon({ className: '', html: '<div class="spin">' + esc(s.group) + '</div>', iconSize: [90, 20], iconAnchor: [45, 10] });
      const m = L.marker([s.lat, s.lng], { icon }).addTo(layer);
      m.bindPopup('<strong>' + esc(s.name) + '</strong><br>' + esc(s.address));
      bounds.push([s.lat, s.lng]);
    });
  }
  if (bounds.length && !state.selected) map.fitBounds(bounds, { padding: [28, 28] });
  else if (bounds.length && !map._fitted) { map.fitBounds(bounds, { padding: [28, 28] }); map._fitted = true; }
  setTimeout(() => map.invalidateSize(), 50);
}
document.getElementById('q').addEventListener('input', e => { state.q = e.target.value; state.selected = null; render(); });
document.getElementById('sort').addEventListener('change', e => { state.sort = e.target.value; render(); });
document.querySelectorAll('#source button').forEach(b => b.addEventListener('click', () => {
  state.source = b.dataset.v;
  document.querySelectorAll('#source button').forEach(x => x.classList.toggle('on', x === b));
  render();
}));
document.getElementById('schoolsOn').addEventListener('change', e => { state.schoolsOn = e.target.checked; drawMap(visible()); });
document.querySelectorAll('.sg').forEach(c => c.addEventListener('change', () => { state.groups[c.dataset.g] = c.checked; drawMap(visible()); }));
render();
window.addEventListener('resize', () => map.invalidateSize());
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default="/workspace/listings_snapshot.json")
    ap.add_argument("--photos", default="/workspace/web_photos")
    ap.add_argument("--out", default=HERE)
    a = ap.parse_args()
    build(a.snapshot, a.photos, a.out)


if __name__ == "__main__":
    main()
