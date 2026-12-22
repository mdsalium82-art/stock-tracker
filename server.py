#!/usr/bin/env python3
"""Stock Tracker — Adobe Stock download tracker (sample data until Apify is connected).
Python stdlib only. Set APIFY_TOKEN (and optionally APIFY_ACTOR_ID) in the
server environment to switch /api/search to live Apify Adobe Stock data.
Never put the token in code or GitHub."""
import json, os, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "8000"))
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
APIFY_ACTOR_ID = os.environ.get("APIFY_ACTOR_ID", "quarra~adobe-stock-scraper").strip()

# ---- Sample data (clearly labeled in UI; NOT live Adobe Stock data) ----
# type: vector|photo|illustration|video ; icon: svg key used by the page
SAMPLE = [
 dict(title="ID Card Icon Set", type="vector", downloads=1241, per_month=103, contributor="studio.mira", uploaded="12 Nov 2025", icon="idcard", keywords="id card badge identity icon"),
 dict(title="Corporate Badge Icon", type="vector", downloads=986, per_month=82, contributor="jordan.r", uploaded="28 Nov 2024", icon="badge", keywords="id card corporate badge icon", ai=True),
 dict(title="Lanyard with ID Badge", type="vector", downloads=874, per_month=73, contributor="anna.kovacs", uploaded="19 Oct 2024", icon="lanyard", keywords="id card lanyard badge"),
 dict(title="Employee ID Card Outline", type="vector", downloads=642, per_month=54, contributor="stploadeira", uploaded="12 Jan 2025", icon="idcard", keywords="employee id card outline"),
 dict(title="Security Badge Icon Flat", type="vector", downloads=518, per_month=43, contributor="mark.taylor", uploaded="21 Aug 2024", icon="badge", keywords="security badge id flat", ai=True),
 dict(title="ID Badge Mockup Icon", type="vector", downloads=342, per_month=29, contributor="lena.petrova", uploaded="30 Jul 2024", icon="cards", keywords="id badge mockup card"),
 dict(title="Wedding Invitation Floral Frame", type="illustration", downloads=2310, per_month=154, contributor="bloom.art", uploaded="03 Feb 2025", icon="flower", keywords="wedding invitation floral frame"),
 dict(title="Dental Care Icon Set", type="vector", downloads=1120, per_month=88, contributor="medicons", uploaded="17 Mar 2025", icon="tooth", keywords="dental tooth dentist icon"),
 dict(title="Home Solar Panel Icons", type="vector", downloads=760, per_month=61, contributor="eco.flat", uploaded="09 Apr 2025", icon="solar", keywords="solar panel home energy icon"),
 dict(title="Delivery Logistics Icon Set", type="vector", downloads=1985, per_month=132, contributor="shipshape", uploaded="22 Jan 2025", icon="truck", keywords="delivery logistics truck parcel icon"),
 dict(title="Business Team Working in Office", type="photo", downloads=1540, per_month=97, contributor="lensworks", uploaded="14 Dec 2024", icon="photo", keywords="business team office people"),
 dict(title="Healthy Food Bowl Top View", type="photo", downloads=1215, per_month=79, contributor="foodframe", uploaded="06 Feb 2025", icon="photo", keywords="healthy food bowl salad"),
 dict(title="City Skyline at Sunset", type="photo", downloads=980, per_month=64, contributor="urbanlens", uploaded="30 Nov 2024", icon="photo", keywords="city skyline sunset buildings"),
 dict(title="Cute Cat Illustration Pack", type="illustration", downloads=1760, per_month=118, contributor="pawdraw", uploaded="19 Jan 2025", icon="cat", keywords="cat cute animal illustration"),
 dict(title="Mountain Landscape Watercolor", type="illustration", downloads=890, per_month=57, contributor="aquarelle", uploaded="11 Oct 2024", icon="mountain", keywords="mountain landscape watercolor nature"),
 dict(title="Abstract Gradient Background", type="illustration", downloads=2640, per_month=176, contributor="hue.lab", uploaded="25 Feb 2025", icon="abstract", keywords="abstract gradient background wallpaper", ai=True),
 dict(title="Drone Flight Over Coastline", type="video", downloads=720, per_month=45, contributor="skyreel", uploaded="08 Mar 2025", icon="video", keywords="drone coast ocean aerial video"),
 dict(title="Coffee Pouring Slow Motion", type="video", downloads=655, per_month=41, contributor="brewfilms", uploaded="16 Jan 2025", icon="video", keywords="coffee pouring slow motion video"),
 dict(title="EV Charging Station Icons", type="vector", downloads=845, per_month=70, contributor="volt.icons", uploaded="27 Mar 2025", icon="ev", keywords="ev charging electric car icon"),
 dict(title="Telemedicine App Icon Set", type="vector", downloads=930, per_month=74, contributor="medicons", uploaded="05 Apr 2025", icon="phone", keywords="telemedicine doctor app icon"),
]

def sample_search(q, typ):
    q = (q or "").strip().lower()
    words = [w for w in q.split() if len(w) > 1]
    out = []
    for a in SAMPLE:
        if typ and typ != "all" and a["type"] != typ:
            continue
        hay = (a["title"] + " " + a["keywords"]).lower()
        if words and not any(w in hay for w in words):
            continue
        out.append(a)
    out.sort(key=lambda a: -a["downloads"])
    return out

def apify_search(q, typ):
    """Live route (used only when APIFY_TOKEN is set). Actor input/output
    fields differ per actor — normalize defensively; verify on first run."""
    url = (f"https://api.apify.com/v2/acts/{APIFY_ACTOR_ID}"
           f"/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=120")
    payload = {"search": q or "id card icon", "keyword": q or "id card icon",
               "maxItems": 60, "maxResults": 60, "sort": "downloads"}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=130) as r:
        items = json.loads(r.read().decode("utf-8", "replace"))
    out = []
    for it in items if isinstance(items, list) else []:
        t = str(it.get("contentType") or it.get("type") or "vector").lower()
        t = {"vectors": "vector", "photos": "photo", "illustrations": "illustration",
             "videos": "video"}.get(t, t)
        if typ and typ != "all" and t != typ:
            continue
        dl = it.get("downloads") or it.get("downloadCount") or 0
        out.append(dict(
            title=it.get("title") or it.get("name") or "Untitled", type=t,
            downloads=int(dl) if str(dl).isdigit() else 0,
            per_month=it.get("perMonth") or it.get("downloadsPerMonth") or 0,
            contributor=it.get("contributor") or it.get("author") or "—",
            uploaded=it.get("uploadDate") or it.get("uploaded") or "—",
            icon="idcard", keywords="", ai=bool(it.get("isAI") or it.get("ai")),
            thumbnail=it.get("thumbnail") or it.get("imageUrl") or ""))
    out.sort(key=lambda a: -a["downloads"])
    return out

def search(q, typ):
    if APIFY_TOKEN:
        try:
            return apify_search(q, typ), "live", None
        except Exception as e:  # fall back, but say so — never fake live
            return sample_search(q, typ), "sample", f"Live data error: {e}"
    return sample_search(q, typ), "sample", None

PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock Tracker — Adobe Stock Download Tracker</title>
<meta name="description" content="Stock Tracker: search Adobe Stock niches by keyword and see download counts, downloads per month, contributor and upload date. Find winning niches before you design.">
<meta property="og:title" content="Stock Tracker — Adobe Stock Download Tracker">
<meta property="og:description" content="See what actually sells on Adobe Stock: downloads, per-month performance and competition by keyword.">
<style>
*{box-sizing:border-box;margin:0;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
body{background:#f4f6fb;color:#0b1e3a;display:flex;min-height:100vh}
.side{width:230px;background:linear-gradient(180deg,#071a3d,#0a2450);color:#dbe6ff;padding:22px 16px;display:flex;flex-direction:column;gap:6px;position:sticky;top:0;height:100vh}
.logo{display:flex;gap:10px;align-items:center;color:#fff;font-weight:800;font-size:21px;line-height:1.05}
.logo .mark{width:42px;height:42px;border-radius:10px;background:#ff5a00;display:grid;place-items:center;font-size:22px}
.sub{font-size:10px;letter-spacing:.14em;color:#8fb0e8;margin:8px 2px 18px}
.nav a{display:flex;gap:10px;align-items:center;color:#dbe6ff;text-decoration:none;padding:11px 12px;border-radius:10px;font-size:15px}
.nav a.on{background:linear-gradient(90deg,#ff5a00,#2563eb);color:#fff;font-weight:700}
.nav a:hover{background:rgba(255,255,255,.08)}
.pro{margin-left:auto;background:#ff5a00;color:#fff;font-size:10px;font-weight:800;padding:2px 7px;border-radius:20px}
.ws{font-size:10px;letter-spacing:.14em;color:#8fb0e8;margin:20px 2px 6px}
.up{margin-top:auto;border:1px solid rgba(255,255,255,.18);border-radius:14px;padding:16px;background:rgba(255,255,255,.04)}
.up b{color:#fff}.up p{font-size:13px;margin:6px 0 12px;color:#c7d7f5}
.up button{width:100%;background:#ff5a00;color:#fff;border:0;padding:11px;border-radius:9px;font-weight:700;cursor:pointer}
main{flex:1;padding:26px 30px;max-width:1280px;margin:0 auto;width:100%}
h1{font-size:34px;letter-spacing:-.02em}.tag{color:#43597a;margin:6px 0 18px}
.badge{display:inline-block;background:#fff3e8;color:#c2410c;border:1px solid #fed7aa;font-weight:700;font-size:12.5px;padding:5px 11px;border-radius:20px;margin-bottom:14px}
.badge.live{background:#e8f8ee;color:#15803d;border-color:#bbf7d0}
.bar{display:flex;gap:12px}.bar .in{flex:1;display:flex;align-items:center;gap:10px;background:#fff;border:1px solid #dbe3f0;border-radius:14px;padding:0 16px;box-shadow:0 2px 10px rgba(11,30,58,.05)}
.bar input{flex:1;border:0;outline:0;font-size:16px;padding:17px 0;background:none}
.try{background:#eef2f9;border-radius:9px;padding:6px 10px;font-size:13px;color:#43597a;white-space:nowrap}
.go{background:#ff5a00;color:#fff;border:0;border-radius:14px;padding:0 34px;font-size:16px;font-weight:700;cursor:pointer}
.tabs{display:flex;gap:10px;flex-wrap:wrap;margin:18px 0 6px;align-items:center}
.tab{background:#fff;border:1px solid #dbe3f0;padding:10px 20px;border-radius:12px;font-size:15px;cursor:pointer;font-weight:600;color:#0b1e3a}
.tab.on{background:#ff5a00;border-color:#ff5a00;color:#fff}
.count{margin-left:auto;color:#43597a;font-size:14px}.count b{color:#ff5a00}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:16px 0 20px}
.stat{background:#fff;border:1px solid #e3eaf5;border-radius:16px;padding:18px;box-shadow:0 2px 10px rgba(11,30,58,.04)}
.stat small{color:#43597a}.stat .n{font-size:30px;font-weight:800;margin-top:4px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.card{background:#fff;border:1px solid #e3eaf5;border-radius:16px;overflow:hidden;box-shadow:0 2px 10px rgba(11,30,58,.05)}
.thumb{height:150px;background:linear-gradient(135deg,#eef3fb,#fdf1e7);display:grid;place-items:center;position:relative}
.thumb img{width:100%;height:100%;object-fit:cover}
.type{position:absolute;top:12px;left:12px;background:#fff;border:1px solid #c9d6ee;color:#1d4ed8;font-size:12px;font-weight:700;padding:3px 10px;border-radius:8px;text-transform:capitalize}
.ai{position:absolute;top:12px;right:12px;background:#fff;border-radius:8px;font-size:12px;font-weight:700;padding:3px 9px;color:#c2410c}
.body{padding:16px}.body h3{font-size:17px;margin-bottom:8px}
.dl{font-size:27px;font-weight:800}.dl span{font-size:13px;color:#43597a;font-weight:500}
.pm{color:#43597a;font-size:13.5px;margin:2px 0 12px}
.meta{display:flex;justify-content:space-between;align-items:center;border-top:1px solid #eef2f9;padding-top:12px;font-size:13px}
.meta .who b{display:block;font-size:13.5px}.meta .who{color:#43597a}
.save{background:#fff;border:1px solid #dbe3f0;border-radius:9px;padding:7px 14px;cursor:pointer;font-weight:600}
.empty{grid-column:1/-1;text-align:center;color:#43597a;padding:50px 10px;background:#fff;border-radius:16px;border:1px dashed #c9d6ee}
footer{color:#7a8cab;font-size:13px;margin:26px 0 8px;text-align:center}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}.stats{grid-template-columns:repeat(2,1fr)}}
@media(max-width:640px){body{flex-direction:column}.side{width:100%;height:auto;position:static;padding:14px}
.nav{display:flex;overflow-x:auto}.nav a{white-space:nowrap}.up,.ws{display:none}main{padding:18px 14px}
h1{font-size:26px}.grid{grid-template-columns:1fr}.try{display:none}.go{padding:0 20px}.count{margin-left:0}}
</style></head><body>
<aside class="side">
 <div class="logo"><span class="mark">📈</span><span>Stock<br>Tracker</span></div>
 <div class="sub">ADOBE STOCK ANALYTICS</div>
 <nav class="nav">
  <a class="on" href="#">🔍 Search</a><a href="#">🔥 Trending</a>
  <a href="#">💼 Portfolio</a><a href="#">▦ Heat Map</a>
  <a href="#">▤ Plans <span class="pro">PRO</span></a>
 </nav>
 <div class="ws">MY WORKSPACE</div>
 <nav class="nav"><a href="#">🔖 Saved Searches</a><a href="#">⬇ Exports</a></nav>
 <div class="up"><b>👑 Contributor Pro</b><p>Unlock unlimited keyword research &amp; heat maps.</p><button>Upgrade Now</button></div>
</aside>
<main>
 <h1>Find winning niches</h1>
 <p class="tag">Search Adobe Stock demand by keyword. See what actually sells.</p>
 <span class="badge" id="badge">Sample data — live data coming soon</span>
 <form class="bar" id="f"><div class="in">🔍<input id="q" placeholder="Search keyword, e.g. id card icon" value="id card icon">
 <span class="try">✦ Try: corporate badge mockup</span></div>
 <button class="go" type="submit">🔍 Search</button></form>
 <div class="tabs" id="tabs">
  <button class="tab on" data-t="all">▦ All</button><button class="tab" data-t="vector">✒ Vector</button>
  <button class="tab" data-t="photo">📷 Photo</button><button class="tab" data-t="illustration">🎨 Illustration</button>
  <button class="tab" data-t="video">▶ Video</button>
  <span class="count" id="count"></span></div>
 <section class="stats">
  <div class="stat"><small>Total results</small><div class="n" id="sTotal">—</div></div>
  <div class="stat"><small>Top downloads</small><div class="n" id="sTop">—</div></div>
  <div class="stat"><small>Avg per month</small><div class="n" id="sAvg">—</div></div>
  <div class="stat"><small>Competition</small><div class="n" id="sComp">—</div></div>
 </section>
 <section class="grid" id="grid"></section>
 <footer>Stock Tracker — built for stock contributors. Download numbers shown are sample data until live data is connected.</footer>
</main>
<script>
const ICONS={idcard:'🪪',badge:'🏷️',lanyard:'🎗️',cards:'🗂️',flower:'🌸',tooth:'🦷',solar:'☀️',truck:'🚚',photo:'🖼️',cat:'🐱',mountain:'⛰️',abstract:'🎨',video:'🎬',ev:'🔌',phone:'📱'};
let type='all';
const fmt=n=>Number(n||0).toLocaleString('en-US');
async function run(){
 const q=document.getElementById('q').value.trim();
 const t0=performance.now();
 const r=await fetch('/api/search?q='+encodeURIComponent(q)+'&type='+type);
 const d=await r.json(); const secs=((performance.now()-t0)/1000).toFixed(2);
 const b=document.getElementById('badge');
 if(d.source==='live'){b.textContent='Live data';b.classList.add('live');}
 else{b.textContent='Sample data — live data coming soon'+(d.error?' ('+d.error+')':'');b.classList.remove('live');}
 document.getElementById('count').innerHTML=fmt(d.results.length)+' results in <b>'+secs+'s</b>';
 const top=d.results.length?d.results[0].downloads:0;
 const avg=d.results.length?Math.round(d.results.reduce((s,a)=>s+ +a.per_month,0)/d.results.length):0;
 document.getElementById('sTotal').textContent=fmt(d.results.length);
 document.getElementById('sTop').textContent=fmt(top);
 document.getElementById('sAvg').textContent=fmt(avg);
 document.getElementById('sComp').textContent=d.results.length>12?'High':d.results.length>5?'Medium':'Low';
 document.getElementById('grid').innerHTML=d.results.length?d.results.map(a=>`
  <article class="card"><div class="thumb">${a.thumbnail?`<img src="${a.thumbnail}" alt="">`:`<span style="font-size:64px">${ICONS[a.icon]||'🪪'}</span>`}
   <span class="type">${a.type}s</span>${a.ai?'<span class="ai">● AI</span>':''}</div>
   <div class="body"><h3>${a.title}</h3>
   <div class="dl">${fmt(a.downloads)} <span>downloads</span></div>
   <div class="pm">${fmt(a.per_month)} / month</div>
   <div class="meta"><span class="who"><b>${a.contributor}</b>Uploaded: ${a.uploaded}</span>
   <button class="save">🔖 Save</button></div></div></article>`).join('')
  :'<div class="empty">No results. Try another keyword, e.g. “wedding”, “dental”, “solar”.</div>';
}
document.getElementById('f').addEventListener('submit',e=>{e.preventDefault();run();});
document.getElementById('tabs').addEventListener('click',e=>{
 const btn=e.target.closest('.tab'); if(!btn)return;
 document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
 btn.classList.add('on'); type=btn.dataset.t; run();});
run();
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path); qs = parse_qs(u.query)
        if u.path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif u.path == "/health":
            self._send(200, json.dumps({"ok": True, "source": "live" if APIFY_TOKEN else "sample"}),
                       "application/json")
        elif u.path == "/api/search":
            results, source, err = search(qs.get("q", [""])[0], qs.get("type", ["all"])[0])
            self._send(200, json.dumps({"source": source, "error": err, "results": results}),
                       "application/json")
        elif u.path == "/robots.txt":
            self._send(200, "User-agent: *\nAllow: /\n", "text/plain")
        else:
            self._send(404, "Not found", "text/plain")
    def log_message(self, *a):
        pass

if __name__ == "__main__":
    print(f"Stock Tracker on port {PORT} (source: {'live Apify' if APIFY_TOKEN else 'sample data'})")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
