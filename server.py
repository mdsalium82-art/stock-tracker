#!/usr/bin/env python3
"""Stock Tracker — Adobe Stock download tracker (sample data until Apify is connected).
Python stdlib only. Set APIFY_TOKEN (and optionally APIFY_ACTOR_ID) in the
server environment to switch /api/search to live Apify Adobe Stock data.
Never put the token in code or GitHub."""
import json, os, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "8000"))
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
APIFY_ACTOR_ID = os.environ.get("APIFY_ACTOR_ID", "quarra~adobe-stock-scraper").strip()

# ---- Sample data (clearly labeled in UI; NOT live Adobe Stock data) ----
# type: vector|photo|illustration|video|template|3d ; icon: svg/emoji key
SAMPLE = [
 dict(title="ID Card Icon Set", type="vector", downloads=1241, per_month=103, contributor="studio.mira", uploaded="12 Nov 2025", icon="idcard", keywords="id card badge identity icon business", featured=True),
 dict(title="Corporate Badge Icon", type="vector", downloads=986, per_month=82, contributor="jordan.r", uploaded="28 Nov 2024", icon="badge", keywords="id card corporate badge icon business", ai=True),
 dict(title="Lanyard with ID Badge", type="vector", downloads=874, per_month=73, contributor="anna.kovacs", uploaded="19 Oct 2024", icon="lanyard", keywords="id card lanyard badge business"),
 dict(title="Employee ID Card Outline", type="vector", downloads=642, per_month=54, contributor="stploadeira", uploaded="12 Jan 2025", icon="idcard", keywords="employee id card outline business people"),
 dict(title="Security Badge Icon Flat", type="vector", downloads=518, per_month=43, contributor="mark.taylor", uploaded="21 Aug 2024", icon="badge", keywords="security badge id flat technology", ai=True),
 dict(title="ID Badge Mockup Icon", type="vector", downloads=342, per_month=29, contributor="lena.petrova", uploaded="30 Jul 2024", icon="cards", keywords="id badge mockup card business"),
 dict(title="Wedding Invitation Floral Frame", type="illustration", downloads=2310, per_month=154, contributor="bloom.art", uploaded="03 Feb 2025", icon="flower", keywords="wedding invitation floral frame lifestyle", featured=True),
 dict(title="Dental Care Icon Set", type="vector", downloads=1120, per_month=88, contributor="medicons", uploaded="17 Mar 2025", icon="tooth", keywords="dental tooth dentist icon education"),
 dict(title="Home Solar Panel Icons", type="vector", downloads=760, per_month=61, contributor="eco.flat", uploaded="09 Apr 2025", icon="solar", keywords="solar panel home energy icon nature technology"),
 dict(title="Delivery Logistics Icon Set", type="vector", downloads=1985, per_month=132, contributor="shipshape", uploaded="22 Jan 2025", icon="truck", keywords="delivery logistics truck parcel icon business travel", featured=True),
 dict(title="Business Team Working in Office", type="photo", downloads=1540, per_month=97, contributor="lensworks", uploaded="14 Dec 2024", icon="photo", keywords="business team office people technology"),
 dict(title="Healthy Food Bowl Top View", type="photo", downloads=1215, per_month=79, contributor="foodframe", uploaded="06 Feb 2025", icon="photo", keywords="healthy food bowl salad lifestyle"),
 dict(title="City Skyline at Sunset", type="photo", downloads=980, per_month=64, contributor="urbanlens", uploaded="30 Nov 2024", icon="photo", keywords="city skyline sunset buildings travel background"),
 dict(title="Cute Cat Illustration Pack", type="illustration", downloads=1760, per_month=118, contributor="pawdraw", uploaded="19 Jan 2025", icon="cat", keywords="cat cute animal illustration nature"),
 dict(title="Mountain Landscape Watercolor", type="illustration", downloads=890, per_month=57, contributor="aquarelle", uploaded="11 Oct 2024", icon="mountain", keywords="mountain landscape watercolor nature travel background"),
 dict(title="Abstract Gradient Background", type="illustration", downloads=2640, per_month=176, contributor="hue.lab", uploaded="25 Feb 2025", icon="abstract", keywords="abstract gradient background wallpaper technology", ai=True, featured=True),
 dict(title="Drone Flight Over Coastline", type="video", downloads=720, per_month=45, contributor="skyreel", uploaded="08 Mar 2025", icon="video", keywords="drone coast ocean aerial video nature travel"),
 dict(title="Coffee Pouring Slow Motion", type="video", downloads=655, per_month=41, contributor="brewfilms", uploaded="16 Jan 2025", icon="video", keywords="coffee pouring slow motion video food lifestyle"),
 dict(title="EV Charging Station Icons", type="vector", downloads=845, per_month=70, contributor="volt.icons", uploaded="27 Mar 2025", icon="ev", keywords="ev charging electric car icon technology travel"),
 dict(title="Telemedicine App Icon Set", type="vector", downloads=930, per_month=74, contributor="medicons", uploaded="05 Apr 2025", icon="phone", keywords="telemedicine doctor app icon technology people"),
 dict(title="Business Presentation Template Pack", type="template", downloads=1430, per_month=95, contributor="decklab", uploaded="18 Feb 2025", icon="cards", keywords="business presentation template slides education"),
 dict(title="Social Media Post Templates", type="template", downloads=610, per_month=52, contributor="postcraft", uploaded="02 Apr 2025", icon="phone", keywords="social media template post business lifestyle", ai=True),
 dict(title="3D Render of Smartphone Mockup", type="3d", downloads=1085, per_month=81, contributor="renderfox", uploaded="24 Mar 2025", icon="phone", keywords="3d smartphone mockup render technology"),
 dict(title="3D Abstract Shapes Background", type="3d", downloads=495, per_month=47, contributor="hue.lab", uploaded="15 Apr 2025", icon="abstract", keywords="3d abstract shapes background render", ai=True),
 dict(title="Online Education Icon Set", type="vector", downloads=1345, per_month=99, contributor="learnicons", uploaded="07 Mar 2025", icon="cards", keywords="education online learning school icon technology people"),
 dict(title="Travel Landmarks Flat Icons", type="vector", downloads=770, per_month=58, contributor="wander.flat", uploaded="20 Dec 2024", icon="mountain", keywords="travel landmarks flat icon nature"),
]

def _date(a):
    try:
        return datetime.strptime(a.get("uploaded", ""), "%d %b %Y")
    except Exception:
        return datetime.min

def _filter_sort(items, q, typ, sort, ai):
    q = (q or "").strip().lower()
    words = [w for w in q.split() if len(w) > 1]
    out = []
    for a in items:
        if typ and typ != "all" and a["type"] != typ:
            continue
        if ai == "ai" and not a.get("ai"):
            continue
        if ai == "exclude" and a.get("ai"):
            continue
        hay = (a["title"] + " " + a.get("keywords", "")).lower()
        score = sum(1 for w in words if w in hay)
        if words and score == 0:
            continue
        b = dict(a); b["_score"] = score
        out.append(b)
    if sort == "newest":
        out.sort(key=lambda a: (_date(a), a["downloads"]), reverse=True)
    elif sort == "featured":
        out.sort(key=lambda a: (bool(a.get("featured")), a["downloads"]), reverse=True)
    elif sort == "most_downloaded":
        out.sort(key=lambda a: -a["downloads"])
    elif sort == "undiscovered":
        # Rising but not yet saturated: strong monthly rate vs total downloads.
        out.sort(key=lambda a: -(a["per_month"] / max(a["downloads"], 1)))
    else:  # relevance
        out.sort(key=lambda a: (a["_score"], a["downloads"]), reverse=True)
    for a in out:
        a.pop("_score", None)
    return out

def sample_search(q, typ, sort="relevance", ai="all"):
    return _filter_sort(SAMPLE, q, typ, sort, ai)

def apify_search(q, typ, sort="relevance", ai="all"):
    """Live route (used only when APIFY_TOKEN is set). Actor input/output
    fields differ per actor — normalize defensively; verify on first run."""
    url = (f"https://api.apify.com/v2/acts/{APIFY_ACTOR_ID}"
           f"/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=120")
    payload = {"search": q or "id card icon", "keyword": q or "id card icon",
               "maxItems": 60, "maxResults": 60, "sort": sort}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=130) as r:
        items = json.loads(r.read().decode("utf-8", "replace"))
    out = []
    for it in items if isinstance(items, list) else []:
        t = str(it.get("contentType") or it.get("type") or "vector").lower()
        t = {"vectors": "vector", "photos": "photo", "illustrations": "illustration",
             "videos": "video", "templates": "template"}.get(t, t)
        dl = it.get("downloads") or it.get("downloadCount") or 0
        out.append(dict(
            title=it.get("title") or it.get("name") or "Untitled", type=t,
            downloads=int(dl) if str(dl).isdigit() else 0,
            per_month=it.get("perMonth") or it.get("downloadsPerMonth") or 0,
            contributor=it.get("contributor") or it.get("author") or "—",
            uploaded=it.get("uploadDate") or it.get("uploaded") or "—",
            icon="idcard", keywords=it.get("keywords") or "",
            ai=bool(it.get("isAI") or it.get("ai")),
            featured=bool(it.get("featured")),
            thumbnail=it.get("thumbnail") or it.get("imageUrl") or ""))
    # Live results already match the keyword; only apply type/ai/sort locally.
    return _filter_sort(out, "", typ, sort, ai)

def search(q, typ, sort="relevance", ai="all"):
    if APIFY_TOKEN:
        try:
            return apify_search(q, typ, sort, ai), "live", None
        except Exception as e:  # fall back, but say so — never fake live
            return sample_search(q, typ, sort, ai), "sample", f"Live data error: {e}"
    return sample_search(q, typ, sort, ai), "sample", None

PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock Tracker — Adobe Stock Download Tracker</title>
<meta name="description" content="Stock Tracker: search Adobe Stock niches by keyword and see download counts, downloads per month, contributor and upload date. Find winning niches before you design.">
<meta property="og:title" content="Stock Tracker — Adobe Stock Download Tracker">
<meta property="og:description" content="See what actually sells on Adobe Stock: downloads, per-month performance and competition by keyword.">
<style>
:root{--bg:#f4f6fb;--card:#fff;--ink:#0b1e3a;--mut:#43597a;--line:#dbe3f0;--navy:#071a3d;--orange:#ff5a00;--soft:#eef2f9}
body.dark{--bg:#0a1428;--card:#111f3d;--ink:#eaf1ff;--mut:#a9bde0;--line:#263a63;--soft:#16294f}
*{box-sizing:border-box;margin:0;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
body{background:var(--bg);color:var(--ink);min-height:100vh}
a{color:inherit}
.top{position:sticky;top:0;z-index:20;background:var(--card);border-bottom:1px solid var(--line)}
.topin{max-width:1240px;margin:0 auto;padding:12px 18px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.logo{display:flex;gap:9px;align-items:center;font-weight:800;font-size:20px;text-decoration:none}
.logo .mark{width:38px;height:38px;border-radius:10px;background:var(--orange);display:grid;place-items:center;font-size:20px}
.pillnav{display:flex;gap:4px;background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:4px;flex-wrap:wrap}
.pillnav button{border:0;background:none;color:var(--ink);padding:8px 15px;border-radius:999px;font-size:14.5px;font-weight:600;cursor:pointer;display:flex;gap:6px;align-items:center}
.pillnav button.on{background:var(--navy);color:#fff}
body.dark .pillnav button.on{background:var(--orange)}
.pro{background:var(--orange);color:#fff;font-size:9.5px;font-weight:800;padding:2px 6px;border-radius:20px;letter-spacing:.04em}
.right{margin-left:auto;display:flex;gap:9px;align-items:center}
.btn{border:1px solid var(--line);background:var(--card);color:var(--ink);padding:10px 18px;border-radius:999px;font-weight:700;cursor:pointer;font-size:14.5px}
.btn.orange{background:var(--orange);border-color:var(--orange);color:#fff;letter-spacing:.03em}
.btn.icon{padding:10px 13px}
main{max-width:1240px;margin:0 auto;padding:34px 18px 20px}
.hero{text-align:center;margin:8px 0 22px}
h1{font-size:42px;letter-spacing:-.02em}
h1 .hl{color:var(--orange)}
.tag{color:var(--mut);margin:10px auto 14px;font-size:17px;max-width:640px}
.badge{display:inline-block;background:#fff3e8;color:#c2410c;border:1px solid #fed7aa;font-weight:700;font-size:12.5px;padding:5px 12px;border-radius:20px}
.badge.live{background:#e8f8ee;color:#15803d;border-color:#bbf7d0}
.searchcard{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:18px;box-shadow:0 6px 24px rgba(11,30,58,.07)}
.bar{display:flex;gap:10px;flex-wrap:wrap}
.bar .in{flex:1;min-width:220px;display:flex;align-items:center;gap:9px;background:var(--bg);border:1px solid var(--line);border-radius:14px;padding:0 8px 0 16px}
.bar input{flex:1;border:0;outline:0;font-size:16px;padding:16px 0;background:none;color:var(--ink);min-width:0}
.paste{border:0;background:var(--soft);color:var(--mut);border-radius:9px;padding:7px 12px;font-size:13px;font-weight:600;cursor:pointer;white-space:nowrap}
.go{background:var(--orange);color:#fff;border:0;border-radius:14px;padding:0 32px;font-size:16px;font-weight:700;cursor:pointer;min-height:52px}
.ghost{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:14px;padding:0 18px;font-size:15px;font-weight:700;cursor:pointer;min-height:52px;display:flex;gap:7px;align-items:center}
.filters{display:flex;gap:22px;flex-wrap:wrap;align-items:end;margin-top:16px}
.f label{display:block;font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--mut);margin-bottom:6px}
.f select{background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:11px;padding:11px 14px;font-size:15px;font-weight:600;cursor:pointer}
.radios{display:flex;gap:4px;background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:4px}
.radios button{border:0;background:none;color:var(--ink);padding:8px 14px;border-radius:999px;font-size:14px;font-weight:600;cursor:pointer}
.radios button.on{background:var(--navy);color:#fff}
body.dark .radios button.on{background:var(--orange)}
.tabs{display:flex;gap:9px;flex-wrap:wrap;margin:20px 0 4px;align-items:center}
.tab{background:var(--card);border:1px solid var(--line);padding:10px 19px;border-radius:12px;font-size:15px;cursor:pointer;font-weight:600;color:var(--ink)}
.tab.on{background:var(--orange);border-color:var(--orange);color:#fff}
.count{margin-left:auto;color:var(--mut);font-size:14px}.count b{color:var(--orange)}
.chips{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:14px 0 4px}
.chips .lab{font-size:13px;font-weight:700;color:var(--mut)}
.chip{background:var(--card);border:1px solid var(--line);color:var(--ink);border-radius:999px;padding:7px 14px;font-size:13.5px;font-weight:600;cursor:pointer}
.chip:hover{border-color:var(--orange);color:var(--orange)}
.clear{background:none;border:0;color:var(--orange);font-weight:700;cursor:pointer;font-size:13.5px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:15px;margin:16px 0 20px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:17px}
.stat small{color:var(--mut)}.stat .n{font-size:29px;font-weight:800;margin-top:4px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;overflow:hidden;box-shadow:0 2px 10px rgba(11,30,58,.05)}
.thumb{height:150px;background:linear-gradient(135deg,#eef3fb,#fdf1e7);display:grid;place-items:center;position:relative}
body.dark .thumb{background:linear-gradient(135deg,#16294f,#3a2a1a)}
.thumb img{width:100%;height:100%;object-fit:cover}
.type{position:absolute;top:12px;left:12px;background:#fff;border:1px solid #c9d6ee;color:#1d4ed8;font-size:12px;font-weight:700;padding:3px 10px;border-radius:8px;text-transform:capitalize}
.ai{position:absolute;top:12px;right:52px;background:#fff;border-radius:8px;font-size:12px;font-weight:700;padding:3px 9px;color:#c2410c}
.heart{position:absolute;top:9px;right:10px;width:34px;height:34px;border-radius:50%;border:1px solid var(--line);background:#fff;font-size:16px;cursor:pointer;color:#94a7c4;line-height:1}
.heart.on{color:#e11d48;border-color:#fecdd3}
.body{padding:16px}.body h3{font-size:17px;margin-bottom:8px}
.dl{font-size:27px;font-weight:800}.dl span{font-size:13px;color:var(--mut);font-weight:500}
.pm{color:var(--mut);font-size:13.5px;margin:2px 0 12px}
.meta{display:flex;justify-content:space-between;align-items:center;border-top:1px solid var(--line);padding-top:12px;font-size:13px;color:var(--mut)}
.meta b{display:block;font-size:13.5px;color:var(--ink)}
.empty{grid-column:1/-1;text-align:center;color:var(--mut);padding:44px 14px;background:var(--card);border-radius:16px;border:1px dashed var(--line)}
.empty h3{color:var(--ink);margin-bottom:6px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;margin-top:22px;display:none}
.panel.show{display:block}
.panel h2{font-size:21px;margin-bottom:12px}
.savedrow{display:flex;justify-content:space-between;gap:10px;padding:11px 2px;border-top:1px solid var(--line);font-size:14.5px;align-items:center}
.savedrow small{color:var(--mut)}
.pricing{margin-top:44px;text-align:center}
.pricing h2{font-size:31px}
.toggle{display:inline-flex;gap:4px;background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:4px;margin:16px 0 22px}
.toggle button{border:0;background:none;color:var(--ink);padding:9px 20px;border-radius:999px;font-weight:700;cursor:pointer}
.toggle button.on{background:var(--navy);color:#fff}
body.dark .toggle button.on{background:var(--orange)}
.plans{display:grid;grid-template-columns:repeat(3,1fr);gap:18px;text-align:left}
.plan{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:24px}
.plan.hot{border:2px solid var(--orange)}
.plan h3{font-size:18px}.plan .price{font-size:36px;font-weight:800;margin:10px 0 2px}
.plan .per{color:var(--mut);font-size:13.5px;margin-bottom:14px}
.plan ul{list-style:none;display:grid;gap:9px;font-size:14.5px;color:var(--mut);margin-bottom:18px}
.plan li::before{content:"✓ ";color:var(--orange);font-weight:800}
.plan button{width:100%;padding:13px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);font-weight:700;cursor:pointer}
.plan.hot button{background:var(--orange);border-color:var(--orange);color:#fff}
footer{color:var(--mut);font-size:13px;margin:34px 0 10px;text-align:center}
.overlay{position:fixed;inset:0;background:rgba(4,14,34,.55);display:none;place-items:center;z-index:50;padding:16px}
.overlay.show{display:grid}
.modal{background:var(--card);color:var(--ink);border-radius:20px;padding:30px;max-width:440px;width:100%;text-align:center;position:relative}
.modal .crown{font-size:44px}
.modal h2{font-size:24px;margin:8px 0}
.modal p{color:var(--mut);margin-bottom:18px;line-height:1.5}
.modal .x{position:absolute;top:12px;right:14px;border:0;background:none;font-size:20px;cursor:pointer;color:var(--mut)}
.modal .go{width:100%}
.dashrow{display:flex;justify-content:space-between;padding:12px 2px;border-top:1px solid var(--line);font-size:15px;text-align:left}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}.stats{grid-template-columns:repeat(2,1fr)}.plans{grid-template-columns:1fr}}
@media(max-width:640px){main{padding:22px 13px}h1{font-size:29px}.grid{grid-template-columns:1fr}
.pillnav{order:3;width:100%;overflow-x:auto;flex-wrap:nowrap}.pillnav button{white-space:nowrap}
.right{margin-left:0}.count{margin-left:0}.go{flex:1}.ghost{flex:1;justify-content:center}}
</style></head><body>
<header class="top"><div class="topin">
 <a class="logo" href="/"><span class="mark">📈</span>Stock Tracker</a>
 <nav class="pillnav" id="pillnav">
  <button class="on" data-nav="search">🔍 Search</button>
  <button data-nav="pro" data-feature="Trending">🔥 Trending <span class="pro">PRO</span></button>
  <button data-nav="pro" data-feature="Portfolio Tracker">💼 Portfolio <span class="pro">PRO</span></button>
  <button data-nav="pro" data-feature="Heat Map">▦ Heat Map <span class="pro">PRO</span></button>
  <button data-nav="tools">🛠 Tools</button>
  <button data-nav="blog">✎ Blog</button>
 </nav>
 <div class="right">
  <button class="btn" id="dashBtn">Dashboard</button>
  <button class="btn orange" id="upgradeBtn">UPGRADE</button>
  <button class="btn icon" id="darkBtn" title="Dark mode">🌙</button>
 </div>
</div></header>
<main>
 <section class="hero">
  <h1>Track Adobe Stock <span class="hl">Downloads</span></h1>
  <p class="tag">Search any keyword and see what actually sells — downloads, monthly performance and competition before you design.</p>
  <span class="badge" id="badge">Sample data — live data coming soon</span>
 </section>
 <section class="searchcard">
  <form class="bar" id="f">
   <div class="in">🔍<input id="q" placeholder="Search keyword, e.g. id card icon" autocomplete="off">
   <button type="button" class="paste" id="pasteBtn">Paste</button></div>
   <button class="go" type="submit">Search</button>
   <button type="button" class="ghost" id="imgBtn">🖼 Search by Image <span class="pro">PRO</span></button>
   <button type="button" class="ghost" id="savedBtn">♥ Saved</button>
  </form>
  <div class="filters">
   <div class="f"><label for="sort">Sort By</label>
    <select id="sort">
     <option value="relevance">Relevance</option><option value="newest">Newest</option>
     <option value="featured">Featured</option><option value="most_downloaded">Most Downloaded</option>
     <option value="undiscovered">Undiscovered</option>
    </select></div>
   <div class="f"><label for="ctype">Content Type</label>
    <select id="ctype">
     <option value="all">All Types</option><option value="vector">Vector</option>
     <option value="photo">Photo</option><option value="illustration">Illustration</option>
     <option value="video">Video</option><option value="template">Template</option>
     <option value="3d">3D</option>
    </select></div>
   <div class="f"><label>Generative AI</label>
    <div class="radios" id="aiRadios">
     <button type="button" class="on" data-ai="all">All</button>
     <button type="button" data-ai="ai">AI Only</button>
     <button type="button" data-ai="exclude">Exclude AI</button>
    </div></div>
  </div>
 </section>
 <div class="chips" id="recentRow" style="display:none"></div>
 <div class="tabs" id="tabs">
  <button class="tab on" data-t="all">▦ All</button><button class="tab" data-t="vector">✒ Vector</button>
  <button class="tab" data-t="photo">📷 Photo</button><button class="tab" data-t="illustration">🎨 Illustration</button>
  <button class="tab" data-t="video">▶ Video</button>
  <span class="count" id="count"></span>
 </div>
 <section class="stats" id="stats" style="display:none">
  <div class="stat"><small>Total results</small><div class="n" id="sTotal">—</div></div>
  <div class="stat"><small>Top downloads</small><div class="n" id="sTop">—</div></div>
  <div class="stat"><small>Avg per month</small><div class="n" id="sAvg">—</div></div>
  <div class="stat"><small>Competition</small><div class="n" id="sComp">—</div></div>
 </section>
 <section class="grid" id="grid"></section>
 <section class="panel" id="savedPanel">
  <h2>♥ Saved Items</h2>
  <div class="radios" id="savedTabs" style="display:inline-flex">
   <button type="button" class="on" data-st="images">Images</button>
   <button type="button" data-st="contributors">Contributors</button>
  </div>
  <div id="savedList" style="margin-top:10px"></div>
 </section>
 <section class="pricing" id="pricing">
  <h2>Simple pricing</h2>
  <div class="toggle" id="billToggle">
   <button type="button" class="on" data-bill="monthly">Monthly</button>
   <button type="button" data-bill="annual">Annual</button>
  </div>
  <div class="plans">
   <div class="plan"><h3>Free</h3><div class="price">$0</div><div class="per">forever</div>
    <ul><li>2 searches per day</li><li>Download counts</li><li>All content types</li></ul>
    <button data-plan="Free">Start Free</button></div>
   <div class="plan"><h3>Starter</h3><div class="price" data-m="$4" data-a="$40">$4</div>
    <div class="per" data-m="per month" data-a="per year">per month</div>
    <ul><li>20 searches per day</li><li>Portfolio Tracker</li><li>Heat Map</li><li>Saved items</li></ul>
    <button data-plan="Starter">Choose Starter</button></div>
   <div class="plan hot"><h3>Pro <span class="pro">POPULAR</span></h3>
    <div class="price" data-m="$8" data-a="$80">$8</div>
    <div class="per" data-m="per month" data-a="per year">per month</div>
    <ul><li>Unlimited searches</li><li>Trending best-sellers</li><li>Search by Image</li><li>CSV export</li></ul>
    <button data-plan="Pro">Choose Pro</button></div>
  </div>
 </section>
 <footer>Stock Tracker — built for stock contributors. Download numbers shown are sample data until live data is connected.</footer>
</main>
<div class="overlay" id="overlay"><div class="modal">
 <button class="x" id="modalX">✕</button>
 <div class="crown" id="modalIcon">👑</div>
 <h2 id="modalTitle">Unlock with PRO</h2>
 <p id="modalText"></p>
 <div id="modalBody"></div>
 <button class="go" id="modalGo">See Plans</button>
</div></div>
<script>
const ICONS={idcard:'🪪',badge:'🏷️',lanyard:'🎗️',cards:'🗂️',flower:'🌸',tooth:'🦷',solar:'☀️',truck:'🚚',photo:'🖼️',cat:'🐱',mountain:'⛰️',abstract:'🎨',video:'🎬',ev:'🔌',phone:'📱'};
const POPULAR=['business','technology','nature','background','people','food','travel','abstract','education','lifestyle'];
const $=id=>document.getElementById(id);
const fmt=n=>Number(n||0).toLocaleString('en-US');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let type='all', ai='all', searched=false, lastResults=[];
const store={
 get(k,d){try{return JSON.parse(localStorage.getItem('st_'+k))??d}catch(e){return d}},
 set(k,v){try{localStorage.setItem('st_'+k,JSON.stringify(v))}catch(e){}}
};
if(store.get('dark',false))document.body.classList.add('dark');
$('darkBtn').textContent=document.body.classList.contains('dark')?'☀️':'🌙';
$('darkBtn').onclick=()=>{document.body.classList.toggle('dark');
 store.set('dark',document.body.classList.contains('dark'));
 $('darkBtn').textContent=document.body.classList.contains('dark')?'☀️':'🌙';};

function todayKey(){return new Date().toISOString().slice(0,10)}
function usedToday(){const u=store.get('usage',{date:'',count:0});
 return u.date===todayKey()?u.count:0}
function bumpUsage(){store.set('usage',{date:todayKey(),count:usedToday()+1})}

function openModal(icon,title,text,bodyHtml,goText,goFn){
 $('modalIcon').textContent=icon;$('modalTitle').textContent=title;
 $('modalText').textContent=text;$('modalBody').innerHTML=bodyHtml||'';
 const go=$('modalGo');go.textContent=goText||'See Plans';
 go.onclick=()=>{closeModal();if(goFn)goFn();else $('pricing').scrollIntoView({behavior:'smooth'})};
 $('overlay').classList.add('show');
}
function closeModal(){$('overlay').classList.remove('show')}
$('modalX').onclick=closeModal;
$('overlay').addEventListener('click',e=>{if(e.target.id==='overlay')closeModal()});
function proModal(feature){
 openModal('👑',feature+' is a PRO feature',
  'Upgrade to Starter or Pro to unlock '+feature+', more daily searches and full download analytics. Free plan includes 2 searches per day.');
}
$('upgradeBtn').onclick=()=>$('pricing').scrollIntoView({behavior:'smooth'});
$('imgBtn').onclick=()=>proModal('Search by Image');
$('pillnav').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#pillnav button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');
 if(b.dataset.nav==='pro')proModal(b.dataset.feature);
 else if(b.dataset.nav==='tools')openModal('🛠','Contributor Tools',
   'Keyword helper, title checker and CSV export are coming soon. Search and saved items work today.','','OK',()=>{});
 else if(b.dataset.nav==='blog')openModal('✎','Blog',
   'Guides on finding low-competition niches are coming soon.','','OK',()=>{});
 else window.scrollTo({top:0,behavior:'smooth'});
});
$('dashBtn').onclick=()=>{
 const used=usedToday();
 openModal('📊','Your Dashboard','You are on the Free plan.',
  '<div class="dashrow"><span>Plan</span><b>Free</b></div>'+
  '<div class="dashrow"><span>Searches used today</span><b>'+used+' / 2</b></div>'+
  '<div class="dashrow"><span>Saved items</span><b>'+store.get('saved',[]).length+'</b></div>'+
  '<div class="dashrow"><span>Data source</span><b id="dashSrc">Sample data</b></div>'+
  '<div style="height:14px"></div>',
  'Upgrade for more searches');
};
document.querySelector('.plans').addEventListener('click',e=>{
 const b=e.target.closest('button[data-plan]');if(!b)return;
 if(b.dataset.plan==='Free'){window.scrollTo({top:0,behavior:'smooth'});return}
 openModal('👑',b.dataset.plan+' plan',
  'Paid plans open soon. For now the Free plan gives you 2 searches per day — upgrade will be enabled when live data is connected.','','OK',()=>{});
});
$('billToggle').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#billToggle button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');
 const annual=b.dataset.bill==='annual';
 document.querySelectorAll('.plan .price[data-m]').forEach(el=>el.textContent=annual?el.dataset.a:el.dataset.m);
 document.querySelectorAll('.plan .per[data-m]').forEach(el=>el.textContent=annual?el.dataset.a:el.dataset.m);
});
$('pasteBtn').onclick=async()=>{
 try{$('q').value=await navigator.clipboard.readText();$('q').focus()}
 catch(e){$('q').focus();$('q').placeholder='Press Ctrl+V to paste keyword'}
};

function renderRecent(){
 const rec=store.get('recent',[]);
 const row=$('recentRow');
 if(!rec.length){row.style.display='none';row.innerHTML='';return}
 row.style.display='flex';
 row.innerHTML='<span class="lab">Recent Searches:</span>'+
  rec.map(r=>'<button type="button" class="chip" data-q="'+esc(r)+'">'+esc(r)+'</button>').join('')+
  '<button type="button" class="clear" id="clearRecent">Clear</button>';
 $('clearRecent').onclick=()=>{store.set('recent',[]);renderRecent()};
}
function pushRecent(q){
 if(!q)return;
 let rec=store.get('recent',[]).filter(r=>r.toLowerCase()!==q.toLowerCase());
 rec.unshift(q);store.set('recent',rec.slice(0,8));renderRecent();
}
$('recentRow').addEventListener('click',e=>{
 const c=e.target.closest('.chip');if(!c)return;
 $('q').value=c.dataset.q;run(true);
});

function emptyState(){
 $('stats').style.display='none';$('count').textContent='';
 $('grid').innerHTML='<div class="empty"><h3>What niche will you check today?</h3>'+
  '<p>Popular Searches:</p><div class="chips" style="justify-content:center;margin-top:14px">'+
  POPULAR.map(p=>'<button type="button" class="chip pop" data-q="'+p+'">'+p+'</button>').join('')+
  '</div></div>';
}
$('grid').addEventListener('click',e=>{
 const pop=e.target.closest('.pop');
 if(pop){$('q').value=pop.dataset.q;run(true);return}
 const heart=e.target.closest('.heart');
 if(heart)toggleSave(+heart.dataset.i,heart);
});

function savedList(){return store.get('saved',[])}
function isSaved(a){return savedList().some(s=>s.title===a.title&&s.contributor===a.contributor)}
function toggleSave(i,btn){
 const a=lastResults[i];if(!a)return;
 let saved=savedList();
 if(isSaved(a)){saved=saved.filter(s=>!(s.title===a.title&&s.contributor===a.contributor));
  btn.classList.remove('on');btn.textContent='♡';}
 else{saved.unshift({title:a.title,contributor:a.contributor,downloads:a.downloads,
   per_month:a.per_month,uploaded:a.uploaded,type:a.type});
  btn.classList.add('on');btn.textContent='♥';}
 store.set('saved',saved);renderSaved();
}
let savedTab='images';
function renderSaved(){
 const saved=savedList();const box=$('savedList');
 if(!saved.length){box.innerHTML='<p style="color:var(--mut)">Nothing saved yet. Tap the heart on any result card.</p>';return}
 if(savedTab==='images'){
  box.innerHTML=saved.map(s=>'<div class="savedrow"><span><b>'+esc(s.title)+'</b><br><small>'+
   esc(s.contributor)+' · Uploaded: '+esc(s.uploaded)+' · '+esc(s.type)+'</small></span>'+
   '<b>'+fmt(s.downloads)+' downloads</b></div>').join('');
 }else{
  const by={};saved.forEach(s=>{by[s.contributor]=(by[s.contributor]||0)+1});
  box.innerHTML=Object.entries(by).map(([name,n])=>'<div class="savedrow"><span><b>'+
   esc(name)+'</b></span><small>'+n+' saved image'+(n>1?'s':'')+'</small></div>').join('');
 }
}
$('savedBtn').onclick=()=>{const p=$('savedPanel');p.classList.toggle('show');
 renderSaved();if(p.classList.contains('show'))p.scrollIntoView({behavior:'smooth'})};
$('savedTabs').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#savedTabs button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');savedTab=b.dataset.st;renderSaved();
});

async function run(countUsage){
 const q=$('q').value.trim();
 if(countUsage){
  if(usedToday()>=2){
   openModal('⏳','Daily free limit reached',
    'Free plan includes 2 searches per day and you have used both today. Upgrade to Starter for 20 searches per day or Pro for unlimited searches.');
   return;
  }
  bumpUsage();pushRecent(q);
 }
 searched=true;
 const t0=performance.now();
 const params=new URLSearchParams({q:q,type:type,sort:$('sort').value,ai:ai});
 const r=await fetch('/api/search?'+params.toString());
 const d=await r.json();const secs=((performance.now()-t0)/1000).toFixed(2);
 lastResults=d.results;
 const b=$('badge');
 if(d.source==='live'){b.textContent='Live data';b.classList.add('live');}
 else{b.textContent='Sample data — live data coming soon'+(d.error?' ('+d.error+')':'');b.classList.remove('live');}
 $('count').innerHTML=fmt(d.results.length)+' results in <b>'+secs+'s</b>';
 $('stats').style.display='grid';
 const top=d.results.length?Math.max(...d.results.map(a=>+a.downloads||0)):0;
 const avg=d.results.length?Math.round(d.results.reduce((s,a)=>s+ +a.per_month,0)/d.results.length):0;
 $('sTotal').textContent=fmt(d.results.length);
 $('sTop').textContent=fmt(top);
 $('sAvg').textContent=fmt(avg);
 $('sComp').textContent=d.results.length>12?'High':d.results.length>5?'Medium':'Low';
 $('grid').innerHTML=d.results.length?d.results.map((a,i)=>{
  const on=isSaved(a);
  return '<article class="card"><div class="thumb">'+
   (a.thumbnail?'<img src="'+esc(a.thumbnail)+'" alt="">':'<span style="font-size:64px">'+(ICONS[a.icon]||'🪪')+'</span>')+
   '<span class="type">'+esc(a.type)+'</span>'+(a.ai?'<span class="ai">● AI</span>':'')+
   '<button type="button" class="heart'+(on?' on':'')+'" data-i="'+i+'" title="Save">'+(on?'♥':'♡')+'</button></div>'+
   '<div class="body"><h3>'+esc(a.title)+'</h3>'+
   '<div class="dl">'+fmt(a.downloads)+' <span>downloads</span></div>'+
   '<div class="pm">'+fmt(a.per_month)+' / month</div>'+
   '<div class="meta"><span><b>'+esc(a.contributor)+'</b>Uploaded: '+esc(a.uploaded)+'</span>'+
   '<span style="text-transform:capitalize">'+esc(a.type)+'</span></div></div></article>';
 }).join('')
 :'<div class="empty"><h3>No results found</h3><p>Try another keyword, e.g. “wedding”, “dental”, “solar”, or clear the AI / content-type filters.</p></div>';
}
$('f').addEventListener('submit',e=>{e.preventDefault();run(true)});
$('tabs').addEventListener('click',e=>{
 const btn=e.target.closest('.tab');if(!btn)return;
 document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
 btn.classList.add('on');type=btn.dataset.t;$('ctype').value=type;
 if(searched)run(false);
});
$('ctype').addEventListener('change',()=>{
 type=$('ctype').value;
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x.dataset.t===type));
 if(searched)run(false);
});
$('sort').addEventListener('change',()=>{if(searched)run(false)});
$('aiRadios').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#aiRadios button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');ai=b.dataset.ai;
 if(searched)run(false);
});
renderRecent();renderSaved();emptyState();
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
            results, source, err = search(
                qs.get("q", [""])[0], qs.get("type", ["all"])[0],
                qs.get("sort", ["relevance"])[0], qs.get("ai", ["all"])[0])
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
