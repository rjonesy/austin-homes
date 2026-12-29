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
<meta name="theme-color" content="#ffffff">
<title>Westlake &amp; Rollingwood homes</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Cpath d='M4 15 16 5l12 10v12H4z' fill='%23e35d56'/%3E%3C/svg%3E">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
  :root {
    --ink:#222222; --muted:#6a6a6a; --line:#ebebeb; --border:#dddddd;
    --accent:#d9534f; --shadow:0 2px 8px rgba(0,0,0,.08), 0 1px 2px rgba(0,0,0,.06);
    --header-h:146px;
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
  svg { width:18px; height:18px; flex:none; display:block; }

  header { position:sticky; top:0; z-index:1100; background:#fff; border-bottom:1px solid var(--line); padding:calc(16px + env(safe-area-inset-top)) 32px 12px; }
  .top { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(300px,1fr) .25fr; align-items:center; gap:24px; }
  @media(min-width:821px) { .search { grid-column:2; width:100%; } .brand { grid-column:1; } }
  .brand { display:flex; align-items:center; gap:12px; min-width:0; }
  .brand-icon { display:grid; place-items:center; width:40px; height:40px; border-radius:12px; background:#fff1ef; color:var(--accent); flex:none; }
  .brand-icon svg { width:23px; height:23px; }
  h1 { margin:0; font-size:18px; line-height:1.2; font-weight:700; letter-spacing:-.025em; }
  .sub { margin:4px 0 0; color:var(--muted); font-size:12px; line-height:1.35; }
  .search { max-width:480px; display:flex; align-items:center; gap:10px; width:100%; height:50px; padding:0 6px 0 20px; border:1px solid var(--border); border-radius:999px; background:#fff; box-shadow:0 3px 12px rgba(0,0,0,.08); transition:box-shadow .15s; }
  .search:focus-within { border-color:#bbb; box-shadow:0 4px 16px rgba(0,0,0,.13); }
  .search-icon { color:var(--ink); }
  #q { flex:1; min-width:0; border:0; outline:0; background:transparent; color:var(--ink); font-size:15px; padding:0; height:100%; }
  #q::placeholder { color:#666; opacity:1; }
  #q::-webkit-search-cancel-button { display:none; }
  #clearSearch { display:grid; place-items:center; width:32px; height:32px; border:0; border-radius:50%; background:transparent; cursor:pointer; }

  .filters { display:flex; align-items:center; justify-content:center; gap:8px; margin-top:12px; overflow-x:auto; scrollbar-width:none; padding:3px 2px; }
  .filters::-webkit-scrollbar { display:none; }
  .filter-group { display:flex; align-items:center; gap:8px; flex:none; }
  .divider { width:1px; height:22px; background:var(--border); flex:none; margin:0 6px; }
  .chip, .sort { position:relative; display:inline-flex; align-items:center; gap:6px; height:36px; padding:0 14px; border:1px solid var(--border); border-radius:999px; background:#fff; color:#444; font-size:13px; font-weight:500; white-space:nowrap; cursor:pointer; transition:background .15s, border-color .15s; flex:none; }
  .chip:hover, .sort:hover { border-color:#767676; }
  .chip.active, .school-chip:has(input:checked).enabled { background:#222; border-color:#222; color:#fff; }
  .school-chip input { position:absolute; opacity:0; width:1px; height:1px; margin:0; pointer-events:none; }
  .school-chip svg { width:15px; height:15px; }
  .school-chip:has(input:focus-visible) { outline:2px solid var(--accent); outline-offset:2px; }
  .dot { width:7px; height:7px; border-radius:50%; display:inline-block; background:var(--sc); flex:none; }
  .school-chip.active .dot, .school-chip:has(input:checked).enabled .dot { box-shadow:0 0 0 2px #fff; }
  .school-chip.off { background:#fff; color:#666; border-color:var(--border); }
  .sort { padding-right:12px; }
  .sort { padding-right:34px; }
  .sort select { position:absolute; inset:0; width:100%; height:100%; opacity:0; border:0; outline:0; font-size:16px; cursor:pointer; appearance:none; -webkit-appearance:none; }
  .sort svg { position:absolute; right:12px; pointer-events:none; width:15px; height:15px; }
  .sort:focus-within { outline:2px solid var(--ink); outline-offset:2px; }
  .alpha { --sc:#6c4fc4; }
  .andrew { --sc:#087f8c; }
  .michael { --sc:#2d6cb5; }

  main { display:grid; grid-template-columns:minmax(0,1fr) minmax(360px,37%); gap:24px; padding:24px 32px 0 32px; align-items:start; }
  #list { min-width:0; padding-bottom:48px; }
  .results-head { display:flex; align-items:baseline; justify-content:space-between; gap:12px; margin:0 0 18px; }
  .count { margin:0; font-size:22px; line-height:1.25; font-weight:650; letter-spacing:-.025em; }
  .sort-note { color:var(--muted); font-size:13px; white-space:nowrap; }
  .grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:32px 20px; }
  @media (min-width:1360px) { .grid { grid-template-columns:repeat(3,minmax(0,1fr)); column-gap:18px; } }
  .card { display:block; border:0; background:transparent; cursor:pointer; text-align:left; padding:0; color:inherit; width:100%; min-width:0; border-radius:14px; }
  .photo { position:relative; display:block; width:100%; aspect-ratio:4/3; overflow:hidden; border-radius:14px; background:#f0eeeb; box-shadow:0 1px 4px rgba(0,0,0,.06); transition:box-shadow .2s; }
  .photo img { width:100%; height:100%; object-fit:cover; display:block; transition:transform .35s ease; }
  .photo-empty { display:grid; place-items:center; height:100%; color:#999; }
  .card-body { display:block; padding:10px 1px 0; }
  .addr { display:block; font-size:15px; line-height:1.35; font-weight:650; color:var(--ink); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .location { display:block; color:var(--muted); font-size:14px; margin-top:1px; }
  .meta { display:block; color:var(--muted); font-size:14px; line-height:1.4; margin-top:2px; }
  .price-line { display:block; margin-top:4px; color:var(--ink); font-size:15px; line-height:1.4; }
  .price { font-weight:700; }
  .dom { color:var(--muted); font-weight:400; }
  .badges { position:absolute; top:12px; left:12px; right:12px; display:flex; flex-wrap:wrap; gap:5px; pointer-events:none; }
  .badges .tag { max-width:100%; }
  .tag { display:inline-flex; align-items:center; gap:5px; border-radius:999px; padding:5px 10px; background:rgba(255,255,255,.96); color:#222; font-size:11px; line-height:1.2; font-weight:600; box-shadow:0 1px 5px rgba(0,0,0,.1); }
  .tag.new::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--accent); }
  .source-badges { top:auto; bottom:12px; }
  @media (hover:hover) {
    .card:hover .photo img { transform:scale(1.025); }
    .card:hover .photo { box-shadow:0 6px 18px rgba(0,0,0,.12); }
  }
  .card.sel .photo { outline:2px solid #222; outline-offset:2px; }
  .empty { text-align:center; padding:64px 16px; border-radius:16px; background:#fafafa; }
  .empty h2 { font-size:20px; margin:0 0 8px; }
  .empty p { color:var(--muted); margin:0 0 20px; }
  .secondary { display:inline-flex; justify-content:center; align-items:center; gap:8px; padding:11px 18px; border-radius:12px; border:1px solid #222; background:#fff; color:#222; font-size:14px; font-weight:600; cursor:pointer; text-decoration:none; }
  .secondary:hover { background:#f7f7f7; }

  .map-panel { position:sticky; top:calc(var(--header-h) + 24px); height:calc(100vh - var(--header-h) - 48px); height:calc(100dvh - var(--header-h) - 48px); min-height:400px; border-radius:18px; overflow:hidden; isolation:isolate; background:#f3f3f0; border:1px solid var(--line); }
  #map { position:absolute; inset:0; z-index:0; background:#f3f3f0; font-family:inherit; }
  .leaflet-tile-pane { filter:grayscale(.65) brightness(1.04) contrast(.9); }
  .leaflet-container { font-family:inherit; }
  .leaflet-tile { opacity:.78; }
  .leaflet-control-zoom { border:0 !important; border-radius:12px !important; overflow:hidden; box-shadow:0 2px 10px rgba(0,0,0,.15) !important; margin-top:16px !important; margin-left:16px !important; }
  .leaflet-control-zoom a { color:#222 !important; width:36px !important; height:36px !important; line-height:36px !important; border-color:#eee !important; }
  .leaflet-control-attribution { font-size:10px; border-radius:8px 0 0 0; background:rgba(255,255,255,.85) !important; }
  .leaflet-div-icon { background:transparent; border:0; overflow:visible !important; }
  .pin { position:absolute; left:0; top:0; transform:translate(-50%,-50%); background:#fff; color:#222; border:1px solid rgba(0,0,0,.06); border-radius:999px; padding:5px 9px; font:700 12px/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; white-space:nowrap; box-shadow:0 2px 6px rgba(0,0,0,.18); cursor:pointer; transition:background .12s,color .12s; }
  .home-marker { transition:none; }
  .pin.active, .pin:hover { background:#222; color:#fff; }
  .spin { position:absolute; left:0; top:0; transform:translate(-50%,-50%); width:30px; height:30px; display:grid; place-items:center; background:var(--sc,#6c4fc4); color:#fff; border:2px solid #fff; border-radius:9px; box-shadow:0 2px 6px rgba(0,0,0,.22); cursor:pointer; }
  .spin svg { width:18px; height:18px; }
  .spin.active { box-shadow:0 0 0 3px #222,0 2px 6px rgba(0,0,0,.22); }
  .map-legend { position:absolute; z-index:500; top:16px; right:16px; display:flex; gap:10px; align-items:center; padding:8px 12px; border-radius:999px; background:#fff; box-shadow:var(--shadow); font-size:11px; font-weight:600; }
  .map-legend > span { display:flex; align-items:center; gap:4px; }
  .fit-map { position:absolute; z-index:500; top:108px; left:16px; width:36px; height:36px; display:grid; place-items:center; border:0; border-radius:12px; background:#fff; box-shadow:0 2px 10px rgba(0,0,0,.15); cursor:pointer; padding:0; }
  .preview { position:absolute; z-index:700; left:50%; bottom:28px; transform:translateX(-50%); width:calc(100% - 32px); max-width:440px; background:#fff; border-radius:16px; box-shadow:0 8px 28px rgba(0,0,0,.2); padding:10px; }
  .preview-card { display:flex; gap:12px; width:100%; min-width:0; border:0; padding:0; background:none; text-align:left; cursor:pointer; align-items:center; border-radius:12px; }
  .preview-photo { width:112px; height:112px; flex:none; border-radius:10px; object-fit:cover; display:block; background:#eee; }
  .preview-text { display:block; min-width:0; flex:1; padding-right:20px; }
  .preview-text .addr { padding-right:8px; }
  .preview-text .meta { font-size:12px; margin-top:4px; }
  .preview-text .price-line { font-size:14px; }
  .preview-text .dom { display:block; font-size:12px; margin-top:1px; }
  .preview-text .sep { display:none; }
  .preview-close { position:absolute; right:6px; top:6px; width:30px; height:30px; border:0; border-radius:50%; background:#fff; display:grid; place-items:center; cursor:pointer; padding:0; }
  .preview-close:hover, .circle-close:hover { background:#f2f2f2; }
  .preview-close svg { width:16px; height:16px; }
  .school-preview { display:flex; gap:12px; align-items:flex-start; padding:6px 30px 6px 6px; }
  .school-preview .school-symbol { width:40px; height:40px; border-radius:12px; display:grid; place-items:center; color:#fff; background:var(--sc); flex:none; }
  .school-preview strong { display:block; font-size:15px; }
  .school-preview p { margin:4px 0 0; color:var(--muted); }
  .view-toggle { display:none; }

  .overlay { position:fixed; inset:0; z-index:2000; background:rgba(0,0,0,.45); display:flex; align-items:center; justify-content:center; padding:28px; }
  .detail { position:relative; width:min(880px,100%); max-height:calc(100dvh - 56px); overflow-y:auto; overscroll-behavior:contain; background:#fff; border-radius:24px; box-shadow:0 20px 60px rgba(0,0,0,.25); }
  .detail-bar { position:sticky; top:0; z-index:5; height:0; display:flex; justify-content:flex-start; padding:0; pointer-events:none; }
  .circle-close { pointer-events:auto; position:absolute; top:16px; left:16px; width:40px; height:40px; display:grid; place-items:center; border:1px solid rgba(0,0,0,.06); border-radius:50%; background:#fff; box-shadow:var(--shadow); cursor:pointer; padding:0; }
  .detail-photo { aspect-ratio:16/10; border-radius:0; box-shadow:none; }
  .detail-photo .badges { top:22px; left:68px; }
  .detail-photo .source-badges { top:auto; bottom:16px; left:16px; }
  .detail-content { padding:26px 32px 32px; }
  .detail h2 { font-size:28px; line-height:1.2; letter-spacing:-.03em; margin:0 0 6px; }
  .detail-price-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:20px 0; margin-bottom:20px; border-bottom:1px solid var(--line); }
  .detail-price { font-size:25px; font-weight:700; letter-spacing:-.025em; }
  .detail-dom { color:var(--muted); margin-top:2px; }
  .stats { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:0; padding:0 0 22px; border-bottom:1px solid var(--line); }
  .stat dt { color:var(--muted); font-size:12px; }
  .stat { margin:0; }
  .stat dd { margin:3px 0 0; font-size:17px; font-weight:650; overflow-wrap:anywhere; }
  .detail h3 { font-size:19px; letter-spacing:-.015em; margin:24px 0 12px; }
  .description { margin:0; font-size:15px; line-height:1.7; color:#444; white-space:pre-line; overflow-wrap:anywhere; }
  .features { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 20px; margin:0; }
  .feature { display:flex; justify-content:space-between; gap:12px; padding:13px 0; border-bottom:1px solid var(--line); font-size:14px; }
  .feature dt { color:#444; }
  .feature dd { margin:0; font-weight:600; text-align:right; }
  .detail-tags { display:flex; flex-wrap:wrap; gap:6px; }
  .detail-tags .tag { background:#f5f5f5; box-shadow:none; }
  .source-links { display:flex; flex-wrap:wrap; gap:10px; margin-top:16px; }
  .source-link { display:inline-flex; align-items:center; justify-content:center; gap:10px; padding:13px 18px; border-radius:12px; background:#222; color:#fff; text-decoration:none; font-size:14px; font-weight:600; }
  .source-link:hover { background:#444; }
  body.locked { overflow:hidden; }

  @media (min-width:821px) and (max-width:1250px) {
    .top { grid-template-columns:minmax(0,1fr) minmax(260px,380px); }
    .filters { justify-content:flex-start; }
    header { padding-left:20px; padding-right:20px; }
    main { padding:20px 20px 0; gap:20px; }
    .map-panel { top:calc(var(--header-h) + 20px); }
  }
  @media (max-width:820px) {
    header { padding:calc(12px + env(safe-area-inset-top)) max(16px,env(safe-area-inset-right)) 4px max(16px,env(safe-area-inset-left)); }
    .top { display:flex; flex-direction:column; align-items:stretch; gap:10px; }
    .brand { gap:9px; }
    .brand-icon { width:32px; height:32px; border-radius:10px; }
    .brand-icon svg { width:19px; height:19px; }
    h1 { font-size:17px; }
    .sub { font-size:11px; margin-top:2px; }
    .search { height:44px; padding:0 6px 0 16px; width:100%; }
    #q { font-size:16px; }
    .filters { justify-content:flex-start; margin:6px 0 0; padding:2px 0 8px; gap:6px; flex-wrap:wrap; overflow:visible; }
    .filter-group { flex-wrap:nowrap; gap:5px; }
    .filters > .filter-group:last-child { width:100%; }
    .school-chip { flex:1 0 auto; justify-content:center; }
    .divider { display:none; }

    #source { gap:0; border:1px solid var(--border); border-radius:999px; padding:2px; height:32px; }
    #source .chip { border:0; height:26px; padding:0 8px; font-size:11px; }
    .sort { min-width:0; flex:1 1 0; padding-left:9px; padding-right:22px; font-size:11px; }
    #sortLabel { overflow:hidden; text-overflow:ellipsis; }
    .chip, .sort { height:32px; padding:0 9px; font-size:12px; gap:4px; }
    .sort { padding-right:27px; flex:1 0 auto; }
    .sort svg { right:8px; }
    .brand-icon { display:none; }
    main { display:block; padding:0; }
    #list { padding:18px 16px calc(110px + env(safe-area-inset-bottom)); }
    .results-head { margin-bottom:14px; }
    .count { font-size:20px; }
    .sort-note { font-size:12px; }
    .grid { grid-template-columns:minmax(0,1fr); gap:30px; }
    .addr { font-size:16px; }
    .meta { font-size:15px; }
    .price-line { font-size:15px; }
    .map-panel { position:fixed; inset:0; z-index:1500; height:100vh; height:100dvh; min-height:0; border:0; border-radius:0; visibility:hidden; pointer-events:none; }
    body.map-open .map-panel { visibility:visible; pointer-events:auto; }
    .leaflet-control-zoom { margin-top:calc(76px + env(safe-area-inset-top)) !important; }
    .fit-map { top:calc(168px + env(safe-area-inset-top)); }
    .map-legend { top:calc(16px + env(safe-area-inset-top)); right:16px; left:16px; justify-content:center; padding:12px; font-size:12px; gap:14px; }
    .view-toggle { display:flex; position:fixed; z-index:1600; left:50%; bottom:calc(20px + env(safe-area-inset-bottom)); transform:translateX(-50%); align-items:center; gap:8px; height:46px; padding:0 22px; border:0; border-radius:999px; background:#222; color:#fff; font-size:14px; font-weight:600; box-shadow:0 4px 16px rgba(0,0,0,.25); cursor:pointer; }
    .preview { bottom:calc(78px + env(safe-area-inset-bottom)); width:calc(100% - 24px); max-width:none; }
    .overlay { display:block; padding:0; background:#fff; }
    .detail { width:100%; height:100vh; height:100dvh; max-height:none; border-radius:0; }
    .detail-bar { height:calc(52px + env(safe-area-inset-top)); background:#fff; border-bottom:1px solid var(--line); align-items:center; pointer-events:auto; padding:env(safe-area-inset-top) 12px 0; }
    .circle-close { position:static; width:38px; height:38px; box-shadow:none; border:0; background:#f5f5f5; }
    .detail-photo .badges { top:12px; left:12px; }
    .detail-photo .source-badges { top:auto; bottom:12px; left:12px; }
    .detail-photo { aspect-ratio:4/3; }
    .detail-content { padding:20px 20px calc(32px + env(safe-area-inset-bottom)); }
    .detail h2 { font-size:24px; }
    .detail-price-row { padding:16px 0; margin-bottom:16px; }
    .detail-price { font-size:22px; }
    .stats { grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px 8px; }
    .source-link { flex:1 1 100%; }
  }
  @media (max-width:374px) {
    .filters { flex-wrap:nowrap; overflow-x:auto; margin-left:-16px; margin-right:-16px; padding-left:16px; padding-right:16px; }
    .filters > .filter-group:last-child { width:auto; }
  }
  @media (max-width:360px) {
    .sort-note { display:none; }
    .preview-photo { width:88px; height:96px; }
  }
  @media (prefers-reduced-motion:reduce) { * { transition:none !important; scroll-behavior:auto !important; } }
</style>
</head>
<body>
<header id="header">
  <div class="top">
    <div class="brand">
      <div class="brand-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 11 9-8 9 8"/><path d="M5 10v11h14V10M10 21v-7h4v7"/></svg></div>
      <div>
        <h1>Westlake &amp; Rollingwood homes</h1>
        <p class="sub">From Amy Rung’s Austin Luxury Network list and Unlock MLS Monday search, updated __UPDATED__.</p>
      </div>
    </div>
    <div class="search" role="search">
      <svg class="search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg>
      <input id="q" type="search" placeholder="Search address" aria-label="Search address" autocomplete="off" enterkeyhint="search">
      <button id="clearSearch" type="button" aria-label="Clear search" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
    </div>
  </div>
  <div class="filters" aria-label="Filters">
    <div class="filter-group" id="source" role="group" aria-label="Source">
      <button class="chip active" data-v="all" aria-pressed="true" type="button">All</button>
      <button class="chip" data-v="aln" aria-pressed="false" type="button">Luxury Network</button>
      <button class="chip" data-v="mls" aria-pressed="false" type="button">Unlock MLS</button>
    </div>
    <label class="sort" title="Sort homes">
      <span id="sortLabel">Price, low to high</span>
      <select id="sort" aria-label="Sort">
        <option value="price-asc">Price, low to high</option>
        <option value="price-desc">Price, high to low</option>
        <option value="dom">Newest on market</option>
      </select>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
    </label>
    <span class="divider" aria-hidden="true"></span>
    <div class="filter-group" role="group" aria-label="Schools on map">
      <label class="chip school-chip"><input type="checkbox" id="schoolsOn" checked><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v6c3 3 9 3 12 0v-6M22 9v7"/></svg>Schools</label>
      <label class="chip school-chip alpha"><input type="checkbox" class="sg" data-g="Alpha School" checked><span class="dot"></span>Alpha</label>
      <label class="chip school-chip andrew"><input type="checkbox" class="sg" data-g="St. Andrew's" checked><span class="dot"></span>St. Andrew’s</label>
      <label class="chip school-chip michael"><input type="checkbox" class="sg" data-g="St. Michael's" checked><span class="dot"></span>St. Michael’s</label>
    </div>
  </div>
</header>
<main>
  <section id="list" aria-label="Homes">
    <div class="results-head"><h2 class="count" id="count" aria-live="polite"></h2><span class="sort-note" id="sortNote"></span></div>
    <div class="grid" id="grid"></div>
    <div class="empty" id="empty" hidden><h2>No homes found</h2><p>Try another address or show homes from both sources.</p><button class="secondary" id="reset" type="button">Clear filters</button></div>
  </section>
  <aside class="map-panel" id="mapPanel" aria-label="Map of homes and schools">
    <div id="map"></div>
    <button class="fit-map" id="fitMap" type="button" title="Show all pins" aria-label="Show all pins"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5"/><circle cx="12" cy="12" r="3"/></svg></button>
    <div class="map-legend" id="legend"></div>
    <div class="preview" id="preview" hidden aria-live="polite"></div>
  </aside>
</main>
<button class="view-toggle" id="viewToggle" type="button" aria-pressed="false"></button>
<div class="overlay" id="overlay" hidden>
  <div class="detail" id="detail" role="dialog" aria-modal="true" aria-labelledby="detailTitle" tabindex="-1"></div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const DATA = __DATA__;
const $ = id => document.getElementById(id);
const state = { source:'all', q:'', sort:'price-asc', selected:null, school:null, hovered:null, mapOpen:false, detailOpen:false, schoolsOn:true, groups:{ 'Alpha School':true, "St. Andrew's":true, "St. Michael's":true } };
const mobile = window.matchMedia('(max-width:820px)');
const closeIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const capIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v6c3 3 9 3 12 0v-6M22 9v7"/></svg>';
const mapIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15m6-12v15"/></svg>';
const listIcon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/></svg>';

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function moneyShort(n) {
  if (n == null) return 'Request';
  if (n >= 1000000) return '$' + (n/1000000).toFixed(n % 1000000 === 0 ? 0 : 2).replace(/\.00$/, '') + 'M';
  return '$' + n.toLocaleString();
}
function schoolClass(group) {
  return group === 'Alpha School' ? 'alpha' : group === "St. Andrew's" ? 'andrew' : group === "St. Michael's" ? 'michael' : 'alpha';
}
function present(v) { return v !== null && v !== undefined && v !== ''; }
function isNew(h) { return h.dom != null && Number(h.dom) <= 14; }
function domText(h) {
  if (h.dom == null) return '';
  return Number(h.dom) === 0 ? 'Listed today' : h.dom + (Number(h.dom) === 1 ? ' day on market' : ' days on market');
}
function bathText(h) {
  if (h.bathNote) return h.bathNote.replace(', ', ' + ');
  return present(h.baths) ? String(h.baths) : null;
}
function facts(h) {
  const bits = [];
  if (h.beds != null) bits.push(h.beds + ' bd');
  const ba = bathText(h);
  if (ba) bits.push(ba + ' ba');
  if (h.sqft) bits.push(Number(h.sqft).toLocaleString() + ' sqft');
  if (h.acres) bits.push(h.acres + ' ac');
  return bits.join(' · ');
}
function priceLine(h) {
  const d = domText(h);
  return '<span class="price-line"><span class="price">' + esc(h.priceLabel || (h.price == null ? 'Upon request' : '$' + Number(h.price).toLocaleString())) + '</span>' +
    (d ? '<span class="dom"><span class="sep"> · </span>' + esc(d) + '</span>' : '') + '</span>';
}
function locationText(h) {
  return (h.city || '') + (h.zip ? (h.city ? ' ' : '') + h.zip : '');
}
function badges(h) {
  let out = '';
  if (isNew(h)) out += '<span class="badges"><span class="tag new">New this week</span></span>';
  out += '<span class="badges source-badges">' + h.sources.map(s =>
    '<span class="tag" title="' + esc(s) + '">' + esc(s === 'Austin Luxury Network' ? 'Luxury Network' : s) + '</span>'
  ).join('') + '</span>';
  return out;
}
function photoHtml(h, eager) {
  if (!h.photo) return '<span class="photo-empty">No photo available</span>';
  return '<img src="' + esc(h.photo) + '" alt="' + esc(h.address) + '"' + (eager ? '' : ' loading="lazy"') + ' decoding="async">';
}
function visible() {
  const q = state.q.trim().toLowerCase();
  const rows = DATA.homes.filter(h => {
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

let map = null, homeLayer = null, schoolLayer = null;
const homeMarkers = new Map();
let schoolMarkers = [];
if (window.L) {
  map = L.map('map', { scrollWheelZoom:false, zoomControl:true, zoomSnap:.25, zoomDelta:.5 }).setView([30.30,-97.79], 12);
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution:'&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',
    maxZoom:19
  }).addTo(map);
  homeLayer = L.layerGroup().addTo(map);
  schoolLayer = L.layerGroup().addTo(map);
  const osm = map.attributionControl;
  if (osm) osm.setPrefix(false);
  map.on('click', clearPreview);
  map.on('focus click', () => map.scrollWheelZoom.enable());
  $('map').addEventListener('mouseleave', () => map.scrollWheelZoom.disable());
} else {
  $('map').innerHTML = '<div class="empty"><h2>Map unavailable</h2><p>The map could not load. You can still browse the homes in the list.</p></div>';
}

function hasCoords(h) { return h.lat != null && h.lng != null; }
function markerIcon(html, className) {
  return L.divIcon({ className, html, iconSize:[0,0], iconAnchor:[0,0] });
}
function syncHighlight() {
  homeMarkers.forEach((m,id) => {
    const active = id === state.selected || id === state.hovered;
    const el = m.getElement();
    if (el) el.querySelector('.pin').classList.toggle('active', active);
    m.setZIndexOffset(active ? 2000 : 0);
  });
  schoolMarkers.forEach(({marker,school}) => {
    const el = marker.getElement();
    if (el) el.querySelector('.spin').classList.toggle('active', state.school === school.id);
  });
  document.querySelectorAll('.card').forEach(c => c.classList.toggle('sel', c.dataset.id === state.selected));
}
function hover(id) {
  if (state.hovered === id) return;
  state.hovered = id;
  syncHighlight();
}
function drawHomes(rows) {
  if (!map) return;
  homeLayer.clearLayers();
  homeMarkers.clear();
  rows.forEach(h => {
    if (!hasCoords(h)) return;
    const m = L.marker([h.lat,h.lng], {
      icon:markerIcon('<span class="pin">' + esc(moneyShort(h.price)) + '</span>', 'home-marker'),
      title:h.address + ', ' + (h.priceLabel || moneyShort(h.price)),
      keyboard:true
    }).addTo(homeLayer);
    const el = m.getElement();
    if (el) el.setAttribute('aria-label', h.address + ', ' + (h.priceLabel || moneyShort(h.price)));
    m.on('click', () => showHomePreview(h.id));
    m.on('mouseover', () => hover(h.id));
    m.on('mouseout', () => hover(null));
    homeMarkers.set(h.id,m);
  });
  syncHighlight();
}
function visibleSchools() {
  return state.schoolsOn ? DATA.schools.filter(s => state.groups[s.group]) : [];
}
function drawSchools() {
  if (!map) return;
  schoolLayer.clearLayers();
  schoolMarkers = [];
  visibleSchools().forEach(s => {
    const m = L.marker([s.lat,s.lng], {
      icon:markerIcon('<span class="spin ' + schoolClass(s.group) + '">' + capIcon + '</span>', 'school-marker'),
      title:s.name, zIndexOffset:500, keyboard:true
    }).addTo(schoolLayer);
    if (m.getElement()) m.getElement().setAttribute('aria-label', s.name);
    m.on('click', () => showSchoolPreview(s.id));
    schoolMarkers.push({marker:m,school:s});
  });
  syncHighlight();
}
function fitMap() {
  if (!map || $('map').clientWidth === 0) return;
  const bounds = visible().filter(hasCoords).map(h => [h.lat,h.lng]);
  visibleSchools().forEach(s => bounds.push([s.lat,s.lng]));
  if (!bounds.length) return;
  map.invalidateSize({pan:false});
  map.fitBounds(bounds, {
    paddingTopLeft:[42, mobile.matches ? 90 : 64],
    paddingBottomRight:[42, mobile.matches ? 100 : 48],
    maxZoom:15, animate:false
  });
}
function schoolLegend() {
  const groups = [
    ['Alpha School','Alpha','alpha'],
    ["St. Andrew's",'St. Andrew’s','andrew'],
    ["St. Michael's",'St. Michael’s','michael']
  ];
  const shown = groups.filter(g => state.schoolsOn && state.groups[g[0]]);
  $('legend').innerHTML = shown.map(g => '<span class="' + g[2] + '"><i class="dot"></i>' + g[1] + '</span>').join('');
  $('legend').hidden = shown.length === 0;
  document.querySelectorAll('.school-chip').forEach(label => {
    const input = label.querySelector('input');
    label.classList.toggle('enabled', input.id === 'schoolsOn' || state.schoolsOn);
  });
}
function clearPreview() {
  state.selected = null;
  state.school = null;
  $('preview').hidden = true;
  $('preview').innerHTML = '';
  syncHighlight();
}
function closePreviewButton() {
  return '<button class="preview-close" id="closePreview" type="button" aria-label="Close preview">' + closeIcon + '</button>';
}
function showHomePreview(id) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  state.selected = id;
  state.school = null;
  $('preview').innerHTML =
    '<button class="preview-card" type="button" id="previewCard">' +
    (h.photo ? '<img class="preview-photo" src="' + esc(h.photo) + '" alt="' + esc(h.address) + '">' : '<span class="preview-photo"></span>') +
    '<span class="preview-text"><span class="addr">' + esc(h.address) + '</span><span class="meta">' + esc(facts(h)) + '</span>' + priceLine(h) + '</span></button>' +
    closePreviewButton();
  $('preview').hidden = false;
  $('previewCard').addEventListener('click', () => launchDetail(h.id));
  $('closePreview').addEventListener('click', clearPreview);
  syncHighlight();
  if (map && hasCoords(h)) keepInView([h.lat,h.lng]);
}
function showSchoolPreview(id) {
  const s = DATA.schools.find(x => x.id === id);
  if (!s) return;
  state.selected = null;
  state.school = id;
  $('preview').innerHTML = '<div class="school-preview ' + schoolClass(s.group) + '"><span class="school-symbol">' + capIcon + '</span><div><strong>' + esc(s.name) + '</strong><p>' + esc(s.address) + '</p></div></div>' + closePreviewButton();
  $('preview').hidden = false;
  $('closePreview').addEventListener('click', clearPreview);
  syncHighlight();
  if (map) keepInView([s.lat,s.lng]);
}
function keepInView(latlng) {
  const p = map.latLngToContainerPoint(latlng);
  const size = map.getSize();
  const panel = $('mapPanel').getBoundingClientRect();
  const preview = $('preview').getBoundingClientRect();
  const bottom = preview.top - panel.top - 24;
  let dx = 0, dy = 0;
  if (p.x < 36) dx = p.x - 36;
  else if (p.x > size.x - 36) dx = p.x - (size.x - 36);
  if (p.y < 55) dy = p.y - 55;
  else if (p.y > bottom) dy = p.y - bottom;
  if (dx || dy) map.panBy([dx,dy], {animate:false});
}
function featureValue(v) {
  if (!present(v)) return 'Not listed';
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  return String(v);
}
function detailHtml(h) {
  const stats = [
    ['Bedrooms', present(h.beds) ? h.beds : 'Not listed'],
    ['Bathrooms', bathText(h) || 'Not listed'],
    ['Living area', h.sqft ? Number(h.sqft).toLocaleString() + ' sqft' : 'Not listed'],
    ['Lot size', h.acres ? h.acres + ' acres' : 'Not listed']
  ];
  const features = [
    ['Pool',featureValue(h.pool)],
    ['View',featureValue(h.view)],
    ['Waterfront',featureValue(h.waterfront)],
    ['Year built',featureValue(h.year)]
  ];
  const address = esc(h.address);
  return '<div class="detail-bar"><button class="circle-close" id="closeDetail" type="button" aria-label="Close details">' + closeIcon + '</button></div>' +
    '<div class="photo detail-photo">' + photoHtml(h,true) + badges(h) + '</div>' +
    '<div class="detail-content"><h2 id="detailTitle">' + address + '</h2><div class="location">' + esc(locationText(h)) + '</div>' +
    '<div class="detail-price-row"><div><div class="detail-price">' + esc(h.priceLabel || (h.price == null ? 'Upon request' : '$' + Number(h.price).toLocaleString())) + '</div>' +
    (domText(h) ? '<div class="detail-dom">' + esc(domText(h)) + '</div>' : '') + '</div>' +
    '<div class="detail-tags">' + h.sources.map(s => '<span class="tag">' + esc(s) + '</span>').join('') +
    (h.status ? '<span class="tag">' + esc(h.status) + '</span>' : '') + '</div></div>' +
    '<dl class="stats">' + stats.map(s => '<div class="stat"><dt>' + s[0] + '</dt><dd>' + esc(s[1]) + '</dd></div>').join('') + '</dl>' +
    '<h3>About this home</h3><p class="description">' + esc(h.desc || 'No description was provided for this home. See the source listing for more details.') + '</p>' +
    '<h3>Home features</h3><dl class="features">' + features.map(f => '<div class="feature"><dt>' + f[0] + '</dt><dd>' + esc(f[1]) + '</dd></div>').join('') + '</dl>' +
    '<div class="source-links">' + (h.urls || []).map(u => '<a class="source-link" href="' + esc(u.href) + '" target="_blank" rel="noopener">View on ' + esc(u.label) +
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 17 17 7M7 7h10v10"/></svg></a>').join('') + '</div></div>';
}

let detailReturnFocus = null;
function syncView() {
  const mapMode = mobile.matches && state.mapOpen;
  document.body.classList.toggle('map-open',mapMode);
  document.body.classList.toggle('locked', mapMode || state.detailOpen);
  $('viewToggle').innerHTML = mapMode ? listIcon + 'List' : mapIcon + 'Map';
  $('viewToggle').setAttribute('aria-pressed', String(mapMode));
  $('header').inert = mapMode || state.detailOpen;
  $('list').inert = mapMode || state.detailOpen;
  $('mapPanel').inert = state.detailOpen || (mobile.matches && !state.mapOpen);
  $('viewToggle').inert = state.detailOpen;
}
function setMapOpen(open) {
  state.mapOpen = open;
  syncView();
  if (map) {
    map.invalidateSize({pan:false});
    if (open) {
      fitMapKeep();
    }
  }
}
let lastMapWasMobile = false;
function fitMapKeep() {
  if (!map) return;
  if (state.selected || state.school) {
    const h = state.selected ? DATA.homes.find(x => x.id === state.selected) : DATA.schools.find(x => x.id === state.school);
    fitMap();
    if (h && hasCoords(h)) keepInView([h.lat,h.lng]);
  } else fitMap();
}
function openDetail(id) {
  const h = DATA.homes.find(x => x.id === id);
  if (!h) return;
  detailReturnFocus = document.activeElement;
  $('detail').innerHTML = detailHtml(h);
  $('overlay').hidden = false;
  $('detail').scrollTop = 0;
  state.detailOpen = true;
  state.hovered = null;
  syncView();
  $('closeDetail').addEventListener('click', () => requestCloseDetail());
  $('closeDetail').focus({preventScroll:true});
}
function closeDetail() {
  if (!state.detailOpen) return;
  state.detailOpen = false;
  $('overlay').hidden = true;
  $('detail').innerHTML = '';
  syncView();
  if (detailReturnFocus && document.contains(detailReturnFocus)) detailReturnFocus.focus({preventScroll:true});
}
function requestCloseDetail() {
  if (history.state && history.state.homesView === 'detail') history.back();
  else closeDetail();
}
function syncHistory(kind) {
  try {
    if (kind === 'detail') history.pushState({homesView:'detail'}, '');
    else if (kind === 'map') history.pushState({homesView:'map'}, '');
  } catch(e) { /* The views still work when history is unavailable. */ }
}
function launchDetail(id) {
  openDetail(id);
  syncHistory('detail');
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
window.addEventListener('popstate', () => {
  const view = history.state && history.state.homesView;
  if (state.detailOpen && view !== 'detail') closeDetail();
  if (state.mapOpen && view !== 'map' && view !== 'detail') setMapOpen(false);
});

function render(refit) {
  const rows = visible();
  $('count').textContent = rows.length + (rows.length === 1 ? ' home' : ' homes');
  $('sortNote').textContent = $('sort').selectedOptions[0].textContent;
  $('sortLabel').textContent = $('sortNote').textContent;
  $('clearSearch').hidden = !state.q;
  document.querySelectorAll('#source button').forEach(b => {
    const on = b.dataset.v === state.source;
    b.classList.toggle('active',on);
    b.setAttribute('aria-pressed',String(on));
  });
  $('grid').innerHTML = rows.map((h,i) =>
    '<button class="card" type="button" data-id="' + esc(h.id) + '">' +
    '<span class="photo">' + photoHtml(h,i < 3) + badges(h) + '</span>' +
    '<span class="card-body"><span class="addr" title="' + esc(h.address) + '">' + esc(h.address) + '</span>' +
    '<span class="meta">' + esc(facts(h)) + '</span>' + priceLine(h) + '</span></button>'
  ).join('');
  $('empty').hidden = rows.length !== 0;
  $('grid').hidden = rows.length === 0;
  state.hovered = null;
  if (state.selected && !rows.some(h => h.id === state.selected)) clearPreview();
  drawHomes(rows);
  if (refit) fitMap();
  syncHeader();
}

$('grid').addEventListener('click', e => {
  const c = e.target.closest('.card');
  if (c) launchDetail(c.dataset.id);
});
$('grid').addEventListener('mouseover', e => {
  const c = e.target.closest('.card');
  if (c && window.matchMedia('(hover:hover)').matches) hover(c.dataset.id);
});
$('grid').addEventListener('mouseout', e => {
  const c = e.target.closest('.card');
  if (c && !c.contains(e.relatedTarget)) hover(null);
});
$('q').addEventListener('input', e => { state.q = e.target.value; render(true); });
$('q').addEventListener('keydown', e => { if (e.key === 'Enter') $('q').blur(); });
$('clearSearch').addEventListener('click', () => { $('q').value = ''; state.q = ''; render(true); $('q').focus(); });
$('sort').addEventListener('change', e => { state.sort = e.target.value; render(false); });
document.querySelectorAll('#source button').forEach(b => b.addEventListener('click', () => { state.source = b.dataset.v; render(true); }));
$('reset').addEventListener('click', () => { state.q = ''; state.source = 'all'; $('q').value = ''; render(true); });

function changeSchools() {
  $('schoolsOn').checked = state.schoolsOn;
  document.querySelectorAll('.sg').forEach(c => { c.checked = !!state.groups[c.dataset.g]; });
  if (state.school && !visibleSchools().some(s => s.id === state.school)) clearPreview();
  drawSchools();
  schoolLegend();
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
$('fitMap').addEventListener('click', fitMap);
$('viewToggle').addEventListener('click', toggleView);
$('overlay').addEventListener('click', e => { if (e.target === $('overlay')) requestCloseDetail(); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if (state.detailOpen) requestCloseDetail();
    else if (!$('preview').hidden) clearPreview();
    else if (mobile.matches && state.mapOpen) toggleView();
  }
  if (e.key === 'Tab' && state.detailOpen) {
    const items = Array.from($('detail').querySelectorAll('button,a[href],input,select,[tabindex="0"]')).filter(el => !el.disabled && el.getClientRects().length);
    if (!items.length) return;
    const first = items[0], last = items[items.length-1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === $('detail'))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});
function syncHeader() {
  document.documentElement.style.setProperty('--header-h', $('header').getBoundingClientRect().height + 'px');
}
if (window.ResizeObserver) new ResizeObserver(syncHeader).observe($('header'));
mobile.addEventListener('change', () => {
  syncView();
  setTimeout(() => { if (map) { map.invalidateSize({pan:false}); if (!mobile.matches || state.mapOpen) fitMap(); } },50);
});
window.addEventListener('resize', () => { syncHeader(); if (map) map.invalidateSize({pan:false}); });

try { if (history.state && history.state.homesView) history.replaceState(null,''); } catch(e) {}
drawSchools();
schoolLegend();
syncView();
render(true);
window.addEventListener('load', () => { syncHeader(); if (map) map.invalidateSize({pan:false}); });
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
