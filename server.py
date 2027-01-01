#!/usr/bin/env python3
"""Stock Tracker — Adobe Stock download tracker (sample data until Apify is connected).
Python stdlib only. Set APIFY_TOKEN (and optionally APIFY_ACTOR_ID) in the
server environment to switch /api/search to live Apify Adobe Stock data.
Never put the token in code or GitHub."""
import base64, hashlib, hmac, json, os, re, secrets, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
try:
    from stroke_engine import mask_from_b64, trace_layers, split_designs
except Exception:  # stroke tool optional; tracker must keep running
    mask_from_b64 = trace_layers = split_designs = None

PORT = int(os.environ.get("PORT", "8000"))
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
APIFY_ACTOR_ID = os.environ.get("APIFY_ACTOR_ID", "cliqtomedia~adobe-stock-scraper").strip()
RAPIDAPI_KEY = os.environ.get("RAPIDAPI_KEY", "").strip()
RAPIDAPI_HOST = "best-adobe-stock-scraper-free-1000-calls.p.rapidapi.com"
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
_AUTH_SECRET_ENV = os.environ.get("AUTH_SECRET", "").strip()
if _AUTH_SECRET_ENV:
    AUTH_SECRET = _AUTH_SECRET_ENV.encode(); AUTH_SECRET_SOURCE = "env"
elif APIFY_TOKEN or SUPABASE_SERVICE_KEY:
    # Deterministic fallback from a server-only env secret that survives
    # redeploys, so sessions are not invalidated every deploy. WARNING:
    # set a long random AUTH_SECRET in Render for real stability — if the
    # Apify/Supabase secret rotates, everyone is logged out once.
    AUTH_SECRET = hashlib.sha256(
        ("stock-tracker-session:" + (APIFY_TOKEN or SUPABASE_SERVICE_KEY)).encode()
    ).digest(); AUTH_SECRET_SOURCE = "derived"
else:
    AUTH_SECRET = b"dev-only-change-me"; AUTH_SECRET_SOURCE = "dev"
SESSION_DAYS = 180  # remember login ~6 months, refreshed on /api/me
OWNER_EMAIL = os.environ.get("OWNER_EMAIL", "mdsalium82@gmail.com").strip().lower()
UPI_ID = os.environ.get("UPI_ID", "").strip()
PAYPAL_EMAIL = os.environ.get("PAYPAL_EMAIL", "mdsalium82@gmail.com").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
# Forgot-password email OTP via Brevo HTTPS API (Render free blocks SMTP).
# Set BREVO_API_KEY + OTP_FROM_EMAIL (a Brevo-verified sender) in Render;
# without them the forgot flow replies with a clear "setup needed" message.
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
OTP_FROM_EMAIL = (os.environ.get("OTP_FROM_EMAIL", "").strip()
                  or os.environ.get("BREVO_FROM_EMAIL", "").strip())
OTP_FROM_NAME = os.environ.get("OTP_FROM_NAME", "Stock Tracker").strip() or "Stock Tracker"
RESET_OTP_TTL = 600        # code valid 10 minutes
RESET_OTP_COOLDOWN = 60    # min seconds between codes for one email
RESET_OTP_MAX_SENDS = 5    # codes per email per hour
RESET_OTP_MAX_ATTEMPTS = 5 # wrong-code tries before the code is burned
USERS_FILE = os.environ.get("USERS_FILE", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "users.json"))
VISITORS_FILE = os.environ.get("VISITORS_FILE", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "visitors.json"))
PLAN_LIMITS = {"guest": 2, "free": 2, "starter": 20, "pro": None}  # None = unlimited
PLAN_PRICES = {  # India UPI (INR) / foreign PayPal (USD), monthly / annual
    "starter": {"usd": 4, "inr": 199, "usd_annual": 40, "inr_annual": 1999},
    "pro": {"usd": 8, "inr": 399, "usd_annual": 80, "inr_annual": 3999},
}
SITE_URL = "https://stock-tracker-pqul.onrender.com"
# Pricing/packages section + Pricing nav link + UPGRADE button are hidden
# for now. Plan limits, prices and checkout code stay intact below.
# To re-show: set env SHOW_PRICING=true (Render > Environment) and redeploy,
# or change the default "false" here to "true".
SHOW_PRICING = os.environ.get("SHOW_PRICING", "false").strip().lower() in ("1", "true", "yes")
# Razorpay (India UPI/card/netbanking). Set all three in Render Environment;
# never in code/GitHub. Without KEY_ID+KEY_SECRET checkout falls back to the
# existing manual UPI QR + owner activation. Webhook URL to register in
# Razorpay Dashboard: <site>/api/razorpay/webhook (events: payment.captured,
# order.paid) with the same secret as RAZORPAY_WEBHOOK_SECRET.
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "").strip()
_lock = threading.RLock()  # RLock: activation nests user_get under the lock
_rzp_processed = set()  # payment_ids already activated (this process)

def _today():
    return datetime.now(timezone.utc).date().isoformat()

# ---- passwords (salted PBKDF2) ----
def hash_password(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2$200000${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"

def verify_password(pw, stored):
    try:
        _, iters, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(),
                                 base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False

# ---- Google Identity Services verification ----
def _google_tokeninfo(credential):
    url = ("https://oauth2.googleapis.com/tokeninfo?id_token="
           + urllib.parse.quote(credential))
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def verify_google_credential(credential, fetcher=None):
    """Return verified email or raise ValueError. fetcher injectable for tests."""
    return verify_google_profile(credential, fetcher)["email"]

def verify_google_profile(credential, fetcher=None):
    """Return {email,name,picture} from verified tokeninfo or raise ValueError."""
    if not GOOGLE_CLIENT_ID:
        raise ValueError("not_configured")
    if not credential or not isinstance(credential, str):
        raise ValueError("missing_credential")
    try:
        info = (fetcher or _google_tokeninfo)(credential)
    except ValueError:
        raise
    except Exception:
        raise ValueError("invalid_token")
    if not isinstance(info, dict):
        raise ValueError("invalid_token")
    if info.get("aud") != GOOGLE_CLIENT_ID:
        raise ValueError("wrong_audience")
    if str(info.get("email_verified")).lower() != "true":
        raise ValueError("email_not_verified")
    try:
        exp = int(info.get("exp") or 0)
    except Exception:
        exp = 0
    if exp <= time.time():
        raise ValueError("token_expired")
    email = str(info.get("email") or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise ValueError("invalid_email")
    name = str(info.get("name") or "").strip()[:120]
    picture = str(info.get("picture") or "").strip()[:500]
    if not picture.startswith("https://"):
        picture = ""
    return {"email": email, "name": name, "picture": picture}

# ---- signed tokens (session + guest usage cookie) ----
def _b64e(b): return base64.urlsafe_b64encode(b).decode().rstrip("=")
def _b64d(t): return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))

def make_token(payload):
    body = _b64e(json.dumps(payload).encode())
    sig = _b64e(hmac.new(AUTH_SECRET, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"

def read_token(token):
    try:
        body, sig = token.split(".", 1)
        want = _b64e(hmac.new(AUTH_SECRET, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        data = json.loads(_b64d(body))
        if data.get("exp", 0) and data["exp"] < time.time():
            return None
        return data
    except Exception:
        return None

# ---- user store: Supabase REST if configured, else local JSON ----
def _sb(method, path, body=None, timeout=20, prefer=None):
    req = urllib.request.Request(
        SUPABASE_URL + "/rest/v1/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"apikey": SUPABASE_SERVICE_KEY,
                 "Authorization": "Bearer " + SUPABASE_SERVICE_KEY,
                 "Content-Type": "application/json",
                 "Prefer": prefer or "return=representation"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else []

def _local_load():
    try:
        with open(USERS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _local_save(users):
    tmp = USERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(users, f)
    os.replace(tmp, USERS_FILE)

def user_get(email):
    email = email.lower()
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        rows = _sb("GET", "stock_users?email=eq." + urllib.parse.quote(email) + "&select=*")
        return rows[0] if rows else None
    with _lock:
        return _local_load().get(email)

_SB_COLS = {"email", "password_hash", "plan", "plan_expires", "pending_plan",
            "searches_date", "searches_count", "created_at", "disabled",
            "name", "picture"}
def user_create(user):
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        row = {k: v for k, v in user.items() if k in _SB_COLS}
        try:
            _sb("POST", "stock_users", row)
        except Exception:
            _sb("POST", "stock_users",
                {k: v for k, v in row.items() if k not in ("name", "picture")})
    else:
        with _lock:
            users = _local_load(); users[user["email"]] = user; _local_save(users)
    return user

def user_update(email, fields):
    email = email.lower()
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        row = {k: v for k, v in fields.items() if k in _SB_COLS}
        try:
            rows = _sb("PATCH", "stock_users?email=eq." + urllib.parse.quote(email), row)
        except Exception:
            rows = _sb("PATCH", "stock_users?email=eq." + urllib.parse.quote(email),
                       {k: v for k, v in row.items() if k not in ("name", "picture")})
        return rows[0] if rows else None
    with _lock:
        users = _local_load()
        if email not in users:
            return None
        users[email].update(fields); _local_save(users)
        return users[email]

def users_list():
    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        return _sb("GET", "stock_users?select=*&order=created_at.asc") or []
    with _lock:
        return list(_local_load().values())

def is_disabled(user):
    if not user or user.get("email", "").lower() == OWNER_EMAIL:
        return False
    v = user.get("disabled")
    return v is True or str(v).lower() in ("1", "true", "yes")

def effective_plan(user):
    if not user:
        return "guest"
    if user.get("email", "").lower() == OWNER_EMAIL:
        return "pro"
    plan = (user.get("plan") or "free").lower()
    exp = user.get("plan_expires")
    if plan in ("starter", "pro") and exp:
        try:
            if datetime.fromisoformat(str(exp).replace("Z", "+00:00")) < datetime.now(timezone.utc):
                return "free"
        except Exception:
            pass
    return plan if plan in PLAN_LIMITS else "free"

def usage_of(user):
    if not user:
        return 0
    return int(user.get("searches_count") or 0) if user.get("searches_date") == _today() else 0

def public_user(user):
    if not user:
        return None
    plan = effective_plan(user)
    return {"email": user["email"],
            "name": (str(user.get("name") or "").strip()
                     or user["email"].split("@")[0]),
            "picture": (str(user.get("picture") or "")
                        if str(user.get("picture") or "").startswith("https://") else ""),
            "plan": plan,
            "plan_expires": user.get("plan_expires"),
            "pending_plan": user.get("pending_plan"),
            "searches_used_today": usage_of(user),
            "search_limit": PLAN_LIMITS[plan],
            "disabled": is_disabled(user),
            "owner": user["email"].lower() == OWNER_EMAIL}

# ---- visitor counter (homepage GET / only; owner visits excluded) ----
# Durable store: Supabase table stock_visits(day, views, uniques) when the
# Supabase env is set AND the table exists (SQL in README_Bangla.txt).
# Otherwise counts live in memory + visitors.json, which Render's free
# filesystem loses on redeploy/restart. Unique = first st_vid cookie seen
# that day; only an HMAC hash of the cookie id is kept, never a raw IP.
# The seen-set is memory/file only, so after a restart the same visitor
# may count as unique once more that day (uniques are approximate).
_visitors_lock = threading.RLock()
_visitors_persist_lock = threading.Lock()
_visitors = {"loaded": False, "store": "memory", "next_retry": 0.0,
             "days": {}, "seen": {}, "dirty": set()}

def _visitor_day():
    # India time, so "today" matches the owner's day.
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()

def _visitors_save_file_locked():
    try:
        today = _visitor_day()
        seen = {d: sorted(h) for d, h in _visitors["seen"].items()
                if d >= (datetime.fromisoformat(today) - timedelta(days=1)).date().isoformat()}
        tmp = VISITORS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"days": _visitors["days"], "seen": seen}, f)
        os.replace(tmp, VISITORS_FILE)
    except Exception:
        pass

def _visitors_load_file_locked():
    try:
        with open(VISITORS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        for day, row in (data.get("days") or {}).items():
            if re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)) and isinstance(row, dict):
                _visitors["days"][day] = {
                    "views": max(0, int(row.get("views") or 0)),
                    "uniques": max(0, int(row.get("uniques") or 0))}
                _visitors["dirty"].add(day)
        for day, hashes in (data.get("seen") or {}).items():
            if isinstance(hashes, list):
                _visitors["seen"][day] = {str(h) for h in hashes}
    except Exception:
        pass

def _visitors_ensure_loaded():
    """Seed counters from file, then Supabase if available. Never raises.
    Retries Supabase at most every 10 minutes while it is failing (e.g.
    stock_visits table not created yet), so creating the table later is
    picked up without a redeploy and counts merge by max, not double."""
    with _visitors_lock:
        if not _visitors["loaded"]:
            _visitors_load_file_locked()
            _visitors["loaded"] = True
        if not (SUPABASE_URL and SUPABASE_SERVICE_KEY):
            _visitors["store"] = "memory"
            return
        if _visitors["store"] == "supabase":
            return
        if time.time() < _visitors["next_retry"]:
            return
        try:
            rows = _sb("GET", "stock_visits?select=day,views,uniques",
                       timeout=3) or []
        except Exception:
            _visitors["store"] = "memory"
            _visitors["next_retry"] = time.time() + 600
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            day = str(row.get("day") or "")[:10]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
                continue
            cur = _visitors["days"].setdefault(day, {"views": 0, "uniques": 0})
            cur["views"] = max(cur["views"], int(row.get("views") or 0))
            cur["uniques"] = max(cur["uniques"], int(row.get("uniques") or 0))
        _visitors["store"] = "supabase"
        _visitors["next_retry"] = 0.0
        if _visitors["dirty"]:
            _visitors_persist_async()

def _visitors_persist_async():
    def run():
        with _visitors_persist_lock:
            with _visitors_lock:
                days = {d: dict(_visitors["days"][d])
                        for d in _visitors["dirty"] if d in _visitors["days"]}
                _visitors["dirty"].clear()
            failed = []
            for day, row in days.items():
                try:
                    _sb("POST", "stock_visits",
                        {"day": day, "views": row["views"],
                         "uniques": row["uniques"]},
                        timeout=3,
                        prefer="resolution=merge-duplicates,return=minimal")
                except Exception:
                    failed.append(day)
            if failed:
                with _visitors_lock:
                    _visitors["dirty"].update(failed)
                    _visitors["store"] = "memory"
                    _visitors["next_retry"] = time.time() + 600
    try:
        threading.Thread(target=run, daemon=True).start()
    except Exception:
        pass

def record_visit(visitor_id):
    """Count one homepage visit. Raises only on unexpected bugs; the
    homepage handler wraps this so counting can never break the page."""
    _visitors_ensure_loaded()
    day = _visitor_day()
    vhash = hmac.new(AUTH_SECRET, ("visitor:" + str(visitor_id)).encode(),
                     hashlib.sha256).hexdigest()
    with _visitors_lock:
        row = _visitors["days"].setdefault(day, {"views": 0, "uniques": 0})
        row["views"] += 1
        seen = _visitors["seen"].setdefault(day, set())
        if vhash not in seen:
            seen.add(vhash)
            row["uniques"] += 1
        # Bound memory: keep only today/yesterday seen-sets.
        keep_from = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
        for old in [d for d in _visitors["seen"] if d < keep_from]:
            del _visitors["seen"][old]
        _visitors["dirty"].add(day)
        store = _visitors["store"]
        _visitors_save_file_locked()
    if store == "supabase":
        _visitors_persist_async()
    return visitor_stats()

def visitor_stats():
    _visitors_ensure_loaded()
    day = _visitor_day()
    with _visitors_lock:
        row = _visitors["days"].get(day) or {"views": 0, "uniques": 0}
        return {"date": day, "views_today": row["views"],
                "unique_today": row["uniques"],
                "total_views": sum(r["views"] for r in _visitors["days"].values()),
                "visitors_store": _visitors["store"]}

def visitors_store():
    try:
        _visitors_ensure_loaded()
    except Exception:
        pass
    with _visitors_lock:
        return _visitors["store"]

# ---- forgot password: email OTP (hashed at rest, one-time) ----
_reset_otps = {}   # email -> {hash, exp, attempts}; code itself never stored
_reset_sends = {}  # email -> [send timestamps] for cooldown/hourly cap

def _brevo_configured():
    return bool(BREVO_API_KEY and OTP_FROM_EMAIL)

def _otp_hash(email, code):
    return hmac.new(AUTH_SECRET, f"reset:{email}:{code}".encode(),
                    hashlib.sha256).hexdigest()

def _send_reset_email(email, code):
    """Send the OTP through Brevo. Raises RuntimeError on any failure.
    The code and API key are never logged or returned to the browser."""
    mins = RESET_OTP_TTL // 60
    payload = {
        "sender": {"name": OTP_FROM_NAME, "email": OTP_FROM_EMAIL},
        "to": [{"email": email}],
        "subject": f"Your Stock Tracker password reset code: {code}",
        "textContent": (f"Your Stock Tracker password reset code is {code}.\n\n"
                        f"It expires in {mins} minutes. "
                        "If you did not ask for this code, ignore this email."),
        "htmlContent": ("<p>Your Stock Tracker password reset code is:</p>"
                        f"<p style='font-size:32px;font-weight:bold;letter-spacing:6px'>{code}</p>"
                        f"<p>It expires in {mins} minutes. "
                        "If you did not ask for this code, ignore this email.</p>"),
    }
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode(), method="POST",
        headers={"api-key": BREVO_API_KEY, "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if r.status not in (200, 201):
                raise RuntimeError(f"Brevo HTTP {r.status}")
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"Brevo send failed: {type(e).__name__}")

def request_password_reset(email, sender=None):
    """Return (status, payload). Generic success whether or not the
    account exists, so the endpoint cannot be used to probe emails."""
    email = str(email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return 400, {"error": "Enter a valid email address."}
    if not _brevo_configured():
        return 503, {"error": "Password reset email is not set up yet. "
                              "The site owner must add BREVO_API_KEY and "
                              "OTP_FROM_EMAIL in Render Environment, then redeploy."}
    now = time.time()
    with _lock:
        sends = [t for t in _reset_sends.get(email, []) if now - t < 3600]
        if sends and now - sends[-1] < RESET_OTP_COOLDOWN:
            wait = int(RESET_OTP_COOLDOWN - (now - sends[-1])) + 1
            return 429, {"error": f"Please wait {wait} seconds before asking for a new code."}
        if len(sends) >= RESET_OTP_MAX_SENDS:
            return 429, {"error": "Too many reset codes requested. Try again after an hour."}
        sends.append(now); _reset_sends[email] = sends
    try:
        user = user_get(email)
    except Exception:
        return 500, {"error": "Account storage error. Try again."}
    if user and not is_disabled(user):
        code = f"{secrets.randbelow(1000000):06d}"
        with _lock:
            _reset_otps[email] = {"hash": _otp_hash(email, code),
                                  "exp": now + RESET_OTP_TTL, "attempts": 0}
        try:
            (sender or _send_reset_email)(email, code)
        except Exception:
            with _lock:
                _reset_otps.pop(email, None)
            return 502, {"error": "Could not send the reset email. Try again later."}
    return 200, {"ok": True,
                 "message": "If an account exists for this email, a 6-digit "
                            "code has been sent. It expires in 10 minutes."}

def reset_password_with_otp(email, code, pw):
    """Return (status, payload, user_or_None). One-time: the code is
    deleted on success, on expiry, and after too many wrong tries."""
    email = str(email or "").strip().lower()
    code = str(code or "").strip()
    pw = str(pw or "")
    if len(pw) < 6:
        return 400, {"error": "New password must be at least 6 characters."}, None
    if not re.fullmatch(r"\d{6}", code):
        return 400, {"error": "Enter the 6-digit code from your email."}, None
    invalid = (400, {"error": "Wrong or expired code. Ask for a new code."}, None)
    with _lock:
        entry = _reset_otps.get(email)
        if not entry:
            return invalid
        if entry["exp"] < time.time():
            _reset_otps.pop(email, None); return invalid
        if not hmac.compare_digest(entry["hash"], _otp_hash(email, code)):
            entry["attempts"] += 1
            if entry["attempts"] >= RESET_OTP_MAX_ATTEMPTS:
                _reset_otps.pop(email, None)
            return invalid
        _reset_otps.pop(email, None)  # one-time use
    try:
        user = user_get(email)
        if not user or is_disabled(user):
            return invalid
        updated = user_update(email, {"password_hash": hash_password(pw)})
    except Exception:
        return 500, {"error": "Account storage error. Try again."}, None
    if not updated:
        return invalid
    return 200, {"ok": True, "user": public_user(updated)}, updated

def checkout_info(plan, billing, email):
    pr = PLAN_PRICES[plan]
    annual = billing == "annual"
    usd = pr["usd_annual"] if annual else pr["usd"]
    inr = pr["inr_annual"] if annual else pr["inr"]
    label = f"Stock Tracker {plan.title()} ({'1 year' if annual else '1 month'})"
    paypal = ("https://www.paypal.com/cgi-bin/webscr?cmd=_xclick&business="
              + urllib.parse.quote(PAYPAL_EMAIL)
              + "&item_name=" + urllib.parse.quote(label)
              + f"&amount={usd}&currency_code=USD")
    upi_link = ""
    if UPI_ID:
        upi_link = ("upi://pay?pa=" + urllib.parse.quote(UPI_ID)
                    + "&pn=" + urllib.parse.quote("Stock Tracker")
                    + f"&am={inr}&cu=INR&tn=" + urllib.parse.quote(label))
    rzp = razorpay_configured()
    return {"plan": plan, "billing": billing, "usd": usd, "inr": inr,
            "paypal_url": paypal, "upi_id": UPI_ID, "upi_link": upi_link,
            "razorpay": rzp,
            "message": ("Pay securely with Razorpay (UPI, card, netbanking) — "
                        "your plan activates automatically after payment."
                        if rzp else
                        "Plan activates after payment confirmation. "
                        "After paying, your plan will be switched on once the payment is confirmed.")}

# ---- Razorpay ----
def razorpay_configured():
    return bool(RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET)

def _rzp_api(method, path, payload=None):
    """Call Razorpay REST API with server-side keys. Raises on failure;
    key secret is never logged or returned."""
    auth = base64.b64encode(
        f"{RAZORPAY_KEY_ID}:{RAZORPAY_KEY_SECRET}".encode()).decode()
    req = urllib.request.Request(
        "https://api.razorpay.com/v1" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
        headers={"Authorization": "Basic " + auth,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode() or "{}")

def _plan_target_expiry(user, plan, billing):
    """Fixed expiry baked into the order notes, so verify + webhook +
    retries all set the SAME expiry (idempotent, no double extension).
    Renewing the same plan stacks on the current expiry."""
    days = 365 if billing == "annual" else 30
    base = datetime.now(timezone.utc)
    if user and effective_plan(user) == plan and user.get("plan_expires"):
        try:
            cur = datetime.fromisoformat(
                str(user["plan_expires"]).replace("Z", "+00:00"))
            if cur > base:
                base = cur
        except Exception:
            pass
    return (base + timedelta(days=days)).isoformat()

def razorpay_create_order(user, plan, billing):
    """Return (status, payload) for POST /api/razorpay/order."""
    if not razorpay_configured():
        return 503, {"error": "Razorpay is not set up yet.", "fallback": True}
    if plan not in PLAN_PRICES:
        return 400, {"error": "Unknown plan."}
    billing = "annual" if billing == "annual" else "monthly"
    pr = PLAN_PRICES[plan]
    inr = pr["inr_annual"] if billing == "annual" else pr["inr"]
    expires = _plan_target_expiry(user, plan, billing)
    receipt = f"st_{int(time.time())}_{secrets.token_hex(4)}"[:40]
    notes = {"email": user["email"].lower(), "plan": plan,
             "billing": billing, "expires": expires,
             "amount_paise": str(inr * 100)}
    try:
        order = _rzp_api("POST", "/orders", {
            "amount": inr * 100, "currency": "INR", "receipt": receipt,
            "notes": notes})
    except Exception as e:
        return 502, {"error": f"Could not create payment order ({type(e).__name__}). "
                              "Try again, or use UPI below.", "fallback": True}
    if not order.get("id"):
        return 502, {"error": "Payment order failed. Use UPI below.",
                     "fallback": True}
    return 200, {"ok": True, "key_id": RAZORPAY_KEY_ID,
                 "order_id": order["id"], "amount": inr * 100,
                 "currency": "INR", "plan": plan, "billing": billing,
                 "name": "Stock Tracker",
                 "description": f"{plan.title()} plan "
                                f"({'1 year' if billing == 'annual' else '1 month'})",
                 "prefill": {"email": user["email"]}}

def _activate_paid(email, plan, expires_iso, payment_id):
    """Activate only from verified signature/webhook data. Idempotent:
    same payment_id or an expiry already >= target changes nothing."""
    email = str(email or "").strip().lower()
    if plan not in PLAN_PRICES or not email or not expires_iso:
        return None
    with _lock:
        if payment_id and payment_id in _rzp_processed:
            return user_get(email)
    user = user_get(email)
    if not user or is_disabled(user):
        return None
    cur_exp = str(user.get("plan_expires") or "")
    if (user.get("plan") or "").lower() == plan and cur_exp >= expires_iso:
        with _lock:
            if payment_id:
                _rzp_processed.add(payment_id)
        return user
    updated = user_update(email, {"plan": plan, "pending_plan": None,
                                  "plan_expires": expires_iso,
                                  "last_payment_id": payment_id or ""}) or user
    with _lock:
        if payment_id:
            _rzp_processed.add(payment_id)
    return updated

def _notes_ok(notes, amount_paise=None):
    """Validate order notes against our price table."""
    try:
        plan = str(notes.get("plan") or "").lower()
        billing = "annual" if notes.get("billing") == "annual" else "monthly"
        email = str(notes.get("email") or "").strip().lower()
        expires = str(notes.get("expires") or "")
        pr = PLAN_PRICES[plan]
        want = (pr["inr_annual"] if billing == "annual" else pr["inr"]) * 100
        if int(notes.get("amount_paise") or 0) != want:
            return None
        if amount_paise is not None and int(amount_paise) != want:
            return None
        datetime.fromisoformat(expires.replace("Z", "+00:00"))
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return None
        return email, plan, expires
    except Exception:
        return None

def razorpay_verify_payment(user, order_id, payment_id, signature):
    """Checkout handler callback: verify HMAC signature, then re-fetch the
    order server-side and activate from its notes. Never trust the browser
    for plan/amount."""
    if not razorpay_configured():
        return 503, {"error": "Razorpay is not set up yet.", "fallback": True}
    order_id, payment_id = str(order_id or ""), str(payment_id or "")
    signature = str(signature or "")
    if not order_id or not payment_id or not signature:
        return 400, {"error": "Missing payment details."}
    want = hmac.new(RAZORPAY_KEY_SECRET.encode(),
                    f"{order_id}|{payment_id}".encode(),
                    hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, signature):
        return 400, {"error": "Payment signature did not match. "
                              "If money was deducted, contact support."}
    try:
        order = _rzp_api("GET", "/orders/" + urllib.parse.quote(order_id))
    except Exception:
        return 502, {"error": "Payment received but confirmation is pending. "
                              "It will activate via webhook shortly."}
    ok = _notes_ok(order.get("notes") or {}, order.get("amount"))
    if not ok or order.get("currency") != "INR":
        return 400, {"error": "Payment order did not match a plan."}
    email, plan, expires = ok
    if user and email != user["email"].lower():
        return 403, {"error": "This payment belongs to another account."}
    updated = _activate_paid(email, plan, expires, payment_id)
    if not updated:
        return 500, {"error": "Could not activate plan. Contact support."}
    return 200, {"ok": True, "activated": True, "user": public_user(updated)}

def razorpay_webhook(raw_body, signature):
    """Verify webhook HMAC over the RAW body, then activate from order
    notes. Returns (status, payload). Safe to receive twice."""
    if not RAZORPAY_WEBHOOK_SECRET:
        return 503, {"error": "Webhook not configured."}
    want = hmac.new(RAZORPAY_WEBHOOK_SECRET.encode(), raw_body,
                    hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(want, str(signature)):
        return 400, {"error": "Bad webhook signature."}
    try:
        event = json.loads(raw_body.decode("utf-8", "replace") or "{}")
    except Exception:
        return 400, {"error": "Bad webhook body."}
    if event.get("event") not in ("payment.captured", "order.paid"):
        return 200, {"ok": True, "ignored": event.get("event")}
    payload = event.get("payload") or {}
    payment = (payload.get("payment") or {}).get("entity") or {}
    order = (payload.get("order") or {}).get("entity") or {}
    notes = order.get("notes") or payment.get("notes") or {}
    amount = order.get("amount", payment.get("amount"))
    if not _notes_ok(notes, amount) and payment.get("order_id"):
        try:  # payment.captured may carry no order notes; fetch the order
            fetched = _rzp_api("GET", "/orders/"
                               + urllib.parse.quote(str(payment["order_id"])))
            notes, amount = fetched.get("notes") or {}, fetched.get("amount")
        except Exception:
            return 502, {"error": "Could not fetch order; Razorpay will retry."}
    ok = _notes_ok(notes, amount)
    if not ok:
        return 200, {"ok": True, "ignored": "notes-mismatch"}
    email, plan, expires = ok
    _activate_paid(email, plan, expires, str(payment.get("id") or ""))
    return 200, {"ok": True}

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

def extract_contributor_id(text):
    """Adobe contributor profile link or numeric ID -> ID string, else ''."""
    t = str(text or "").strip()
    if t.isdigit():
        return t
    m = re.search(r"contributor/(\d+)", t, re.I)
    return m.group(1) if m else ""

def extract_asset_id(text):
    """Pure numeric ID or Adobe asset URL -> asset ID string, else ''.

    Accepts a bare ID, an ID with commas/spaces or an 'ID:' label, an
    Adobe asset page link (…/images/slug/209705645, …/209705645) and an
    ftcdn thumbnail link (…_209705645_…). Contributor links return ''.
    """
    t = str(text or "").strip()
    if t.isdigit():
        return t
    m = re.fullmatch(r"(?:asset\s*)?(?:id\s*[:#]?\s*)?([\d][\d,\s]*)", t, re.I)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        return digits if len(digits) >= 5 else ""
    low = t.lower()
    if "adobe.com" not in low and "ftcdn.net" not in low:
        return ""
    if re.search(r"contributor/\d+", t, re.I):
        return ""
    m = re.search(r"(?:asset_id|assetId|id)=(\d{5,})", t)
    if m:
        return m.group(1)
    m = re.search(r"[/_-](\d{5,})(?:[/?#._-]|$)", t)
    return m.group(1) if m else ""

def sample_contributor(cid, sort="most_downloaded"):
    out = []
    for a in SAMPLE[:12]:
        b = dict(a); b["contributor_id"] = cid
        b["contributor_url"] = "https://stock.adobe.com/contributor/" + cid
        out.append(b)
    return _filter_sort(out, "", "all", sort, "all")

def sample_asset(aid):
    b = dict(SAMPLE[0]); b["asset_id"] = aid
    return [b]

def _num(v):
    if isinstance(v, (int, float)):
        return int(v)
    t = str(v or "").strip().lower().replace(",", "")
    mult = 1
    if t.endswith("k"): mult, t = 1000, t[:-1]
    elif t.endswith("m"): mult, t = 1000000, t[:-1]
    try:
        return int(float(t) * mult)
    except Exception:
        return 0

def _first(it, names, default=""):
    for n in names:
        v = it.get(n)
        if v not in (None, "", [], {}):
            return v
    return default

def _norm_type(v):
    t = str(v or "vector").strip().lower()
    return {"vectors": "vector", "vector": "vector", "photos": "photo",
            "photo": "photo", "images": "photo", "image": "photo",
            "illustrations": "illustration", "illustration": "illustration",
            "videos": "video", "video": "video",
            "templates": "template", "template": "template",
            "3d render": "3d", "3d renders": "3d", "3d": "3d"}.get(t, t)

def _norm_date(v):
    """Return (display '12 Nov 2025', datetime or None)."""
    if isinstance(v, (int, float)) and v > 0:  # epoch seconds/ms
        ts = v / 1000 if v > 1e11 else v
        d = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)
        return d.strftime("%d %b %Y"), d
    t = str(v or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d", "%d %b %Y", "%b %d, %Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            d = datetime.strptime(t[:len(fmt) + 6] if "T" in fmt else t, fmt)
            return d.strftime("%d %b %Y"), d
        except Exception:
            continue
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00")).replace(tzinfo=None)
        return d.strftime("%d %b %Y"), d
    except Exception:
        return (t or "—"), None

def _normalize_item(it, type_hint=""):
    if not isinstance(it, dict):
        return None
    downloads = _num(_first(it, ["downloads", "downloadCount", "totalDownloads",
                                  "downloadsCount", "download_count"], 0))
    _stats = it.get("stats") if isinstance(it.get("stats"), dict) else {}
    if not downloads:
        downloads = _num(_stats.get("downloads"))
    uploaded, up_dt = _norm_date(_first(
        it, ["uploadDate", "uploaded", "dateUploaded", "upload_date",
             "createdAt", "created_at", "uploadedAt", "uploaded_at", "date"], ""))
    per_month = _num(_first(it, ["perMonth", "downloadsPerMonth", "per_month",
                                  "monthlyDownloads", "performancePerMonth"], 0))
    if not per_month and downloads and up_dt:
        months = max((datetime.now() - up_dt).days / 30.44, 1)
        per_month = round(downloads / months)
    contributor = _first(it, ["contributor", "author", "creator", "artist",
                               "contributorName", "authorName", "creatorName"], "—")
    contributor_obj = contributor if isinstance(contributor, dict) else {}
    if isinstance(contributor, dict):
        contributor = contributor.get("name") or contributor.get("username") or "—"
    contributor_id = _first(it, ["authorId", "contributorId", "creatorId",
                                   "author_id", "contributor_id", "creator_id"], "")
    if not contributor_id and contributor_obj:
        contributor_id = (contributor_obj.get("id") or contributor_obj.get("authorId")
                          or contributor_obj.get("contributorId")
                          or contributor_obj.get("creatorId") or "")
    contributor_id = str(contributor_id or "").strip()
    contributor_url = _first(it, ["authorUrl", "contributorUrl", "creatorUrl",
                                     "author_url", "contributor_url",
                                     "creator_url"], "")
    if not contributor_url and contributor_obj:
        contributor_url = (contributor_obj.get("url") or contributor_obj.get("link")
                           or contributor_obj.get("authorUrl")
                           or contributor_obj.get("contributorUrl")
                           or contributor_obj.get("creatorUrl") or "")
    contributor_url = str(contributor_url or "").strip()
    if contributor_url and not contributor_url.startswith("http"):
        contributor_url = ""
    if not contributor_url and contributor_id:
        from urllib.parse import quote as _q
        contributor_url = "https://stock.adobe.com/contributor/" + _q(contributor_id, safe="")
    def _url_of(v):
        if isinstance(v, dict):
            return v.get("url") or v.get("src") or v.get("href") or ""
        if isinstance(v, list):
            for x in v:
                u = _url_of(x)
                if u:
                    return u
            return ""
        return str(v or "")
    def _is_video_url(u):
        return str(u).split("?")[0].split("#")[0].lower().endswith(
            (".mp4", ".webm", ".mov", ".m4v"))
    _raw_typ = _first(it, ["contentType", "type", "assetType",
                           "mediaType", "content_type", "asset_type"], "")
    # Selected type is the hint: an item returned for type=video must not
    # be dropped/mislabeled just because its type field is missing.
    typ = _norm_type(_raw_typ) if _raw_typ else (type_hint or "vector")
    preview = _url_of(_first(it, ["previewUrl", "videoUrl", "preview_url",
                                   "mp4Url", "videoPreviewUrl", "video_preview",
                                   "previewVideo", "renditionUrl", "previews",
                                   "renditions", "video_preview_url",
                                   "preview"], ""))
    thumb = _url_of(_first(it, ["thumbnailUrl", "thumbnail_url", "thumbnail",
                                 "thumbUrl", "thumb", "imageUrl", "image_url",
                                 "image", "posterUrl", "poster_url", "poster",
                                 "previewImageUrl", "preview_image",
                                 "compUrl", "comp_url", "compImageUrl",
                                 "largeThumbnailUrl", "smallThumbnailUrl",
                                 "mediaUrl", "media_url", "src", "href"], ""))
    if not str(thumb).startswith("http"):
        # Nested shapes (media/images/renditions/files/…): take the
        # first real image URL anywhere in the item, preferring ftcdn.
        found = []
        def _scan(v, depth=0):
            if depth > 4 or len(found) > 20:
                return
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    if k2.lower() in ("avatar", "avatarurl", "profileimage",
                                      "profile_image", "logo"):
                        continue
                    _scan(v2, depth + 1)
            elif isinstance(v, list):
                for v2 in v[:10]:
                    _scan(v2, depth + 1)
            elif isinstance(v, str) and v.startswith("http"):
                low = v.lower().split("?")[0]
                if low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                    found.append(v)
        _scan(it)
        thumb = next((u for u in found if "ftcdn" in u),
                     found[0] if found else thumb)
    if _is_video_url(thumb):  # thumbnail field actually holds the video
        preview = preview or thumb
        thumb = ""
    if preview and not _is_video_url(preview) and typ != "video":
        # previewUrl is just a still image for non-video assets
        thumb = thumb or preview
        preview = ""
    if not str(preview).startswith("http"):
        preview = ""
    country = _first(it, ["authorCountry", "contributorCountry",
                           "creatorCountry", "country", "countryName",
                           "author_country", "contributor_country"], "")
    if not country and contributor_obj:
        country = (contributor_obj.get("country")
                   or contributor_obj.get("countryName") or "")
    if isinstance(country, dict):
        country = country.get("name") or ""
    category = _first(it, ["category", "categoryName", "categories"], "")
    if isinstance(category, list):
        category = category[0] if category else ""
    if isinstance(category, dict):
        category = category.get("name") or category.get("title") or ""
    kw = _first(it, ["keywords", "tags"], "")
    if isinstance(kw, list):
        kw = ", ".join(str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in kw)
    ai_val = _first(it, ["isAiGenerated", "isAI", "ai", "isGenerativeAI",
                          "generativeAI", "is_ai", "aiGenerated",
                          "is_ai_generated"], False)
    return dict(
        title=str(_first(it, ["title", "name", "caption"], "Untitled")),
        type=typ,
        downloads=downloads, per_month=per_month,
        contributor=str(contributor), contributor_id=contributor_id,
        contributor_url=contributor_url, country=str(country or ""),
        category=str(category or ""), uploaded=uploaded,
        icon="idcard", keywords=str(kw),
        ai=ai_val is True or str(ai_val).lower() in ("true", "yes", "1", "ai"),
        featured=bool(_first(it, ["featured", "isFeatured"], False)),
        asset_id=str(_first(it, ["assetId", "asset_id", "stockId", "id"], "")),
        url=str(_first(it, ["url", "assetUrl", "asset_url", "pageUrl", "adobeUrl", "link"], "")),
        thumbnail=str(thumb) if str(thumb).startswith("http") else "",
        thumbnailUrl=str(thumb) if str(thumb).startswith("http") else "",
        previewUrl=preview,
        search_query=str(_first(it, ["searchQuery", "search_query", "query"], "") or ""),
        views=_num(_first(it, ["viewCount", "views", "view_count"], 0)) or _num(_stats.get("views")),
        similar=_num(_first(it, ["similarAssets", "similarCount",
                                   "similar_assets"], 0)))

PER_PAGE = 50  # 50/page halves Apify cost vs 100; Next fetches more
MAX_PAGE = 10
_APIFY_CACHE = {}  # (q, type, sort, ai, needed) -> (expires_at, results); live only
_APIFY_CACHE_TTL = 7 * 24 * 3600  # 7 days: repeat searches cost no credit
_SORT_MAP = {"most_downloaded": "downloads", "newest": "newest",
             "featured": "featured", "undiscovered": "undiscovered"}
_TYPE_MAP = {"vector": "vector", "photo": "photo",
             "illustration": "illustration", "video": "video",
             "template": "template", "3d": "3d", "audio": "audio"}

def _apify_payload(q, typ, sort="relevance", needed=PER_PAGE,
                   contributor="", asset=""):
    if asset:
        # IDs as integers: string IDs silently matched 0 assets live.
        return {"assetIds": [int(asset) if str(asset).isdigit() else asset],
                "maxItems": 1}
    if contributor:
        # cliqtomedia field is creatorIds (strings); contributorIds
        # returned live 0 results for valid contributor 207193819.
        payload = {"creatorIds": [str(contributor)],
                   "maxItems": needed, "maxItemsPerSearch": needed,
                   "sortBy": _SORT_MAP.get(sort, "downloads")}
        if typ and typ != "all" and typ in _TYPE_MAP:
            payload["assetTypes"] = [_TYPE_MAP[typ]]
        return payload
    queries = list(q) if isinstance(q, (list, tuple)) else [q or "id card icon"]
    payload = {"searchQueries": queries,
               "maxItems": needed,
               # cap each query so a mixed feed is not all first-query
               "maxItemsPerSearch": -(-needed // max(len(queries), 1)),
               "keywordReport": True}  # ask actor for total result count
    if sort in _SORT_MAP:  # relevance: omit sortBy (actor default)
        payload["sortBy"] = _SORT_MAP[sort]
    if typ and typ != "all" and typ in _TYPE_MAP:
        payload["assetTypes"] = [_TYPE_MAP[typ]]
    return payload

_TOTAL_FIELDS = ["totalResults", "total_results", "totalCount", "total_count",
                 "totalAssets", "total_assets", "totalItems", "total_items",
                 "nbResults", "nb_results", "resultCount", "resultsCount",
                 "totalFound", "total_found", "totalHits", "total_hits",
                 "hits", "found", "total"]
_TOTAL_NESTED = ["keywordReport", "keyword_report", "report", "summary",
                 "meta", "metadata", "pagination", "searchInfo",
                 "search_info", "stats"]

def _total_from_obj(obj, allow_count=False):
    if not isinstance(obj, dict):
        return 0
    fields = _TOTAL_FIELDS + (["count"] if allow_count else [])
    best = 0
    for f in fields:
        best = max(best, _num(obj.get(f)))
    for n in _TOTAL_NESTED:
        v = obj.get(n)
        if isinstance(v, dict):
            best = max(best, _total_from_obj(v, allow_count=True))
        elif isinstance(v, list):
            for x in v:
                best = max(best, _total_from_obj(x, allow_count=True))
    return best

def _is_report_item(it):
    """Keyword-report object (not an asset): explicit report marker, or a
    total field with no asset identity (id/title/url/thumbnail)."""
    if not isinstance(it, dict):
        return False
    marker = str(it.get("type") or it.get("reportType") or it.get("kind") or "").lower()
    if "report" in marker or marker in ("summary", "keywordreport", "keyword_report"):
        return True
    if it.get("keywordReport") is True or it.get("isReport") is True:
        return True
    has_total = _total_from_obj(it, allow_count=True) > 0
    has_asset = any(it.get(k) for k in
                    ("assetId", "asset_id", "stockId", "title", "name",
                     "url", "assetUrl", "thumbnailUrl", "thumbnail"))
    return has_total and not has_asset

def _split_total(items):
    """-> (total_or_0, asset_items). Report items are dropped from cards;
    a total field riding on asset items is read but assets are kept."""
    total, assets = 0, []
    for it in items or []:
        if _is_report_item(it):
            total = max(total, _total_from_obj(it, allow_count=True))
        else:
            total = max(total, _total_from_obj(it))
            assets.append(it)
    return total, assets

def apify_search(q, typ, sort="relevance", ai="all", needed=PER_PAGE,
                 contributor="", asset="", ttl=None):
    """Live route (only when APIFY_TOKEN is set). Verified actor:
    cliqtomedia~adobe-stock-scraper (APIFY_ACTOR_ID env overrides).
    Successful results cached 7 days to save Apify cost; a larger cached
    fetch is reused (truncated) for a smaller page request."""
    q_key = ("|".join(q) if isinstance(q, (list, tuple)) else (q or "")).strip().lower()
    base = (q_key, typ or "all", sort or "relevance", ai or "all",
            contributor or "", asset or "")
    key = base + (needed,)
    with _lock:
        now = time.time()
        candidates = [(k[6], v[1], v[2] if len(v) > 2 else 0)
                      for k, v in _APIFY_CACHE.items()
                      if k[:6] == base and k[6] >= needed and v[0] > now and v[1]]
        if candidates:
            candidates.sort(key=lambda c: c[0])
            return [dict(x) for x in candidates[0][1][:needed]], candidates[0][2]
    def run(actor, payload):
        url = (f"https://api.apify.com/v2/acts/{urllib.parse.quote(actor, safe='~')}"
               f"/run-sync-get-dataset-items?token={urllib.parse.quote(APIFY_TOKEN)}&timeout=120")
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=130) as r:
                items = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            snippet = body.replace(APIFY_TOKEN, "***")[:200] if APIFY_TOKEN else body[:200]
            raise RuntimeError(f"Apify HTTP {e.code}: {snippet}".strip())
        wrap_total = 0
        if isinstance(items, dict):  # some actors wrap results
            wrap_total = _total_from_obj(items, allow_count=True)
            items = items.get("items") or items.get("results") or items.get("data") or []
        total, asset_items = _split_total(items if isinstance(items, list) else [])
        _hint = typ if typ and typ != "all" else ""
        return ([x for x in (_normalize_item(it, _hint) for it in asset_items) if x],
                max(total, wrap_total))
    out, total = run(APIFY_ACTOR_ID, _apify_payload(q, typ, sort, needed, contributor, asset))
    if contributor and not out:
        # Fallback actor: quarra uses contributors:[id].
        out, total = run("quarra~adobe-stock-scraper",
                         {"contributors": [str(contributor)], "maxItems": needed})
    # Live results already match the keyword; only apply type/ai/sort locally.
    result = _filter_sort(out, "", "all" if asset else typ,
                          "relevance" if asset else sort,
                          "all" if asset else ai)[:1 if asset else needed]
    if result:  # cache only non-empty, so a 0-result miss retries live
        with _lock:
            _APIFY_CACHE[key] = (time.time() + (ttl or _APIFY_CACHE_TTL),
                                 [dict(x) for x in result], total)
    return result, total

def _paginate(results, page):
    start = (page - 1) * PER_PAGE
    return results[start:start + PER_PAGE], (len(results) == page * PER_PAGE and page < MAX_PAGE)

def rapidapi_search(q, typ, sort="relevance", ai="all", needed=PER_PAGE, contributor="", asset=""):
    """Keyword search via RapidAPI Omkar Adobe Stock Scraper (free
    1,000 calls/month, 100 assets/call). Cached 7 days like Apify."""
    q_key = "rapidapi:" + (q or "").strip().lower() + "|" + contributor + "|" + asset
    base = (q_key, typ or "all", sort or "relevance", ai or "all", "", "")
    key = base + (needed,)
    with _lock:
        now = time.time()
        candidates = [(k[6], v[1], v[2] if len(v) > 2 else 0)
                      for k, v in _APIFY_CACHE.items()
                      if k[:6] == base and k[6] >= needed and v[0] > now and v[1]]
        if candidates:
            candidates.sort(key=lambda c: c[0])
            return [dict(x) for x in candidates[0][1][:needed]], candidates[0][2]
    pages = max(1, -(-needed // 100))
    out, total = [], 0
    for pg in range(1, pages + 1):
        params = {"page": pg}
        if contributor:
            params["contributor"] = contributor
            if q:
                params["query"] = q
        elif asset:
            # /assets/details required field is "asset", not "id":
            # live HTTP 400 "asset: Missing data for required field;
            # id: Unknown field" (verified 2027-01-01).
            params = {"asset": asset}
        else:
            params["query"] = q
        if ai == "ai":
            params["ai"] = "only"
        elif ai == "exclude":
            params["ai"] = "exclude"
        # ai=all: omit param = include both (ai=all is HTTP 400)
        # RapidAPI allowed types (live HTTP 400 lists them):
        # photo, illustration, vector, video, template, 3d.
        # Selected type -> only that type's data.
        if typ in ("photo", "illustration", "vector", "video",
                   "template", "3d"):
            params["type"] = typ
        _rsort = {"most_downloaded": "downloads", "newest": "newest",
                  "featured": "popularity", "undiscovered": "undiscovered"}
        if sort in _rsort:
            params["sort"] = _rsort[sort]
        if asset:
            # Details endpoint rejects search filters as unknown fields.
            params = {"asset": asset}
        _path = ("/contributors/assets" if contributor else
                 "/assets/details" if asset else "/assets/search")
        url = (f"https://{RAPIDAPI_HOST}{_path}?"
               + urllib.parse.urlencode(params))
        req = urllib.request.Request(url, headers={
            "X-RapidAPI-Key": RAPIDAPI_KEY, "X-RapidAPI-Host": RAPIDAPI_HOST})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            snippet = body.replace(RAPIDAPI_KEY, "***")[:300] if RAPIDAPI_KEY else body[:300]
            raise RuntimeError(f"RapidAPI HTTP {e.code}: {snippet}".strip())
        items = data.get("results") or [] if isinstance(data, dict) else []
        if isinstance(items, dict):
            items = [items]
        if asset and not items and isinstance(data, dict):
            # Details returns the asset object itself (docs example);
            # tolerate result/asset/data wrappers too.
            _one = (data.get("result") or data.get("asset")
                    or data.get("data") or data)
            if isinstance(_one, dict) and (_one.get("id") or _one.get("title")):
                items = [_one]
        total = max(total, _num((data.get("pagination") or {}).get("total")), _num(data.get("count")), _num(data.get("total")))
        _hint = typ if typ and typ != "all" and not asset else ""
        out += [x for x in (_normalize_item(it, _hint) for it in items) if x]
        if len(items) < 100:
            break
    result = _filter_sort(out, "", "all" if asset else typ,
                          "relevance" if asset else sort,
                          "all" if asset else ai)[:1 if asset else needed]
    if asset and result:
        result[0]["asset_id"] = result[0].get("asset_id") or str(asset)
        result[0]["url"] = result[0].get("url") or f"https://stock.adobe.com/{asset}"
    if result:
        with _lock:
            _APIFY_CACHE[key] = (time.time() + _APIFY_CACHE_TTL,
                                 [dict(x) for x in result], total)
    return result, total

def search(q, typ, sort="relevance", ai="all", page=1, contributor="", asset=""):
    # Empty keyword: no feed, no Apify fetch — caller shows a prompt.
    if not (q or "").strip() and not contributor and not asset:
        return [], ("live" if APIFY_TOKEN else "sample"), None, 0
    def fallback():
        if asset:
            return sample_asset(asset)
        if contributor:
            return sample_contributor(contributor, sort)
        return sample_search(q, typ, sort, ai)
    # RapidAPI free first for keyword search; Apify is the backup and
    # still handles contributor/asset lookups.
    if RAPIDAPI_KEY:
        try:
            results, total = rapidapi_search(q, typ, sort, ai,
                                             needed=page * PER_PAGE,
                                             contributor=contributor, asset=asset)
            if not results and q and not contributor and not asset:
                # Transient 0 seen live (video search, 2027-01-01):
                # same query returned results moments later. Retry once
                # before falling back to Apify/sample (which showed 0).
                time.sleep(1)
                results, total = rapidapi_search(q, typ, sort, ai,
                                                 needed=page * PER_PAGE)
            if results:
                return results, "live", None, total
        except Exception as e:
            print(f"RapidAPI search failed: {e}", flush=True)  # Render logs
            rapid_err = str(e)
        else:
            rapid_err = "RapidAPI returned 0 results"
    else:
        rapid_err = ""
    if APIFY_TOKEN:
        try:
            results, total = apify_search(q, typ, sort, ai, needed=page * PER_PAGE,
                                          contributor=contributor, asset=asset)
            return results, "live", None, total
        except Exception as e:  # fall back, but say so — never fake live
            print(f"Apify search failed: {e}", flush=True)  # Render logs
            err = ("Live data এখন আসেনি — একটু পরে আবার Search চাপুন। "
                   "(Live data unavailable, please search again.)")
            # Asset/contributor lookup must never show sample designs
            # (emoji cards) as if they were that image/portfolio;
            # empty + error is honest.
            return ([] if (asset or contributor) else fallback()), "sample", err, 0
    if asset or contributor:  # never sample cards for ID lookups
        return [], "sample", ("Live data এখন আসেনি — একটু পরে আবার চেষ্টা করুন।"
                              if rapid_err else None), 0
    return fallback(), "sample", None, 0

FAVICON_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAgAAAAIACAIAAAB7GkOtAAANAElEQVR42u3dMU5j25qGYYMQARU5wZJHQQ2IWTAMZuEBMQskR0QkRBUglZAxYOPttdf6v+cJWq2+3fdwTN/v3b9NcS5ubu8WAOS59BIACAAAAgCAAAAgAAAIAAACAIAAACAAAAgAAAIAgAAAIAAACAAAAgCAAAAgAAAIAAACAIAAACAAAAgAAAIAgAAACAAAAgCAAAAgAAAIAAACAIAAACAAAAgAAAIAgAAAML8rL0FjL/fPXgT4ynKz9iI0c3Fze+dVsPWgCgKAxQc9EACMPoiBAGD0QQwEwO4DSiAAph+QAQGw+4ASCIDpB2RAAEw/IAMCYPoBGRAA0w/IgACYfkAGBMD0AzLQWOivg7b+gE2IuwBMP+AUSLwArD9gJeIuANMPOAUSLwDrD9iNxABYf8B67FX5LSDTD0yi6ttBZS8A6w/Yk8QAWH/AqiQGwPoDtuUQpT4DMP1AA2U+EqhzAVh/wNokBsD6AzYnMQDWH7A8iQGw/oD9SQyA9QesUGIArD9gixIDYP0Bi5QYAOsP2KXcCwCAuAB4/AesU2IArD9goxIDYP0BS5UYAOsP2KvcCwCAuAB4/AccAYkBsP6ABiQGwPoDGpB7AQAQFwCP/4AjIDEA1h/QgNwLAIC4AHj8BxwBiQGw/oAG5F4AAMQFwOM/4AhwAQAQEwCP/4AjwAUAQEwAPP4DjgAXAAAxAfD4DzgCXAAAxATA4z/gCHABABATAI//gCPABQCAAABQOwDe/wGSzbuBLgAAF4DHf4CkJXQBALgAABCA2lcPQFfm2kMXAIALAGBky83aiyAAgPWn1wD4AACw/rOvogsAqLP+7gABADz7IwCA9aefAPgAALD+PWyjCwAotf7OAgEAPPsjAID1RwAA689sAfAJMHDu9R+3E40X0gUAePZ3AQBYfwEAsP4CADDe+suGAACe/REAwPozYwD8DChg/fvZSRcAUHP93RACAHj2RwAA648AANYfAQDKrr+oCADg2R8BAKw/AgBY/3BXXgIo7Ppx2/Iv9/aw6m39l5u1P4IqAGD32/11fyyBZ/8eeAsIrH/rr8H6uwCAgtO/88V8PgWsvwsAqLz+X31Vs6y/5AgAWP+ZvzZDLABAIusvAEDW47/1FwAgd/3/rP4qkAAAcXpYfwQAsP4IAFTR8/s/1l8AAM/+XfAxgAAAnv0RAMD6CwCA9RcAgLLr72MAAQByn/01QACAxPXXAAEActd/sVj4J0QKAJC4/ggAYP0RAMD6CwCA9RcAgLLr76eABADw7C8AANZfAACsvwAAlF1/HwMIAODZXwAArL8AAFh/AQCsf1k+BhAAwLN/risvAfDZ6/ZJDAQAEAMxEABADArFYLlZh//DYQQAEINQPgQGEACAX/H4LwCA9R9M+J8GEADAs78AACAAAB7/BQCg8vonfwwgAIBnfwEAsP5J/ElgYCQ7v7zBb3UWACD08f9jD34dg9hfCiQAwDDr//1MTxIDAQAYbP3FQACAmk55i0YMBAAY9fF/wjfov4pB5scAAgB0vf5turLcrAMbIABA1+vfZpQzfwrIHwQD0tc/lgAAnbL+AgAkPv5bfwEAEtcfAQBC19/jvwAA1h8BADJYfwEAQh//EQAgcf09/gsAYP0RACCD9RcAIPHx3/rPxS+DY0h7f6u7HRlx/REA+P3uf/5XlWCg9ffNmpG3gBhm+g//Zzn5pz5Zf1wA1H/q//7/6nX7NPnX8/aw8k2x/gIAna7/zhPutBm4ftzWKIG3/vEWEP1O/1Tv5PxZ/T3H2P0vgfX3+C8A0MuDf7MMXD9uR8yA9UcACFr/nQxMu4BDnwLWXwCgl+lv9gM802ZgoAb4M18IAFkP/m0yYP0RABhj/afNQP9HwOzrf46fykUAGHv6O/lzW6dnoOcGWH8EAA/+La4BrP8Q/EEwTP+Xz8tlZmvepFl/FwAMs/6nXAMdvgvkoMEFgPU/dUBHfJL11j8CgOmfbEwHWjTrz/e8BYT1P3pVvali/QUA4tZ/oAyoFD/yFhCm/9SR7fBR15s/uACw/onXgPVHALD+0Rmw/vzIW0CY/smfvtcz/s5Lf+YLAcD6d/EiNC6BE4SjeAsI63/eF6TlP+Fg3r9Zj/8uAEw/+1+cs14D1h8XANbfNWD9EQCsf0wGvPXP73gLCNM/20s3yZtC3vzBBYD1T7wGrD8uAEy/a8D6IwBY/8Ff2MNLMO/3wvoX4C0grH93L/Ihr7PvBS4ATH/lF/yra2D2b4fHfxcA1p8ZrgHrjwBg/aMzYP05nbeAKDL9r9un2n8eqodvh/V3AWD9e1z/9/9qocAFQMr6f1789/+J347g8R8BoP6D/zf/kgxYfwSA+g/+MmD9OZbPACi7/h//900YuAAYe/pPeRp1DXj8RwBIefD//t9ECaw/3gKy/qFL5H0h648LwPRHL5H3hay/CwDr36mX++cGS+QawAWA6e9u/ds/87oGPP67ALD+WevvGrD+LgCsf+70uwasvwBg+tPXXwYQAKx/9Pp/figuXwKP/wKA9Tf9iQeB9RcATL/1T8yA9c/kp4Csv/X/5WKWGU3r7wLA+pt+1wACgOm3/jEZ8PgvAFh/05+YAesfzmcA1t/6Tzypo/w9Wn9cAKbf+p/x77Tbb5D1RwCsv+lv8Tc+VqfJ4S0g62/9W7wCHf6KC3ABmH7rn3UNWH8EYDDXj9v3/2agHzIx/R1mwPojAOPt/mK0ny+0/kNcA4TzGYD1t/5zvlAtXyuP/7gABpv+hbd9XAPWHwHw4G/9y2fgTCWw/uzlLSDrb/27eyWnfTGtPy6AwXjbRwZOvwZMPwIw2OO/B38myYD1RwCsv/WPy4DpRwDG420fDnzN98bA7iMAQ1pu1ouN9efob8HOTwyDAAy4/oP4/4z59rDyjYPR+TFQ63/0+gMuAFKm3/qDAODBH6jDW0DW3/qDCwDTb/1BAPDg7/sFAoAHf6AmnwFYf+sPLgCy19/0gwDgwR+I4C0g62/9wQVA3vqbfhAAPPgDcbwFZP0BAeA0o/yW/Nftk/UHBCCO6QcEIO4I8OAPCEBiA0w/IACJDbD+wF5+DLQy0w+4ABKPAOsPCEBiA6w/IABxDfDTPoAAJDL9gAAkHgHWHxCAuAZ42wcQgMQGmH5AABJZf0AA4o4Ab/sAApDYANMPCEBiA6w/MAm/C2gkph9wASQeAdYfEIC4Bvi8FxCAxAaYfkAAEll/QADijgBv+wACkNgA0w8IQGIDrD/Qhj8H0BHTD7gAEo8A6w8IgGd/AAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEI9Paw8tV6cbw4CAAAAgCAAJQ3ynU8y9fpxfHiIAAakPsVenG8OAgAAALgCAj72rw4XhwEQANyvyovjheHCV3c3N41+4u93D97xQ93/bj1H2Avjhcn0HKzdgE4BVa+Bi+OFwcXgGtg6z+9XhwvjgtAAAAEYALeAgIIJQAAAgCAAAAgAAAIAAACAIAAACAAAAgAAAIAgAAAIAAACAAAAgCAAABQJwDN/ikHAINquZMuAAAXAAACAIAAACAAAAgAAAJwHD8JCtDJQroAAFwAAAgAAAIAgABMxOfAAD1sowsAwAUAgAAAIABn4WMAgNlX0QUA4AIAQAAAEIBz8TEAwLx76AIAcAEAIAC1rx6Afsy4hC4AABeAIwAgaQNdAAAuAAAEIOcCAohdPxcAgAvAEQCQtHsuAAAXgCMAIGnxXAAALgBJBEjaOhcAgAtAGAGSVs4FAOACkEeApH1zAQC4AEQSIGnZLr1SAJmb5i0ggFD9BsARAHj8z70ANACw/qEBACA3AI4AwON/7gWgAYD1Dw2ABgDWPzcAAOQGwBEA2KvcC0ADAEsVGgANAGxUbgA0ALBOuQEAIDcAjgDALuVeABoAWKTQAGgAYItyA6ABgBXKDYAGAPYnNwAaAFie3ABoAGBzcgOgAYC1OdbFze1dse/Ny/2z/wcFTH/QBeAUAGxLegA0ALAquQHQAMCe/KjgZwA7fCQAmP6sC8ApAFiP9ABoAGA39qr/FtBH3g4CTH/WBeAUAKxE+gXgFABMf+gF4BQAbEL6BeAUADwOpgdABsD0CwAyAKZfAGQAMP0CIAOA6RcAGQBMvwAoAWD3BUAGANMvAEoA2H0BEAPA6AuAGABGXwD0ALD4AqAKgK0XAABmceklABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAICu/APzdje0ILiTVAAAAABJRU5ErkJggg=="

PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="google-site-verification" content="GSlgDGUsExImGIQWIYUXzdnd8xcknhQZ_AFgNcJmnHc">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stock Tracker — Adobe Stock Download Tracker for Contributors</title>
<meta name="description" content="Stock Tracker helps Adobe Stock contributors research keywords, download counts, downloads per month, trending niches and competitor portfolios. Free plan available; Starter ₹199/month and Pro ₹399/month in India.">
<meta name="keywords" content="Adobe Stock download tracker, Adobe Stock analytics, stock contributor tools, Adobe Stock keyword research, download count checker, trending Adobe Stock niches, portfolio tracker">
<meta name="robots" content="index,follow">
<link rel="canonical" href="https://stock-tracker-pqul.onrender.com/">
<link rel="icon" type="image/png" sizes="512x512" href="/favicon.png">
<link rel="shortcut icon" href="/favicon.ico">
<link rel="apple-touch-icon" href="/favicon.png">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Stock Tracker">
<meta property="og:url" content="https://stock-tracker-pqul.onrender.com/">
<meta property="og:title" content="Stock Tracker — Adobe Stock Download Tracker">
<meta property="og:description" content="See what actually sells on Adobe Stock: download counts, per-month performance, trending niches and competitor portfolios by keyword.">
<meta property="og:locale" content="en_IN">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="Stock Tracker — Adobe Stock Download Tracker">
<meta name="twitter:description" content="Research Adobe Stock keywords, download counts, trending niches and competitor portfolios before you design.">
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"WebApplication","name":"Stock Tracker","url":"https://stock-tracker-pqul.onrender.com/","applicationCategory":"BusinessApplication","operatingSystem":"Web","description":"Adobe Stock download tracker and keyword research tool for stock contributors.","offers":[{"@type":"Offer","name":"Free","price":"0","priceCurrency":"INR"},{"@type":"Offer","name":"Starter","price":"199","priceCurrency":"INR"},{"@type":"Offer","name":"Pro","price":"399","priceCurrency":"INR"}]}
</script>
<script src="https://accounts.google.com/gsi/client" async defer></script>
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
.loadmsg{grid-column:1/-1;text-align:center;color:var(--mut);font-weight:700;padding:56px 14px}
.spin{display:inline-block;width:34px;height:34px;vertical-align:middle;
 border:4px solid var(--line);border-top-color:#ff5a00;border-radius:50%;animation:spin .7s linear infinite}
.loadmsg .spin{display:block;margin:0 auto 14px}
@keyframes spin{100%{transform:rotate(360deg)}}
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
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px;align-items:stretch}
.pager{display:flex;gap:14px;align-items:center;justify-content:center;margin:22px 0 6px;font-weight:700}.pager .btn:disabled{opacity:.4;cursor:not-allowed}
.card{background:var(--card);border:1px solid var(--line);border-radius:22px;overflow:hidden;box-shadow:0 4px 18px rgba(11,30,58,.07);display:flex;flex-direction:column;min-width:0;width:100%;height:100%}
.thumb{flex:none;height:230px;min-height:230px;background:#f7f1e5;display:grid;place-items:center;position:relative;overflow:hidden}
body.dark .thumb{background:#16294f}
.thumb img{width:100%;height:100%;object-fit:contain}
.thumb video{width:100%;height:100%;object-fit:cover;cursor:pointer;background:#000}
.playbtn{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);width:56px;height:56px;border-radius:50%;border:0;background:rgba(11,30,58,.72);color:#fff;font-size:21px;cursor:pointer;display:grid;place-items:center;transition:opacity .2s;z-index:2}
.thumb.playing .playbtn{opacity:0;pointer-events:none}
a.playbtn{text-decoration:none}
.selcheck{position:absolute;top:12px;left:12px;width:24px;height:24px;accent-color:#2563eb;cursor:pointer;z-index:4;background:#fff;border-radius:6px;box-shadow:0 3px 12px rgba(11,30,58,.18)}
.ai{position:absolute;top:12px;left:46px;background:#fff;border-radius:8px;font-size:12px;font-weight:700;padding:4px 10px;color:#c2410c;z-index:3}
.heart{position:absolute;top:12px;right:12px;width:44px;height:44px;border-radius:50%;border:0;background:#fff;font-size:20px;cursor:pointer;color:#94a7c4;line-height:1;box-shadow:0 3px 12px rgba(11,30,58,.18);z-index:3}
.heart.on{color:#e11d48}
.thumbbtns{position:absolute;right:12px;bottom:12px;display:flex;gap:8px;z-index:3}
.iconbtn{width:42px;height:42px;border-radius:12px;border:0;background:#fff;color:var(--navy);font-size:18px;cursor:pointer;display:grid;place-items:center;box-shadow:0 3px 12px rgba(11,30,58,.16);text-decoration:none}
.iconbtn:hover{color:var(--orange)}
.body{padding:14px;display:flex;flex-direction:column;gap:12px;flex:1}
.titlebox{background:var(--soft);border-radius:14px;padding:12px 14px;display:flex;gap:10px;align-items:flex-start;flex:none;height:72px;overflow:hidden}
.titlebox.open{height:auto;overflow:visible}
.titleacts{display:flex;gap:6px;align-items:center;flex:none}
.titleall{border:0;background:none;color:#2563eb;font-weight:700;font-size:13.5px;cursor:pointer;padding:2px}
.titlebox h3{font-size:16px;line-height:1.4;flex:1;min-width:0;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.titlebox.open h3{display:block;-webkit-line-clamp:unset;overflow:visible}
.titlebox h3 a{color:inherit;text-decoration:none}
.titlebox h3 a:hover{text-decoration:underline;color:var(--orange)}
.copyicon{border:0;background:none;color:var(--mut);font-size:18px;cursor:pointer;padding:2px;flex:none}
.copyicon:hover{color:var(--orange)}
.statboxes{display:grid;grid-template-columns:1fr 1.25fr;gap:10px;flex:none;align-items:stretch}
.dlbox{background:#b6e61e;color:#0b1e3a;border-radius:14px;padding:12px 14px;position:relative;min-height:88px;height:100%}
.perfbox{background:linear-gradient(120deg,#2563eb,#06b6d4);color:#fff;border-radius:14px;padding:12px 14px;position:relative;min-height:88px;height:100%}
.perfbox.perf-mid{background:linear-gradient(120deg,#16a34a,#22c55e)}
.perfbox.perf-high{background:linear-gradient(120deg,#f97316,#f59e0b)}
.perfbox.perf-top{background:linear-gradient(120deg,#dc2626,#f97316)}
.dlbox small,.perfbox small{font-size:11.5px;font-weight:800;letter-spacing:.06em}
.dlbox .big,.perfbox .big{font-size:30px;font-weight:800;line-height:1.15}
.perfbox .big span{font-size:15px;font-weight:700}
.statboxes .sicon{position:absolute;top:10px;right:12px;font-size:16px;opacity:.85}
.chiprow{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start;align-content:flex-start;flex:none;min-height:76px}
.mchip{background:var(--card);border:1px solid var(--line);color:var(--mut);border-radius:10px;padding:6px 12px;font-size:13px;font-weight:600;max-width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mchip.typechip{color:#1d4ed8;border-color:#c9d6ee;text-transform:capitalize}
.mchip.datechip{color:#15803d;border-color:#bbf7d0;background:#f0fdf4;margin-left:auto;max-width:none}
body.dark .mchip.datechip{background:#123324}
.contribbar{display:flex;align-items:center;gap:10px;background:#f3e8ff;border-radius:14px;padding:11px 14px;flex:none;min-height:50px;color:#0b1e3a;text-decoration:none;font-weight:700;font-size:15px}
body.dark .contribbar{background:#2a2145;color:#eaf1ff}
.contribbar .person{background:#b6e61e;color:#0b1e3a;border-radius:7px;width:26px;height:26px;display:grid;place-items:center;font-size:14px;flex:none}
.contribbar .cname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.contribbar .country{border:1.5px solid #b6e61e;background:#fff;color:#0b1e3a;border-radius:999px;padding:3px 12px;font-size:13px;font-weight:600;flex:none}
.contribbar .arrow{margin-left:auto;color:#a855f7;font-size:19px;flex:none}
.kwbox{border:1.5px solid #d9f99d;background:#fcfff0;border-radius:16px;padding:13px 14px;margin-top:auto;min-height:138px}
body.dark .kwbox{background:#1a2b16;border-color:#3f6212}
.kwhead{display:flex;align-items:center;gap:8px;font-weight:800;letter-spacing:.04em;font-size:14.5px}
.kwcount{background:#b6e61e;color:#0b1e3a;border-radius:999px;padding:1px 11px;font-size:13px}
.kwhead .allbtn{margin-left:auto;border:0;background:none;font-weight:700;font-size:14.5px;cursor:pointer;color:var(--ink)}
.kwchips{display:flex;gap:7px;flex-wrap:wrap;margin-top:11px}
.kwchip{background:#fff;border:1.5px solid #d9f99d;color:#0b1e3a;border-radius:999px;padding:5px 13px;font-size:13.5px;font-weight:500;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kwchip.extra{display:none}
.kwbox.open .kwchip.extra{display:inline-block}
.toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,20px);background:var(--navy);color:#fff;font-weight:700;font-size:14.5px;padding:12px 22px;border-radius:999px;box-shadow:0 10px 30px rgba(4,14,34,.35);opacity:0;pointer-events:none;transition:opacity .2s,transform .2s;z-index:99}
.toast.show{opacity:1;transform:translate(-50%,0)}
.empty{grid-column:1/-1;text-align:center;color:var(--mut);padding:44px 14px;background:var(--card);border-radius:16px;border:1px dashed var(--line)}
.empty h3{color:var(--ink);margin-bottom:6px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;margin-top:22px;display:none}
.panel.show{display:block}
.hint{color:var(--mut);font-size:13.5px;margin-top:10px}
.portform{display:flex;gap:10px;flex-wrap:wrap}
.portform .in{flex:1;min-width:240px;display:flex;align-items:center;gap:8px;border:1.5px solid var(--line);border-radius:12px;padding:0 14px;background:var(--card)}
.portform input{flex:1;border:0;outline:0;background:transparent;color:var(--ink);font-size:15px;padding:13px 0;min-width:0}
.tracked{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.imgsearch{margin-top:22px;padding-top:20px;border-top:1px solid var(--line)}
.imgsearch h3{font-size:18px;margin-bottom:6px}
.imgrow{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;align-items:stretch}
.imgrow .in{flex:1;min-width:240px;display:flex;align-items:center;gap:8px;border:1.5px solid var(--line);border-radius:12px;padding:0 14px;background:var(--card)}
.imgrow input[type=text]{flex:1;border:0;outline:0;background:transparent;color:var(--ink);font-size:15px;padding:13px 0;min-width:0}
.imgfile{display:inline-flex;align-items:center;gap:8px;border:1.5px dashed var(--line);border-radius:12px;padding:0 18px;min-height:52px;cursor:pointer;font-weight:700;color:var(--ink)}
.imgfile input{display:none}
#imgPreview{display:none;max-width:100%;max-height:220px;border-radius:14px;margin-top:14px;border:1px solid var(--line)}
#imgPreview.show{display:block}
.profilehead{display:none;background:linear-gradient(120deg,#071a3d,#123a7a);color:#fff;border-radius:18px;padding:20px;margin:0 0 18px}
.profilehead.show{display:block}
.profilehead h2{font-size:24px;margin-bottom:4px}
.profilehead .pstats{display:flex;gap:22px;flex-wrap:wrap;margin-top:12px}
.profilehead .pstats small{display:block;opacity:.75;font-weight:700;letter-spacing:.04em}
.profilehead .pstats b{font-size:22px}
.profilehead select{background:#fff;color:#0b1e3a;border:0;border-radius:10px;padding:9px 12px;font-weight:700;cursor:pointer}
.contribbar .cmain{display:flex;align-items:center;gap:10px;flex:1;min-width:0;color:inherit;text-decoration:none}
.contribbar .cext{color:#a855f7;text-decoration:none;font-weight:800;padding:4px 6px;flex:none}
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
.plan{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:24px;position:relative}
.plan h3{font-size:18px}.plan .price{font-size:36px;font-weight:800;margin:10px 0 2px}
.plan .per{color:var(--mut);font-size:13.5px;margin-bottom:14px}
.plan ul{list-style:none;display:grid;gap:9px;font-size:14.5px;color:var(--mut);margin-bottom:18px}
.plan li::before{content:"✓ ";color:var(--orange);font-weight:800}
.plan button{width:100%;padding:13px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--ink);font-weight:700;cursor:pointer}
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
.ownermodal{max-width:980px;text-align:left;max-height:90vh;overflow:auto}
.ownermodal h2{text-align:center}
.ostats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:16px 0}
.ostat{background:var(--soft,#eef3fb);border:1px solid var(--line);border-radius:14px;padding:14px;text-align:center}
.ostat small{display:block;color:var(--mut);font-weight:700;text-transform:uppercase;font-size:11px;letter-spacing:.05em}
.ostat b{font-size:26px}
.otablewrap{overflow-x:auto;border:1px solid var(--line);border-radius:14px;margin-top:10px}
.otable{width:100%;border-collapse:collapse;font-size:14px;min-width:760px}
.otable th,.otable td{padding:10px;border-top:1px solid var(--line);text-align:left;vertical-align:top}
.otable th{border-top:0;color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.obadge{display:inline-block;padding:2px 9px;border-radius:999px;background:#e8eefb;font-weight:700;text-transform:capitalize}
.obadge.pending{background:#fff1d6}.obadge.off{background:#ffe1e1}
.oacts{display:flex;gap:6px;flex-wrap:wrap}
.oacts button{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:999px;padding:6px 10px;font-weight:700;cursor:pointer}
.oacts button:hover{border-color:var(--orange);color:var(--orange)}
.oacts button.approve{background:#0a9d58;color:#fff;border-color:#0a9d58}
.opending{background:#fff8ea;border:1px solid #f2d492;border-radius:14px;padding:12px 14px;margin:8px 0}
body.dark .ostat{background:#16294d}body.dark .opending{background:#2a2410}
.plan{cursor:pointer;transition:border-color .15s,box-shadow .15s,opacity .15s,filter .15s,background .15s}
.plan.sel{border:3px solid var(--orange);background:linear-gradient(rgba(255,90,0,.09),rgba(255,90,0,.09)),var(--card);box-shadow:0 8px 26px rgba(255,90,0,.22);opacity:1;filter:none}
.plan.sel button{background:var(--orange);border-color:var(--orange);color:#fff}
.plan.dim{opacity:.45;filter:grayscale(.65)}
.selmark{display:none;position:absolute;top:14px;right:14px;background:var(--orange);color:#fff;font-size:12px;font-weight:800;padding:5px 11px;border-radius:999px}
.plan.sel .selmark{display:inline-block}
.selectbar{display:none;gap:14px;align-items:center;justify-content:center;margin-top:20px;flex-wrap:wrap}
.selectbar.show{display:flex}
.selectbar .selinfo{font-weight:700}
.selectbar .go{padding:0 34px}
.userchip{display:flex;gap:8px;align-items:center;font-size:14px;font-weight:600}
.userchip .planchip{background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:4px 11px;font-size:12.5px;text-transform:capitalize}
.profilewrap{position:relative}
.avatarbtn{width:44px;height:44px;border-radius:50%;border:2px solid var(--orange);background:var(--orange);color:#fff;font-weight:800;font-size:18px;cursor:pointer;padding:0;overflow:hidden;display:grid;place-items:center;flex:none}
.avatarbtn img{width:100%;height:100%;object-fit:cover;display:block}
.profilemenu{position:absolute;right:0;top:calc(100% + 10px);width:min(300px,90vw);background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:16px;box-shadow:0 16px 44px rgba(4,14,34,.22);padding:14px;display:none;z-index:60;text-align:left}
.profilemenu.show{display:block}
.profilehead2{display:flex;gap:12px;align-items:center;padding-bottom:12px;border-bottom:1px solid var(--line);margin-bottom:8px;min-width:0}
.profilehead2 .avatarbtn{width:52px;height:52px;font-size:21px;cursor:default}
.profilehead2 .pname{font-weight:800;font-size:16px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.profilehead2 .pemail{color:var(--mut);font-size:13.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.profilehead2 .planchip{display:inline-block;background:#fff3e8;color:#c2410c;border:1px solid #fed7aa;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:800;text-transform:capitalize;margin-top:5px}
.profilemenu .pitem{display:flex;width:100%;gap:10px;align-items:center;border:0;background:none;color:var(--ink);padding:11px 10px;border-radius:10px;font-size:15px;font-weight:600;cursor:pointer;text-align:left}
.profilemenu .pitem:hover{background:var(--soft)}
.authform{display:grid;gap:12px;text-align:left;margin-top:6px}
.authform label{font-size:13px;font-weight:700;color:var(--mut)}
.authform input{width:100%;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:12px;padding:14px;font-size:16px;margin-top:5px;box-sizing:border-box}
.passwrap{position:relative;display:block}
.passwrap input{padding-right:48px}
.passeye{position:absolute;right:6px;top:50%;transform:translateY(-50%);margin-top:3px;background:none;border:0;cursor:pointer;font-size:19px;line-height:1;padding:8px;color:var(--mut)}
.passeye:hover{color:var(--ink)}
.autherr{color:#dc2626;font-size:14px;min-height:18px;text-align:left}
.authswitch{font-size:14px;color:var(--mut);margin-top:4px}
.authswitch button{background:none;border:0;color:var(--orange);font-weight:700;cursor:pointer;font-size:14px}
.gwrap{display:grid;gap:12px;justify-items:center;margin-top:14px}
.gdiv{display:flex;align-items:center;gap:12px;width:100%;color:var(--mut);font-size:13px}
.gdiv::before,.gdiv::after{content:"";flex:1;border-top:1px solid var(--line)}
.payopts{display:grid;gap:14px;text-align:left;margin-top:6px}
.paybox{border:1px solid var(--line);border-radius:14px;padding:16px}
.paybox h3{font-size:16px;margin-bottom:6px}
.paybox p{margin:0 0 10px;font-size:14px}
.paybox img.qr{width:180px;height:180px;display:block;margin:8px auto}
.paybox .go,.paybox .ghost{width:100%;justify-content:center;text-decoration:none}
.thumb img{cursor:zoom-in}
.titlebox h3 button{background:none;border:0;padding:0;font:inherit;color:inherit;text-align:left;cursor:pointer;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;width:100%}
.titlebox.open h3 button{display:block;-webkit-line-clamp:unset;overflow:visible}
.titlebox h3 button:hover{text-decoration:underline;color:var(--orange)}
#lightbox{z-index:70;background:rgba(4,14,34,.78)}
.lb{background:var(--card);color:var(--ink);border-radius:20px;max-width:920px;width:100%;max-height:92vh;overflow:auto;position:relative;padding:18px;text-align:left}
.lb .x{position:absolute;top:10px;right:12px;width:42px;height:42px;border-radius:50%;border:0;background:rgba(11,30,58,.75);color:#fff;font-size:19px;cursor:pointer;z-index:2}
.lbmedia{background:#f7f1e5;border-radius:14px;display:grid;place-items:center;overflow:hidden;min-height:220px}
body.dark .lbmedia{background:#16294f}
.lbmedia img{width:100%;max-height:62vh;object-fit:contain}
.lbmedia video{width:100%;max-height:62vh;background:#000}
.lb h2{font-size:21px;line-height:1.4;margin:16px 0 10px;padding-right:8px}
.lbstats{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0}
.lbstats span{background:var(--soft);border:1px solid var(--line);border-radius:999px;padding:7px 14px;font-weight:700;font-size:14px}
.lbkw{display:flex;gap:7px;flex-wrap:wrap;margin:12px 0}
.lblinks{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
.lblinks a{text-decoration:none;display:inline-flex;align-items:center;min-height:48px}
.toolbar{display:flex;gap:14px;align-items:center;flex-wrap:wrap;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 18px;margin:0 0 18px;box-shadow:0 4px 18px rgba(11,30,58,.05)}
.toolbar .rescount{font-size:16px;color:var(--mut);padding-right:18px;border-right:1px solid var(--line)}
.toolbar .rescount b{color:#7c3aed;font-size:22px}
.toolbar .tbsel{display:flex;align-items:center;gap:8px;color:var(--mut);font-weight:600}
.toolbar select{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:10px 12px;font-size:14.5px;font-weight:600;cursor:pointer}
.toolbar .spacer{flex:1}
#selectAllBtn{background:var(--card);color:#2563eb;border:1.5px solid #93c5fd;border-radius:10px;padding:10px 18px;font-weight:700;font-size:14.5px;cursor:pointer}
#selectAllBtn.on{background:#2563eb;color:#fff}
#exportBtn{background:#16a34a;color:#fff;border:0;border-radius:10px;padding:11px 20px;font-weight:800;font-size:14.5px;cursor:pointer}
#exportBtn:hover{background:#15803d}


/* logged-out landing */
#landing{display:none}
body.guest #landing{display:block}
body.guest #pillnav,body.guest #upgradeBtn{display:none}
body.guest main>*{display:none!important}
body.guest main>#pricing,body.guest main>footer{display:block!important}
.lnav{display:none;gap:26px;margin:0 auto;font-weight:600;font-size:15px}
.lnav a{text-decoration:none;padding:6px 2px}.lnav a.on{color:var(--orange);border-bottom:3px solid var(--orange)}
body.guest .lnav{display:flex}
.lhero{background:radial-gradient(900px 500px at 85% 20%,#7c3aed55,transparent),linear-gradient(120deg,#071a3d 20%,#2a1065 65%,#5b21b6);color:#fff;overflow:hidden}
.lwrap{max-width:1240px;margin:0 auto;padding:64px 18px 90px;display:grid;grid-template-columns:1.05fr .95fr;gap:36px;align-items:center}
.lpill{display:inline-block;border:1px solid #ffffff55;border-radius:999px;padding:7px 16px;font-weight:700;font-size:13.5px;margin-bottom:20px;background:#ffffff14}
.lhero h1{font-size:52px;line-height:1.12;letter-spacing:-.02em}
.lhero h1 .hl{color:#ff8a3d}
.lhero p{color:#dbe4ff;font-size:18px;line-height:1.55;margin:18px 0 28px;max-width:540px}
.lbtns{display:flex;gap:14px;flex-wrap:wrap}
.lbtn{border:0;border-radius:14px;padding:16px 28px;font-size:16.5px;font-weight:800;cursor:pointer;background:linear-gradient(90deg,#ff5a00,#ff8a3d);color:#fff;box-shadow:0 10px 28px rgba(255,90,0,.35)}
.lbtn.ghost2{background:transparent;border:1.5px solid #ffffff88;color:#fff;box-shadow:none}
.lchecks{display:flex;gap:20px;flex-wrap:wrap;margin-top:30px;font-weight:600;font-size:14.5px}
.lchecks span::before{content:"✓ ";color:#ff8a3d;font-weight:900}
.laptop{background:#0b1026;border:2px solid #ffffff33;border-radius:18px;padding:18px;box-shadow:0 30px 70px rgba(0,0,0,.45);transform:perspective(900px) rotateY(-7deg) rotateX(2deg)}
.laptop h4{font-size:15px;margin-bottom:4px}.laptop small{color:#a9bde0}
.chart{display:flex;align-items:end;gap:9px;height:150px;margin:18px 0;border-bottom:2px solid #ffffff22;padding:0 6px}
.chart i{flex:1;background:linear-gradient(180deg,#ff8a3d,#7c3aed);border-radius:7px 7px 0 0}
.lstats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.lstats div{background:#ffffff12;border-radius:12px;padding:12px}.lstats small{display:block}.lstats b{font-size:19px}
.lfeat{max-width:1240px;margin:0 auto;padding:56px 18px 8px;text-align:center}
.lfeat h2{font-size:36px}.lfeat h2 span{color:var(--orange)}
.lfeat>p{color:var(--mut);font-size:17px;margin:10px 0 30px}
.fgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;text-align:left}
.fcard{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:24px;box-shadow:0 6px 22px rgba(11,30,58,.06)}
.fcard .fic{width:54px;height:54px;border-radius:14px;display:grid;place-items:center;font-size:26px;background:#fff3e8;margin-bottom:14px}
.fcard h3{font-size:18px;margin-bottom:7px}.fcard p{color:var(--mut);line-height:1.5;font-size:14.5px}
.lcta{display:flex;gap:14px;justify-content:center;flex-wrap:wrap;margin:34px 0 10px}
.lcta .ghost2{color:var(--ink);border-color:var(--line)}
@media(max-width:900px){.lwrap{grid-template-columns:1fr;padding-top:42px}.lhero h1{font-size:36px}.fgrid{grid-template-columns:1fr 1fr}.lnav{display:none!important}}
@media(max-width:560px){.fgrid{grid-template-columns:1fr}.lfeat h2{font-size:27px}}

@media(max-width:1100px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))!important}.stats{grid-template-columns:repeat(2,1fr)}.plans{grid-template-columns:1fr}}
@media(max-width:700px){main{padding:22px 13px}h1{font-size:29px}
.grid{grid-template-columns:1fr!important}.card{width:100%;min-width:0}
.topin{padding:10px 13px;gap:10px}.logo{font-size:18px}
.pillnav{order:3;width:100%;overflow-x:auto;flex-wrap:nowrap}.pillnav button{white-space:nowrap;padding:8px 12px}
.right{margin-left:auto;flex-wrap:wrap;justify-content:flex-end}.btn{padding:9px 14px}
.bar .in{flex:1 1 100%;min-width:0}.count{margin-left:0;width:100%}
.go{flex:1}.ghost{flex:1;justify-content:center}
.filters{gap:14px}.f{flex:1 1 140px}.f select{width:100%}.radios{flex-wrap:wrap}
.statboxes{grid-template-columns:1fr 1.25fr}.dlbox .big,.perfbox .big{font-size:32px}
.thumb{height:215px;min-height:215px}.stats{gap:10px}.stat{padding:14px}.stat .n{font-size:24px}
.toolbar{gap:10px;padding:12px}.toolbar .rescount{border-right:0;padding-right:0}.toolbar .spacer{display:none}.toolbar .tbsel{flex:1}.toolbar select{flex:1;min-width:0}#selectAllBtn,#exportBtn{flex:1}}
__PRICING_CSS__</style></head><body>
<header class="top"><div class="topin">
 <a class="logo" id="logoLink" href="/" title="Stock Tracker home"><span class="mark">📈</span>Stock Tracker</a>
 <nav class="lnav"><a class="on" href="#landing">Home</a><a href="#lfeatures">Features</a><a href="#pricing">Pricing</a><a href="#lfeatures">How It Works</a><a href="mailto:mdsalium82@gmail.com">Contact</a></nav>
 <nav class="pillnav" id="pillnav">
  <button class="on" data-nav="search">🔍 Search</button>
  <button data-nav="trending">🔥 Trending</button>
  <button data-nav="portfolio">💼 Portfolio</button>
  <a href="/stroke" style="padding:8px 15px;border-radius:999px;font-size:14.5px;font-weight:600;color:var(--ink);text-decoration:none">✒️ Stroke Vector</a>
 </nav>
 <div class="right">
  <button class="btn orange" id="upgradeBtn">UPGRADE</button>
  <span id="authArea"></span>
 </div>
</div></header>
<section id="landing">
 <div class="lhero"><div class="lwrap">
  <div><span class="lpill">📈 For Adobe Stock Contributors</span>
   <h1>Track, Analyze &amp; Grow Your <span class="hl">Adobe Stock</span> Portfolio</h1>
   <p>Discover Adobe Stock trends, analyze top-performing assets, check competitors and make data-driven content that sells.</p>
   <div class="lbtns"><button class="lbtn" data-lact="signup" type="button">Get Started Free →</button>
   <button class="lbtn ghost2" data-lact="features" type="button">▶ See How It Works</button></div>
   <div class="lchecks"><span>Portfolio Analytics</span><span>Market Trends</span><span>Competitor Insights</span><span>Best Selling Assets</span></div>
  </div>
  <div class="laptop"><small>📈 Stock Tracker</small><h4>Adobe Stock Analytics</h4>
   <div class="chart"><i style="height:28%"></i><i style="height:40%"></i><i style="height:36%"></i><i style="height:55%"></i><i style="height:64%"></i><i style="height:78%"></i><i style="height:92%"></i><i style="height:100%"></i></div>
   <div class="lstats"><div><small>Total Results</small><b>217,539</b></div><div><small>Top Downloads</small><b>41,234</b></div><div><small>Searches / day</small><b>Free: 2</b></div></div>
  </div>
 </div></div>
 <div class="lfeat" id="lfeatures">
  <h2>Everything You Need to Succeed on <span>Adobe Stock</span></h2>
  <p>Powerful tools and insights to help you create, upload and sell smarter.</p>
  <div class="fgrid">
   <div class="fcard"><div class="fic">📊</div><h3>Trend Analysis</h3><p>Discover what's trending on Adobe Stock.</p></div>
   <div class="fcard"><div class="fic">👥</div><h3>Competitor Insights</h3><p>Analyze top contributors and their strategies.</p></div>
   <div class="fcard"><div class="fic">💼</div><h3>Portfolio Analytics</h3><p>Track your performance and portfolio growth.</p></div>
   <div class="fcard"><div class="fic">🔥</div><h3>Best Selling Assets</h3><p>Find high-demand content ideas and niches.</p></div>
  </div>
  <div class="lcta"><button class="lbtn" data-lact="signup" type="button">👤 Create Free Account →</button>
  <button class="lbtn ghost2" data-lact="login" type="button">▶ Log In</button></div>
 </div>
</section>
<main>
 <section class="hero" id="heroSec">
  <h1>Track Adobe Stock <span class="hl">Downloads</span></h1>
  <p class="tag">Search any keyword and see what actually sells — downloads, monthly performance and competition before you design.</p>
  <span class="badge" id="badge"__BADGE_STYLE__>Sample data — live data coming soon</span>
 </section>
 <section class="searchcard" id="searchSec">
  <form class="bar" id="f">
   <div class="in">🔍<input id="q" placeholder="ছবির ID / Adobe link / keyword — এখানে দিন" autocomplete="off">
   <button type="button" class="paste" id="pasteBtn">Paste</button></div>
   <button class="go" type="submit">Search</button>
   <button type="button" class="ghost" id="imgBtn">🖼 Search by Image</button>
   <button type="button" class="ghost" id="savedBtn">♥ Saved</button>
  </form>
  <p class="hint">💡 <b>ছবির ID</b> বা Adobe link উপরের box-এ দিন — ওই একটা ছবির downloads দেখাবে। Contributor-এর সব ছবি দেখতে নিচে <b>Portfolio Tracker</b>।</p>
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
 <section class="panel" id="trendingPanel">
  <h2>🔥 Trending Topics</h2>
  <p style="color:var(--mut);margin-bottom:6px">Tap a topic to see its most downloaded assets. Below: <b>Trending now</b> — top downloaded right now.</p>
  <div class="chips" id="trendChips" style="margin-top:10px"></div>
 </section>
 <section class="panel" id="portfolioPanel">
  <h2>💼 Portfolio Tracker</h2>
  <p style="color:var(--mut);margin-bottom:14px">👤 এখানে <b>contributor</b>-এর profile link / contributor ID দিন — তার সব ছবির downloads দেখাবে। একটা ছবির ID দিতে চাইলে নিচে <b>Search by Image → Track</b> ব্যবহার করুন।</p>
  <form class="portform" id="portForm">
   <div class="in">👤<input id="portInput" placeholder="https://stock.adobe.com/contributor/207193819  or  207193819" autocomplete="off">
   <button type="button" class="paste" id="portPaste">Paste</button></div>
   <button class="go" type="submit">Track</button>
  </form>
  <div class="tracked" id="trackedList"></div>
  <div class="imgsearch" id="imgSearch">
   <h3>🖼 Search by Image — ছবি দিয়ে খুঁজুন / Track করুন</h3>
   <p style="color:var(--mut)">🎯 <b>একটা ছবি Track করতে:</b> নিচের box-এ <b>ছবির ID</b> বা Adobe link দিয়ে <b>Track</b> চাপুন। অথবা ছবি upload / image link দিয়ে keywords search করুন।</p>
   <div class="imgrow">
    <label class="imgfile">📁 Choose image<input type="file" id="imgFile" accept="image/*"></label>
    <div class="in">🔗<input type="text" id="imgUrl" placeholder="ছবির ID / Adobe link / image URL এখানে দিন" autocomplete="off"></div>
    <button type="button" class="go" id="imgTrackBtn">🎯 Track করুন</button>
   </div>
   <img id="imgPreview" alt="Selected image preview">
   <div class="imgrow">
    <div class="in">🔍<input type="text" id="imgKw" placeholder="Keywords from the image — press Enter to search" autocomplete="off"></div>
   </div>
  </div>
 </section>
 <section class="profilehead" id="profileHead"></section>
 <section class="toolbar" id="toolbar" style="display:none">
  <div class="rescount"><b id="tbCount">0</b> <span id="tbLabel">Results</span></div>
  <label class="tbsel">⇅ <select id="tbSort" aria-label="Sort results">
   <option value="relevance">Default Results</option><option value="newest">Newest</option>
   <option value="featured">Featured</option><option value="most_downloaded">Most Downloaded</option>
   <option value="undiscovered">Undiscovered</option></select></label>
  <label class="tbsel">⧩ <select id="tbType" aria-label="Content type">
   <option value="all">All Types</option><option value="vector">Vector</option>
   <option value="photo">Photo</option><option value="illustration">Illustration</option>
   <option value="video">Video</option><option value="template">Template</option>
   <option value="3d">3D</option></select></label>
  <span class="spacer"></span>
  <button type="button" id="selectAllBtn">◎ Select All</button>
  <button type="button" id="exportBtn">⬇ Export CSV (0)</button>
 </section>
 <section class="grid" id="grid"></section>
 <div class="pager" id="pager" style="display:none">
  <button class="btn" id="prevPage" type="button">← Previous</button>
  <span id="pageInfo">Page 1</span>
  <button class="btn orange" id="nextPage" type="button">Next →</button>
 </div>
 <section class="panel" id="savedPanel">
  <h2>♥ Saved Items</h2>
  <div class="radios" id="savedTabs" style="display:inline-flex">
   <button type="button" class="on" data-st="images">Images</button>
   <button type="button" data-st="contributors">Contributors</button>
  </div>
  <div id="savedList" style="margin-top:10px"></div>
 </section>
 <section class="pricing" id="pricing">
  <h2>Simple pricing</h2><p style="color:var(--mut);margin-top:8px">India prices in ₹ via UPI · Outside India: PayPal in USD</p>
  <div class="toggle" id="billToggle">
   <button type="button" class="on" data-bill="monthly">Monthly</button>
   <button type="button" data-bill="annual">Annual</button>
  </div>
  <div class="plans">
   <div class="plan" data-plan-card="free"><span class="selmark">✓ Selected</span><h3>Free</h3><div class="price">₹0</div><div class="per">forever</div>
    <ul><li>2 searches per day</li><li>Download counts</li><li>All content types</li></ul>
    <button data-plan="free">Start Free</button></div>
   <div class="plan" data-plan-card="starter"><span class="selmark">✓ Selected</span><h3>Starter</h3><div class="price" data-m="₹199" data-a="₹1,999">₹199</div>
    <div class="per" data-m="per month in India · PayPal $4/month outside India" data-a="per year in India · PayPal $40/year outside India">per month in India · PayPal $4/month outside India</div>
    <ul><li>20 searches per day</li><li>Portfolio Tracker</li><li>Saved items</li></ul>
    <button data-plan="starter">Choose Starter</button></div>
   <div class="plan" data-plan-card="pro"><span class="selmark">✓ Selected</span><h3>Pro <span class="pro">POPULAR</span></h3>
    <div class="price" data-m="₹399" data-a="₹3,999">₹399</div>
    <div class="per" data-m="per month in India · PayPal $8/month outside India" data-a="per year in India · PayPal $80/year outside India">per month in India · PayPal $8/month outside India</div>
    <ul><li>Unlimited searches</li><li>Trending best-sellers</li><li>Search by Image</li><li>CSV export</li></ul>
    <button data-plan="pro">Choose Pro</button></div>
  </div>
  <div class="selectbar" id="selectBar">
   <span class="selinfo" id="selInfo"></span>
   <button class="go" id="continueBtn" type="button">Select Plan</button>
  </div>
 </section>
 <footer>Stock Tracker — built for stock contributors. __FOOTER_NOTE__<br>
 <a href="/privacy" style="color:var(--orange);font-weight:700">Privacy Policy</a> ·
 <a href="/terms" style="color:var(--orange);font-weight:700">Terms of Service</a> ·
 <a href="mailto:mdsalium82@gmail.com" style="color:var(--orange);font-weight:700">Contact</a></footer>
</main>
<div class="toast" id="toast" role="status" aria-live="polite">Copied</div>
<div class="overlay" id="overlay"><div class="modal">
 <button class="x" id="modalX">✕</button>
 <div class="crown" id="modalIcon">👑</div>
 <h2 id="modalTitle">Unlock with PRO</h2>
 <p id="modalText"></p>
 <div id="modalBody"></div>
 <button class="go" id="modalGo">See Plans</button>
</div></div>
<div class="overlay" id="authOverlay"><div class="modal">
 <button class="x" id="authX">✕</button>
 <div class="crown">👤</div>
 <h2 id="authTitle">Create your account</h2>
 <p id="authSub">Free account: 2 searches every day.</p>
 <form class="authform" id="authForm">
  <label>Email<input id="authEmail" type="email" required autocomplete="email" placeholder="you@example.com"></label>
  <label id="authCodeWrap" style="display:none">Email code<input id="authCode" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="6-digit code from your email"></label>
  <label id="authPassWrap"><span id="authPassLabel">Password</span><span class="passwrap"><input id="authPass" type="password" required minlength="6" autocomplete="current-password" placeholder="At least 6 characters"><button class="passeye" id="passEye" type="button" aria-label="Show password" title="Show password">👁️</button></span></label>
  <div class="authswitch" id="forgotRow" style="display:none;text-align:right"><button type="button" id="forgotBtn">Forgot password?</button></div>
  <div class="autherr" id="authErr"></div>
  <button class="go" id="authSubmit" type="submit">Sign Up</button>
  <div class="authswitch" id="authSwitch"></div>
 </form>
 <div class="gwrap" id="googleWrap" style="display:none">
  <div class="gdiv">or</div>
  <div id="googleBtn"></div>
 </div>
</div></div>
<div class="overlay" id="payOverlay"><div class="modal" style="max-width:480px">
 <button class="x" id="payX">✕</button>
 <div class="crown">👑</div>
 <h2 id="payTitle">Checkout</h2>
 <p id="payText"></p>
 <div class="payopts" id="payBody"></div>
</div></div>
<div class="overlay" id="ownerOverlay"><div class="modal ownermodal">
 <button class="x" id="ownerX">✕</button>
 <div class="crown" style="text-align:center">👑</div>
 <h2>Owner Dashboard</h2>
 <p style="text-align:center">Your account is <b>Pro — unlimited</b>. Manage users, plans and pending payments here.</p>
 <div id="ownerBody">Loading…</div>
</div></div>
<div class="overlay" id="lightbox" role="dialog" aria-modal="true" aria-label="Asset preview"><div class="lb">
 <button class="x" id="lbX" aria-label="Close">✕</button>
 <div class="lbmedia" id="lbMedia"></div>
 <h2 id="lbTitle"></h2>
 <div class="lbstats" id="lbStats"></div>
 <div class="lbkw" id="lbKw"></div>
 <div class="lblinks" id="lbLinks"></div>
</div></div>
<script>
const ST_LIVE=__LIVE__;const ST_UPI="__UPI_ID__";const ST_GOOGLE_ID="__GOOGLE_CLIENT_ID__";
const ICONS={idcard:'🪪',badge:'🏷️',lanyard:'🎗️',cards:'🗂️',flower:'🌸',tooth:'🦷',solar:'☀️',truck:'🚚',photo:'🖼️',cat:'🐱',mountain:'⛰️',abstract:'🎨',video:'🎬',ev:'🔌',phone:'📱'};
const POPULAR=['business','technology','nature','background','people','food','travel','abstract','education','lifestyle'];
const TRENDING=[['💼','business icon'],['🤖','ai technology'],['💍','wedding'],['🦷','dental'],
 ['☀️','solar energy'],['🚚','transport'],['🍔','food'],['✈️','travel'],['💰','finance'],
 ['🎓','education'],['🏥','health'],['🌿','nature background'],['🪪','id card icon'],
 ['📱','social media'],['🏠','real estate'],['⚽','sports']];
const $=id=>document.getElementById(id);
const fmt=n=>Number(n||0).toLocaleString('en-US');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let type='all', ai='all', searched=false, lastResults=[], page=1, hasNext=false, lastTotal=0;
const store={
 get(k,d){try{return JSON.parse(localStorage.getItem('st_'+k))??d}catch(e){return d}},
 set(k,v){try{localStorage.setItem('st_'+k,JSON.stringify(v))}catch(e){}},
 remove(k){try{localStorage.removeItem('st_'+k)}catch(e){}}
};
if(store.get('dark',false))document.body.classList.add('dark');
function darkLabel(){return document.body.classList.contains('dark')?'☀️ Light mode':'🌙 Dark mode'}
function toggleDark(){document.body.classList.toggle('dark');
 store.set('dark',document.body.classList.contains('dark'));
 const b=$('darkBtn');if(b)b.textContent=document.body.classList.contains('dark')?'☀️':'🌙';
 const m=$('menuDarkBtn');if(m)m.textContent=darkLabel();}

let me=null; // {user, guest:{used,limit}} from /api/me
function myPlan(){return me&&me.user?me.user.plan:'guest'}
function myUsed(){return me?(me.user?me.user.searches_used_today:me.guest.used):0}
function myLimit(){return me?(me.user?me.user.search_limit:me.guest.limit):2}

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
 const plan=myPlan();
 if(plan==='pro'||(plan==='starter'&&feature!=='Search by Image')){
  openModal('👑',feature,'This feature is included in your '+
   plan.charAt(0).toUpperCase()+plan.slice(1)+' plan and opens with live data.','','OK',()=>{});
  return;
 }
 openModal('👑',feature+' is a PRO feature',
  'Upgrade to Starter or Pro to unlock '+feature+', more daily searches and full download analytics. Free plan includes 2 searches per day.');
}
$('upgradeBtn').onclick=()=>$('pricing').scrollIntoView({behavior:'smooth'});
$('imgBtn').onclick=()=>{openPortfolio();
 setTimeout(()=>$('imgSearch').scrollIntoView({behavior:'smooth',block:'start'}),350);};
let currentSection='search';
// Switching sections clears the previous section's results: stat boxes,
// toolbar, pager, count and design cards never carry over. Portfolio
// shows only Portfolio Tracker + Search by Image (tracked-profile or
// image-search results appear only after the user runs them there);
// designs belong to Search (after a search) and Trending.
function clearResultsUI(){
 $('stats').style.display='none';$('toolbar').style.display='none';
 $('pager').style.display='none';$('count').textContent='';
 $('grid').innerHTML='';
 $('profileHead').classList.remove('show');$('profileHead').innerHTML='';
 selected.clear();lastResults=[];lastTotal=0;hasNext=false;page=1;searched=false;
}
function showSection(name){
 currentSection=name;
 document.querySelectorAll('#pillnav button').forEach(x=>x.classList.toggle('on',x.dataset.nav===name));
 const search=name==='search';
 $('heroSec').style.display=search?'':'none';
 $('searchSec').style.display=search?'':'none';
 $('tabs').style.display=search?'':'none';
 renderRecent();
 $('trendingPanel').classList.toggle('show',name==='trending');
 $('portfolioPanel').classList.toggle('show',name==='portfolio');
 clearResultsUI();
 if(name!=='trending')trendingLoaded=false;  // re-entering Trending reloads it
 if(search)emptyState();
 window.scrollTo({top:0,behavior:'smooth'});
}
// Logout/login start from a clean, empty Search home: keyword, filters,
// portfolio/image inputs, results/stat boxes and Recent Searches from
// the previous session never carry over.
function resetSearchState(){
 store.remove('recent');
 $('q').value='';$('portInput').value='';
 $('imgUrl').value='';$('imgKw').value='';$('imgFile').value='';showImgPreview('');
 $('sort').value='relevance';$('tbSort').value='relevance';
 type='all';$('ctype').value='all';$('tbType').value='all';
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x.dataset.t==='all'));
 ai='all';
 document.querySelectorAll('#aiRadios button').forEach(x=>x.classList.toggle('on',x.dataset.ai==='all'));
 currentMode={};trendingLoaded=false;
 $('savedPanel').classList.remove('show');
 $('lightbox').classList.remove('show');document.body.style.overflow='';
 history.replaceState(null,'','/');
 showSection('search');  // clears results UI + shows empty prompt
 renderRecent();         // recent list is gone, row stays hidden
}
$('pillnav').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 if(b.dataset.nav==='trending')openTrending();
 else if(b.dataset.nav==='portfolio')openPortfolio();
 else showSection('search');
});
async function openDashboard(){
 await fetchMe();
 const u=me&&me.user;
 const plan=u?u.plan:'guest';
 const limit=myLimit();
 openModal('📊','Your Dashboard',
  u?('Signed in as '+u.email):'You are browsing as a guest. Create a free account to save your plan.',
  '<div class="dashrow"><span>Account</span><b>'+(u?esc(u.email):'Guest')+'</b></div>'+
  '<div class="dashrow"><span>Plan</span><b style="text-transform:capitalize">'+plan+'</b></div>'+
  '<div class="dashrow"><span>Searches used today</span><b>'+myUsed()+' / '+(limit===null?'Unlimited':limit)+'</b></div>'+
  (u&&u.pending_plan?'<div class="dashrow"><span>Pending plan</span><b style="text-transform:capitalize">'+esc(u.pending_plan)+' (waiting for payment confirmation)</b></div>':'')+
  '<div class="dashrow"><span>Saved items</span><b>'+store.get('saved',[]).length+'</b></div>'+
  '<div class="dashrow"><span>Data source</span><b>'+(ST_LIVE?'Live data':'Sample data')+'</b></div>'+
  '<div style="height:14px"></div>',
  u?'Upgrade plan':'Create free account',
  u?null:()=>openAuth('signup'));
};
let selectedPlan=null, billing='monthly', pendingPlanAfterAuth=null;
const PLAN_LABEL={free:'Free — ₹0',starter:'Starter',pro:'Pro'};
function planPriceText(plan){
 if(plan==='free')return '₹0';
 const m={starter:['₹199 / month','PayPal $4 / month outside India'],pro:['₹399 / month','PayPal $8 / month outside India']};
 const a={starter:['₹1,999 / year','PayPal $40 / year outside India'],pro:['₹3,999 / year','PayPal $80 / year outside India']};
 const v=billing==='annual'?a[plan]:m[plan];
 return v[0]+' in India via UPI ('+v[1]+')';
}
function selectPlan(plan){
 selectedPlan=plan;
 document.querySelectorAll('[data-plan-card]').forEach(c=>{
  const on=c.dataset.planCard===plan;
  c.classList.toggle('sel',on);
  c.classList.toggle('dim',!on);
  c.setAttribute('aria-pressed',on?'true':'false');
 });
 $('selInfo').textContent='Selected: '+PLAN_LABEL[plan]+' · '+planPriceText(plan);
 $('continueBtn').textContent=plan==='free'?'Continue with Free':'Select '+PLAN_LABEL[plan];
 $('selectBar').classList.add('show');
}
document.querySelector('.plans').addEventListener('click',e=>{
 const card=e.target.closest('[data-plan-card]');if(!card)return;
 selectPlan(card.dataset.planCard);
});
$('continueBtn').onclick=()=>{if(selectedPlan)startCheckout(selectedPlan)};
async function startCheckout(plan){
 await fetchMe();
 if(!me||!me.user){pendingPlanAfterAuth=plan;openAuth('signup');return}
 if(plan==='free'){
  const r=await fetch('/api/plan/select',{method:'POST',
   headers:{'Content-Type':'application/json'},
   body:JSON.stringify({plan:'free',billing:billing})});
  const d=await r.json();
  await fetchMe();
  openModal('✅','Free plan active',
   'Your free account is ready: 2 searches every day.','','Start searching',
   ()=>window.scrollTo({top:0,behavior:'smooth'}));
  return;
 }
 openCheckout(plan);
}
function loadRazorpayScript(){
 return new Promise((resolve,reject)=>{
  if(window.Razorpay)return resolve();
  const s=document.createElement('script');
  s.src='https://checkout.razorpay.com/v1/checkout.js';
  s.onload=resolve;s.onerror=()=>reject(new Error('load'));
  document.head.appendChild(s);
 });
}
async function payRazorpay(plan){
 const msg=$('rzpMsg'),btn=$('rzpBtn');
 btn.disabled=true;msg.textContent='Creating secure payment…';
 try{
  const r=await fetch('/api/razorpay/order',{method:'POST',
   headers:{'Content-Type':'application/json'},
   body:JSON.stringify({plan:plan,billing:billing})});
  const d=await r.json();
  if(!r.ok)throw new Error(d.error||'Could not start payment. Use UPI below.');
  await loadRazorpayScript();
  const rzp=new Razorpay({key:d.key_id,order_id:d.order_id,amount:d.amount,
   currency:d.currency,name:d.name,description:d.description,
   prefill:d.prefill,theme:{color:'#f97316'},
   handler:async(resp)=>{
    msg.textContent='Payment done — activating your plan…';
    const vr=await fetch('/api/razorpay/verify',{method:'POST',
     headers:{'Content-Type':'application/json'},body:JSON.stringify(resp)});
    const vd=await vr.json();
    if(vr.ok&&vd.activated){
     await fetchMe();
     $('payBody').innerHTML='<div class="paybox"><h3>✅ '+PLAN_LABEL[plan]+' plan active</h3>'+
      '<p>Thank you! Your plan is now active.</p></div>';
    }else{
     msg.textContent=vd.error||'Confirmation pending — plan will activate shortly.';
     btn.disabled=false;
    }
   },
   modal:{ondismiss:()=>{btn.disabled=false;msg.textContent='Payment cancelled. You can try again or use UPI below.';}}});
  rzp.on('payment.failed',resp=>{
   btn.disabled=false;
   msg.textContent=(resp.error&&resp.error.description)||'Payment failed. Try again or use UPI below.';
  });
  rzp.open();
 }catch(e){btn.disabled=false;msg.textContent=e.message||'Payment could not start. Use UPI below.';}
}
async function openCheckout(plan){
 const r=await fetch('/api/plan/select',{method:'POST',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify({plan:plan,billing:billing})});
 const d=await r.json();
 if(!r.ok){openModal('⚠️','Checkout',d.error||'Please log in first.','','OK',()=>{});return}
 const c=d.checkout;
 $('payTitle').textContent=PLAN_LABEL[plan]+' plan — '+planPriceText(plan);
 $('payText').textContent=c.message;
 const upiQr=c.upi_link?
  '<img class="qr" alt="UPI QR code" src="https://api.qrserver.com/v1/create-qr-code/?size=360x360&data='+
   encodeURIComponent(c.upi_link)+'">':'';
 $('payBody').innerHTML=
  (c.razorpay?'<div class="paybox"><h3>🇮🇳 India — Razorpay ₹'+c.inr.toLocaleString('en-IN')+'</h3>'+
   '<p>UPI, card or netbanking. Plan activates automatically after payment.</p>'+
   '<button class="go" id="rzpBtn" type="button">Pay ₹'+c.inr.toLocaleString('en-IN')+' with Razorpay</button>'+
   '<p id="rzpMsg" style="font-size:13px;color:var(--mut)"></p></div>':'')+
  '<div class="paybox"><h3>🇮🇳 India — UPI ₹'+c.inr.toLocaleString('en-IN')+'</h3>'+
   (c.upi_id?upiQr+'<p>Scan with any UPI app, or pay to <b>'+esc(c.upi_id)+'</b></p>'
            :'<p>UPI payment details will be shared after you tap “I have paid” / contact support. Amount: <b>₹'+c.inr.toLocaleString('en-IN')+'</b></p>')+
  '</div>'+
  '<div class="paybox"><h3>🌍 Outside India — PayPal $'+c.usd+'</h3>'+
   '<p>Pay securely with PayPal (card accepted).</p>'+
   '<a class="go" style="display:grid;place-items:center" href="'+esc(c.paypal_url)+'" target="_blank" rel="noopener">Pay $'+c.usd+' with PayPal</a></div>'+
  '<button class="ghost" id="paidBtn" type="button">I have paid</button>'+
  '<p style="font-size:13px;color:var(--mut);text-align:center">'+(c.razorpay?'Razorpay payment activates automatically. Manual UPI/PayPal activates after confirmation.':'Plan activates after payment confirmation — it does not switch on automatically.')+'</p>';
 $('payOverlay').classList.add('show');
 if(c.razorpay&&$('rzpBtn'))$('rzpBtn').onclick=()=>payRazorpay(plan);
 $('paidBtn').onclick=async()=>{
  await fetchMe();
  $('payBody').innerHTML='<div class="paybox"><h3>⏳ Payment pending confirmation</h3>'+
   '<p>Thank you. Your '+PLAN_LABEL[plan]+' plan will activate after the payment is confirmed. '+
   'You can keep using your current plan until then.</p></div>';
 };
}
$('payX').onclick=()=>$('payOverlay').classList.remove('show');
$('payOverlay').addEventListener('click',e=>{if(e.target.id==='payOverlay')e.target.classList.remove('show')});
$('billToggle').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#billToggle button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');
 const annual=b.dataset.bill==='annual';
 document.querySelectorAll('.plan .price[data-m]').forEach(el=>el.textContent=annual?el.dataset.a:el.dataset.m);
 document.querySelectorAll('.plan .per[data-m]').forEach(el=>el.textContent=annual?el.dataset.a:el.dataset.m);
 billing=annual?'annual':'monthly';
 if(selectedPlan)selectPlan(selectedPlan);
});
$('pasteBtn').onclick=async()=>{
 try{$('q').value=await navigator.clipboard.readText();$('q').focus()}
 catch(e){$('q').focus();$('q').placeholder='Press Ctrl+V to paste keyword'}
};

function renderRecent(){
 const rec=store.get('recent',[]);
 const row=$('recentRow');
 if(!rec.length){row.style.display='none';row.innerHTML='';return}
 row.style.display=(typeof currentSection==='undefined'||currentSection==='search')?'flex':'none';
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

let selected=new Set();
function perfScore(a){return a.downloads>0?Math.max(1,Math.min(100,Math.round((+a.per_month||0)*4))):0}
function perfClass(score){return score>=90?' perf-top':score>=70?' perf-high':score>=35?' perf-mid':''}
function updateToolbar(){
 const n=lastResults.length;
 const pre='';
 if(lastTotal&&lastTotal>n){$('tbCount').textContent=fmt(lastTotal);
  $('tbLabel').textContent=pre+'Results ('+fmt(n)+' shown · Page '+page+')';}
 else{$('tbCount').textContent=fmt(n);
  $('tbLabel').textContent=pre+'shown · Page '+page;}
 $('exportBtn').textContent='⬇ Export CSV ('+(selected.size||n)+')';
 const all=n>0&&selected.size===n;
 $('selectAllBtn').textContent=all?'◎ Deselect All':'◎ Select All';
 $('selectAllBtn').classList.toggle('on',all);
}
function csvCell(v){const t=String(v==null?'':v);return /[",\n]/.test(t)?'"'+t.replace(/"/g,'""')+'"':t}
function exportCSV(){
 const idx=selected.size?[...selected].sort((a,b)=>a-b):lastResults.map((_,i)=>i);
 if(!idx.length){showToast('No results');return}
 const head=['title','downloads','per_month','performance','type','category','uploaded','contributor','country','keywords','adobe_url'];
 const lines=[head.join(',')].concat(idx.map(i=>{const a=lastResults[i];return[
  a.title,a.downloads,a.per_month,perfScore(a),a.type,a.category||'',a.uploaded||'',
  a.contributor||'',a.country||'',kwList(a).join(', '),a.url||''].map(csvCell).join(',')}));
 const blob=new Blob(['\ufeff'+lines.join('\n')],{type:'text/csv;charset=utf-8'});
 const url=URL.createObjectURL(blob);const link=document.createElement('a');
 link.href=url;link.download='stock-tracker-results.csv';document.body.appendChild(link);
 link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
 showToast('CSV exported ('+idx.length+')');
}
$('exportBtn').onclick=exportCSV;
$('selectAllBtn').onclick=()=>{
 if(lastResults.length&&selected.size===lastResults.length)selected.clear();
 else selected=new Set(lastResults.map((_,i)=>i));
 document.querySelectorAll('#grid .selcheck').forEach(c=>{c.checked=selected.has(+c.dataset.sel)});
 updateToolbar();
};
$('tbSort').addEventListener('change',()=>{$('sort').value=$('tbSort').value;if(searched)run(false)});
$('tbType').addEventListener('change',()=>{
 type=$('tbType').value;$('ctype').value=type;
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x.dataset.t===type));
 if(searched)run(false);
});
$('grid').addEventListener('change',e=>{
 const c=e.target.closest('.selcheck');if(!c)return;
 if(c.checked)selected.add(+c.dataset.sel);else selected.delete(+c.dataset.sel);
 updateToolbar();
});
function emptyState(){
 $('stats').style.display='none';$('count').textContent='';$('toolbar').style.display='none';$('pager').style.display='none';selected.clear();lastResults=[];lastTotal=0;hasNext=false;
 if(currentSection==='portfolio'){$('grid').innerHTML='';return}  // Portfolio: panel only, no prompt/designs
 $('grid').innerHTML='<div class="empty"><h3>Write a keyword to search</h3>'+
  '<p>Type a keyword above and press Search. Popular Searches:</p><div class="chips" style="justify-content:center;margin-top:14px">'+
  POPULAR.map(p=>'<button type="button" class="chip pop" data-q="'+p+'">'+p+'</button>').join('')+
  '</div></div>';
}
let toastTimer=null;
function showToast(msg){
 const t=$('toast');t.textContent=msg;t.classList.add('show');
 clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.classList.remove('show'),1800);
}
async function copyText(text){
 try{
  if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);return true}
  throw new Error('clipboard unavailable');
 }catch(e){
  const ta=document.createElement('textarea');
  ta.value=text;ta.style.position='fixed';ta.style.opacity='0';
  document.body.appendChild(ta);ta.focus();ta.select();
  let ok=false;try{ok=document.execCommand('copy')}catch(err){}
  ta.remove();return ok;
 }
}
function kwList(a){
 const raw=String(a.keywords||'').trim();if(!raw)return[];
 return (raw.includes(',')?raw.split(','):raw.split(/\s+/)).map(s=>s.trim()).filter(Boolean);
}
function assetVideoSrc(a){
 const thumb=a.thumbnailUrl||a.thumbnail||'';
 const raw=a.previewUrl||(/\.(mp4|webm|mov|m4v)(\?|#|$)/i.test(thumb)?thumb:'');
 if(!raw)return'';
 try{if(new URL(raw).hostname==='stock.adobe.com')return '/api/preview?u='+encodeURIComponent(raw)}catch(e){}
 return raw;
}
function openLightbox(i){
 const a=lastResults[i];if(!a)return;
 const thumb=a.thumbnailUrl||a.thumbnail||'';
 const vid=assetVideoSrc(a);
 const poster=thumb&&!/\.(mp4|webm|mov|m4v)(\?|#|$)/i.test(thumb)?thumb:'';
 $('lbMedia').innerHTML=vid
  ?'<video controls autoplay muted loop playsinline src="'+esc(vid)+'"'+(poster?' poster="'+esc(poster)+'"':'')+'></video>'
  :(poster?'<img src="'+esc(poster)+'" alt="">':'<span style="font-size:96px;padding:40px">'+(ICONS[a.icon]||'🪪')+'</span>');
 $('lbTitle').textContent=a.title||'';
 $('lbStats').innerHTML='<span>⬇ '+fmt(a.downloads)+' downloads</span>'+
  '<span>~'+fmt(a.per_month)+' / month</span>'+
  (a.type?'<span>'+esc(a.type)+'</span>':'')+
  (a.uploaded?'<span>📅 '+esc(String(a.uploaded).replace(/^0/,''))+'</span>':'')+
  (a.contributor?'<span>👤 '+esc(a.contributor)+(a.country?' · '+esc(a.country):'')+'</span>':'');
 const kws=kwList(a);
 $('lbKw').innerHTML=kws.map(k=>'<span class="kwchip">'+esc(k)+'</span>').join('');
 $('lbLinks').innerHTML=
  (a.url?'<a class="go" href="'+esc(a.url)+'" target="_blank" rel="noopener">View on Adobe ↗</a>':'')+
  (a.contributor_id?'<a class="ghost" href="/?contributor='+encodeURIComponent(a.contributor_id)+'" target="_blank" rel="noopener">Track contributor ›</a>':'')+
  (a.contributor_url?'<a class="ghost" href="'+esc(a.contributor_url)+'" target="_blank" rel="noopener" title="Adobe profile">Adobe ↗</a>':'');
 $('lightbox').classList.add('show');
 document.body.style.overflow='hidden';
}
function closeLightbox(){
 const v=$('lbMedia').querySelector('video');if(v){v.pause();v.removeAttribute('src');v.load()}
 $('lbMedia').innerHTML='';
 $('lightbox').classList.remove('show');
 document.body.style.overflow='';
}
$('lbX').onclick=closeLightbox;
$('lightbox').addEventListener('click',e=>{if(e.target.id==='lightbox')closeLightbox()});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&$('lightbox').classList.contains('show'))closeLightbox()});
$('grid').addEventListener('click',async e=>{
 const pop=e.target.closest('.pop');
 if(pop){$('q').value=pop.dataset.q;run(true);return}
 const copy=e.target.closest('[data-copy]');
 if(copy){
  const a=lastResults[+copy.dataset.i];if(!a)return;
  const text=copy.dataset.copy==='keywords'?kwList(a).join(', '):a.title;
  if(!text){showToast('No keywords');return}
  showToast(await copyText(text)?'Copied':'Copy failed');
  return;
 }
 const tall=e.target.closest('.titleall');
 if(tall){const box=tall.closest('.titlebox');box.classList.toggle('open');
  tall.textContent=box.classList.contains('open')?'Less':'All';return}
 const allb=e.target.closest('.allbtn');
 if(allb){const box=allb.closest('.kwbox');box.classList.toggle('open');
  allb.textContent=box.classList.contains('open')?'Less':'All';return}
 const exp=e.target.closest('[data-expand]');
 if(exp){openLightbox(+exp.dataset.expand);return}
 const lb=e.target.closest('[data-lightbox]');
 if(lb){openLightbox(+lb.dataset.lightbox);return}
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
 else{saved.unshift({title:a.title,contributor:a.contributor,contributor_id:a.contributor_id||'',contributor_url:a.contributor_url||'',downloads:a.downloads,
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
   (s.contributor_id?'<a href="/?contributor='+encodeURIComponent(s.contributor_id)+'" target="_blank" rel="noopener">'+esc(s.contributor)+'</a>':esc(s.contributor))+
   ' · Uploaded: '+esc(s.uploaded)+' · '+esc(s.type)+'</small></span>'+
   '<b>'+fmt(s.downloads)+' downloads</b></div>').join('');
 }else{
  const by={};saved.forEach(s=>{const k=s.contributor;by[k]=by[k]||{n:0,id:s.contributor_id||''};by[k].n++});
  box.innerHTML=Object.entries(by).map(([name,v])=>'<div class="savedrow"><span><b>'+
   (v.id?'<a href="/?contributor='+encodeURIComponent(v.id)+'" target="_blank" rel="noopener">'+esc(name)+'</a>':esc(name))+
   '</b></span><small>'+v.n+' saved image'+(v.n>1?'s':'')+'</small></div>').join('');
 }
}
$('savedBtn').onclick=()=>{const p=$('savedPanel');p.classList.toggle('show');
 renderSaved();if(p.classList.contains('show'))p.scrollIntoView({behavior:'smooth'})};
$('savedTabs').addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 document.querySelectorAll('#savedTabs button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on');savedTab=b.dataset.st;renderSaved();
});

function extractContributorId(t){
 t=String(t||'').trim();if(/^\d+$/.test(t))return t;
 const m=t.match(/contributor\/(\d+)/i);return m?m[1]:'';
}
function extractAssetId(t){
 t=String(t||'').trim();if(/^\d+$/.test(t))return t;
 let m=t.match(/^(?:asset\s*)?(?:id\s*[:#]?\s*)?([\d][\d,\s]*)$/i);
 if(m){const d=m[1].replace(/\D/g,'');return d.length>=5?d:''}
 if(!/(adobe\.com|ftcdn\.net)/i.test(t)||/contributor\/\d+/i.test(t))return'';
 m=t.match(/(?:asset_id|assetId|id)=(\d{5,})/);if(m)return m[1];
 m=t.match(/[/_-](\d{5,})(?:[/?#._-]|$)/);return m?m[1]:'';
}
let currentMode={};
let trendingLoaded=false;
function runTrending(q){
 $('q').value=q;
 $('sort').value='most_downloaded';$('tbSort').value='most_downloaded';
 run(true);
}
function openTrending(){
 showSection('trending');
 const p=$('trendingPanel');
 $('trendChips').innerHTML=TRENDING.map(t=>
  '<button type="button" class="chip" data-trend="'+esc(t[1])+'">'+t[0]+' '+esc(t[1])+'</button>').join('');
 if(!trendingLoaded){trendingLoaded=true;runTrending('icon');}  // Trending now: top downloaded
}
$('trendChips').addEventListener('click',e=>{
 const c=e.target.closest('[data-trend]');if(c)runTrending(c.dataset.trend);
});
function openPortfolio(){
 showSection('portfolio');renderTracked();
 setTimeout(()=>$('portInput').focus(),300);
}
function trackedList(){return store.get('profiles',[])}
function renderTracked(){
 const list=trackedList();const box=$('trackedList');
 box.innerHTML=list.length?'<span class="lab" style="color:var(--mut);font-weight:700">Tracked:</span>'+
  list.map(x=>x.kind==='asset'
   ?'<button type="button" class="chip" data-asset="'+esc(x.id)+'" title="Asset ID '+esc(x.id)+'">🖼 '+esc(x.name||('Asset '+x.id))+
    (x.total?' · ⬇ '+fmt(x.total):'')+'</button>'
   :'<button type="button" class="chip" data-profile="'+esc(x.id)+'">👤 '+esc(x.name||x.id)+
    (x.total?' · ⬇ '+fmt(x.total):'')+'</button>').join('')
  :'<small style="color:var(--mut)">No tracked profiles or images yet.</small>';
}
$('trackedList').addEventListener('click',e=>{
 const a=e.target.closest('[data-asset]');if(a){runAsset(a.dataset.asset,true);return}
 const c=e.target.closest('[data-profile]');if(c)runProfile(c.dataset.profile,true);
});
$('portPaste').onclick=async()=>{
 try{$('portInput').value=await navigator.clipboard.readText();$('portInput').focus()}
 catch(e){$('portInput').focus()}
};
$('portForm').addEventListener('submit',e=>{
 e.preventDefault();
 const raw=$('portInput').value;
 // An Adobe asset link tracks that single image here; a bare number
 // in Portfolio is a contributor ID (bare image ID: Search box).
 if(/(adobe\.com|ftcdn\.net)/i.test(raw)&&!/contributor\/\d+/i.test(raw)){
  const aid=extractAssetId(raw);
  if(aid){runAsset(aid,true);return}
 }
 const id=extractContributorId(raw);
 if(!id){showToast('Paste a contributor link/ID or an Adobe asset link');return}
 runProfile(id,true);
});
// Search by Image (in Portfolio, together with profile link)
const IMG_STOP=new Set(['img','image','images','photo','picture','stock','adobe','download','file','jpg','jpeg','png','webp','gif','svg','copy','final','new','the','and','for','with','www','com','http','https']);
function keywordsFromName(name){
 let s=String(name||'');
 try{s=decodeURIComponent(s)}catch(e){}
 s=s.split(/[?#]/)[0].split('/').pop().replace(/\.[a-z0-9]{2,5}$/i,'');
 const words=s.toLowerCase().split(/[^a-z0-9]+/)
  .filter(w=>w.length>1&&!/^\d+$/.test(w)&&!IMG_STOP.has(w));
 return [...new Set(words)].slice(0,6).join(' ');
}
function showImgPreview(src){
 const p=$('imgPreview');
 if(src){p.src=src;p.classList.add('show')}else{p.removeAttribute('src');p.classList.remove('show')}
}
$('imgFile').addEventListener('change',e=>{
 const f=e.target.files&&e.target.files[0];if(!f)return;
 $('imgUrl').value='';
 const kw=keywordsFromName(f.name);
 if(kw)$('imgKw').value=kw;
 const rd=new FileReader();
 rd.onload=()=>showImgPreview(rd.result);
 rd.readAsDataURL(f);
 if(!kw){showToast('Type keywords for this image');$('imgKw').focus()}
});
function trackFromImageBox(){
 const raw=($('imgUrl').value||'').trim()||($('imgKw').value||'').trim();
 if(!raw){showToast('ছবির ID বা Adobe link দিন');$('imgUrl').focus();return}
 if(/contributor\/\d+/i.test(raw)){runProfile(extractContributorId(raw),true);return}
 const aid=extractAssetId(raw);
 if(aid){runAsset(aid,true);
  setTimeout(()=>$('grid').scrollIntoView({behavior:'smooth',block:'start'}),600);
  return}
 showToast('ছবির ID পাওয়া যায়নি — ID বা Adobe link দিন');$('imgUrl').focus();
}
$('imgTrackBtn').onclick=trackFromImageBox;
$('imgUrl').addEventListener('keydown',e=>{
 if(e.key==='Enter'){e.preventDefault();
  const raw=$('imgUrl').value.trim();
  if(extractAssetId(raw)||/contributor\/\d+/i.test(raw))trackFromImageBox();
  else runImageSearch();}
});
$('imgUrl').addEventListener('input',()=>{
 const u=$('imgUrl').value.trim();
 if(!u){showImgPreview('');return}
 if(extractAssetId(u)&&!/^https?:\/\//i.test(u)){showImgPreview('');return}
 showImgPreview(u);
 const kw=keywordsFromName(u);
 if(kw)$('imgKw').value=kw;
});
function runImageSearch(){
 const rawUrl=$('imgUrl').value.trim();
 if(rawUrl&&(extractAssetId(rawUrl)||/contributor\/\d+/i.test(rawUrl))){
  trackFromImageBox();return}
 let kw=$('imgKw').value.trim();
 if(extractAssetId(kw)){trackFromImageBox();return}
 if(!kw)kw=keywordsFromName($('imgUrl').value)||
  keywordsFromName(($('imgFile').files[0]||{}).name);
 if(!kw){
  showToast('Type keywords from the image first');
  $('imgKw').focus();return;
 }
 $('imgKw').value=kw;
 $('q').value=kw;
 $('sort').value='most_downloaded';$('tbSort').value='most_downloaded';
 run(true);  // Enter in the keyword box; results render below the Portfolio panel
 setTimeout(()=>$('toolbar').scrollIntoView({behavior:'smooth',block:'start'}),600);
}
$('imgKw').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();runImageSearch()}});
function saveTracked(id,patch,kind){
 kind=kind||'profile';
 const prev=trackedList().find(x=>x.id===id&&(x.kind||'profile')===kind)||{};
 const clean={};Object.keys(patch||{}).forEach(k=>{if(patch[k]!==undefined)clean[k]=patch[k]});
 const list=trackedList().filter(x=>!(x.id===id&&(x.kind||'profile')===kind));
 list.unshift(Object.assign({id:id,kind:kind,name:'',country:'',total:0,assets:0},prev,clean));
 store.set('profiles',list.slice(0,20));renderTracked();
}
function runAsset(aid,countUsage){
 $('q').value=aid;
 saveTracked(aid,{},'asset');  // chip saved on attempt, like profiles
 history.replaceState(null,'','/?asset='+encodeURIComponent(aid));
 run(countUsage,false,{asset:aid});
}
function runProfile(id,countUsage){
 $('portInput').value=id;$('q').value='';
 saveTracked(id);  // chip saved on attempt, even if 0 results come back
 history.replaceState(null,'','/?contributor='+encodeURIComponent(id));
 run(countUsage,false,{contributor:id});
}
function updateProfileHead(id){
 const head=$('profileHead');
 if(!id){head.classList.remove('show');head.innerHTML='';return}
 const first=lastResults[0]||{};
 const total=lastResults.reduce((s,a)=>s+(+a.downloads||0),0);
 const avg=lastResults.length?Math.round(lastResults.reduce((s,a)=>s+(+a.per_month||0),0)/lastResults.length):0;
 head.innerHTML='<h2>👤 '+esc(first.contributor||('Contributor '+id))+
  (first.country?' <small style="font-size:15px;opacity:.85">'+esc(first.country)+'</small>':'')+'</h2>'+
  '<div style="opacity:.85">Contributor ID '+esc(id)+' · '+
  '<a style="color:#ffb27a;font-weight:700" href="https://stock.adobe.com/contributor/'+encodeURIComponent(id)+'" target="_blank" rel="noopener">Adobe profile ↗</a></div>'+
  '<div class="pstats"><span><small>TOTAL DOWNLOADS (FETCHED)</small><b>⬇ '+fmt(total)+'</b></span>'+
  '<span><small>ASSETS FETCHED</small><b>'+fmt(lastResults.length)+'</b></span>'+
  '<span><small>AVG / MONTH</small><b>~'+fmt(avg)+'</b></span>'+
  '<span><small>SORT BY</small><select id="profSort">'+
  '<option value="downloads">Most Downloaded</option><option value="per_month">Per Month</option>'+
  '<option value="newest">Newest</option></select></span></div>';
 head.classList.add('show');
 $('profSort').onchange=()=>{
  const v=$('profSort').value;
  lastResults.sort((a,b)=>v==='newest'
   ?(new Date(b.uploaded)-new Date(a.uploaded))||(b.downloads-a.downloads)
   :(+b[v]||0)-(+a[v]||0));
  selected.clear();updateToolbar();renderCards();
 };
 saveTracked(id,lastResults.length
  ?{name:first.contributor||undefined,country:first.country||undefined,
    total:total,assets:lastResults.length}
  :{});  // 0 results: keep the chip (and any earlier totals) as saved on attempt
}
function showLoading(msg){
 $('stats').style.display='none';
 $('toolbar').style.display='none';$('pager').style.display='none';
 $('count').innerHTML='';
 $('grid').innerHTML='<div class="loadmsg" role="status" aria-live="polite">'+
  '<span class="spin"></span>'+esc(msg||'Loading…')+'</div>';
}
async function run(countUsage,keepPage,override){
 const q=$('q').value.trim();
 // Contributor mode only survives empty-q re-runs (filters/pagination).
 // Any typed keyword/asset search clears it, even with ?contributor= in URL.
 const keepMode=(!override&&currentMode.contributor&&!q)?currentMode:null;
 currentMode=override||keepMode||{};
 if(!override&&!keepMode){
  const cid=/contributor\/\d+/i.test(q)?extractContributorId(q):'';
  const aid=cid?'':extractAssetId(q);
  if(cid){currentMode={contributor:cid};saveTracked(cid)}
  else if(aid){currentMode={asset:aid};saveTracked(aid,{},'asset')}
 }
 if(currentMode.contributor){
  history.replaceState(null,'','/?contributor='+encodeURIComponent(currentMode.contributor));
 }else if(location.search){
  history.replaceState(null,'','/');  // drop stale ?contributor=/?asset=
 }
 if(!q&&!currentMode.contributor&&!currentMode.asset){
  searched=false;page=1;emptyState();if(currentSection==='search')$('q').focus();return;
 }
 // A contributor tracked from the Search box belongs in Portfolio.
 if(currentMode.contributor&&currentSection!=='portfolio'){showSection('portfolio');renderTracked()}
 if(countUsage&&!currentMode.contributor&&!currentMode.asset)pushRecent(q);
 if(!keepPage)page=1;
 searched=true;
 const t0=performance.now();
 const params=new URLSearchParams({q:(currentMode.contributor||currentMode.asset)?'':q,
  type:type,sort:currentMode.contributor?'most_downloaded':$('sort').value,ai:ai,
  count:countUsage?'1':'0',page:page});
 if(currentMode.contributor)params.set('contributor',currentMode.contributor);
 if(currentMode.asset)params.set('asset',currentMode.asset);
 showLoading(currentMode.contributor?'Loading portfolio…'
  :currentMode.asset?'Loading asset…':'Loading results…');
 let r,d;
 try{r=await fetch('/api/search?'+params.toString());d=await r.json()}
 catch(e){$('grid').innerHTML='<div class="empty"><h3>Could not load</h3><p>Check your connection and press Search again.</p></div>';return}
 const secs=((performance.now()-t0)/1000).toFixed(2);
 if(r.status===429){
  $('count').textContent='';$('grid').innerHTML='<div class="empty"><h3>Daily search limit reached</h3></div>';
  const plan=myPlan();
  openModal('⏳','Daily search limit reached',
   (plan==='guest'?'Guests and Free accounts get 2 searches per day. Create a free account, or upgrade: Starter gives 20 searches per day and Pro is unlimited.'
    :plan==='starter'?'Starter plan gives 20 searches per day and you have used them all today. Upgrade to Pro for unlimited searches.'
    :'You have reached today\'s search limit. Upgrade for more searches.'),
   '','See Plans');
  return;
 }
 if(d.usage&&me){if(me.user){me.user.searches_used_today=d.usage.used;me.user.search_limit=d.usage.limit}
  else{me.guest.used=d.usage.used;me.guest.limit=d.usage.limit}}
 lastResults=d.results;page=d.page||page;hasNext=!!d.has_next;lastTotal=+d.total||0;
 selected.clear();
 $('toolbar').style.display=d.results.length?'flex':'none';
 $('tbSort').value=$('sort').value;$('tbType').value=type;
 updateToolbar();
 $('pager').style.display=(d.results.length||page>1)?'flex':'none';
 $('pageInfo').textContent='Page '+page;
 $('prevPage').disabled=page<=1;
 $('nextPage').disabled=!hasNext;
 const b=$('badge');
 if(d.source==='live'){b.style.display='none';}
 else{b.style.display='inline-block';b.textContent=d.error?d.error:'Sample data — live data coming soon';b.classList.remove('live');}
 $('count').innerHTML=(lastTotal&&lastTotal>d.results.length
   ?'Total '+fmt(lastTotal)+' results · '+fmt(d.results.length)+' shown'
   :fmt(d.results.length)+' shown')+' · Page '+page+' in <b>'+secs+'s</b>';
 // The 4 stat boxes belong to Search/Trending only — never Portfolio
 // (tracked-profile and image-search results show without them).
 $('stats').style.display=currentSection==='portfolio'?'none':'grid';
 const top=d.results.length?Math.max(...d.results.map(a=>+a.downloads||0)):0;
 const avg=d.results.length?Math.round(d.results.reduce((s,a)=>s+ +a.per_month,0)/d.results.length):0;
 $('sTotal').textContent=fmt(lastTotal&&lastTotal>d.results.length?lastTotal:d.results.length);
 $('sTop').textContent=fmt(top);
 $('sAvg').textContent=fmt(avg);
 $('sComp').textContent=(lastTotal?lastTotal>50000?'High':lastTotal>5000?'Medium':'Low':d.results.length>12?'High':d.results.length>5?'Medium':'Low');
 updateProfileHead(currentMode.contributor||'');
 renderCards();
 if(currentMode.asset&&d.results.length){
  if(d.source==='live')saveTracked(currentMode.asset,
   {name:d.results[0].title||undefined,total:+d.results[0].downloads||0},'asset');
  openLightbox(0);
 }
}
function renderCards(){
 $('grid').innerHTML=lastResults.length?lastResults.map((a,i)=>{
  const on=isSaved(a);
  const thumb=a.thumbnailUrl||a.thumbnail||'';
  const isVid=a.type==='video'||/\.(mp4|webm|mov|m4v)(\?|#|$)/i.test(a.previewUrl||thumb);
  const rawVid=a.previewUrl||(isVid&&/\.(mp4|webm|mov|m4v)(\?|#|$)/i.test(thumb)?thumb:'');
  let vidSrc=rawVid;
  try{if(rawVid&&new URL(rawVid).hostname==='stock.adobe.com')vidSrc='/api/preview?u='+encodeURIComponent(rawVid)}catch(e){}
  const poster=thumb&&thumb!==rawVid?thumb:'';
  let media;
  if(vidSrc){
   media='<video class="preview" muted loop playsinline preload="metadata" data-lightbox="'+i+'" title="Click to enlarge" style="cursor:zoom-in" src="'+esc(vidSrc)+'"'+(poster?' poster="'+esc(poster)+'"':'')+'></video>'+
    '<button type="button" class="playbtn" aria-label="Play preview">▶</button>';
  }else{
   const still=poster?'<img src="'+esc(poster)+'" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.outerHTML=\'<span style=&quot;font-size:64px;cursor:zoom-in&quot; data-lightbox=&quot;'+i+'&quot;>'+(ICONS[a.icon]||'🪪')+'</span>\'" data-lightbox="'+i+'" title="Click to enlarge">'
    :'<span style="font-size:64px;cursor:zoom-in" data-lightbox="'+i+'" title="Click to enlarge">'+(ICONS[a.icon]||'🪪')+'</span>';
   media=still+(isVid?'<button type="button" class="playbtn" data-lightbox="'+i+'" aria-label="Play video preview">▶</button>':'');
  }
  const title='<button type="button" data-lightbox="'+i+'" title="Click to enlarge">'+esc(a.title)+'</button>';
  const kws=kwList(a);
  const score=perfScore(a);
  const up=new Date(a.uploaded);
  let ago='';
  if(!isNaN(up)){const days=Math.floor((Date.now()-up.getTime())/86400000);
   if(days<0)ago='';else if(days===0)ago=' (today)';
   else if(days<30)ago=' ('+days+(days===1?' day':' days')+' ago)';
   else if(days<365){const m=Math.max(1,Math.round(days/30.44));ago=' ('+m+(m===1?' month':' months')+' ago)'}
   else{const y=Math.round(days/365.25*10)/10;ago=' ('+y+(y===1?' year':' years')+' ago)'}}
  const dateTxt=String(a.uploaded||'').replace(/^0/,'');
  const contribInner='<span class="person">👤</span><span class="cname">'+esc(a.contributor)+'</span>'+
   (a.country?'<span class="country">'+esc(a.country)+'</span>':'')+'<span class="arrow">›</span>';
  const contribBar='<div class="contribbar">'+
   (a.contributor_id?'<a class="cmain" href="/?contributor='+encodeURIComponent(a.contributor_id)+'" target="_blank" rel="noopener" title="Track this contributor">'+contribInner+'</a>'
    :'<span class="cmain">'+contribInner+'</span>')+
   (a.contributor_url?'<a class="cext" href="'+esc(a.contributor_url)+'" target="_blank" rel="noopener" title="Adobe profile" aria-label="Adobe profile">↗</a>':'')+'</div>';
  const kwChips=kws.map((k,ki)=>'<span class="kwchip'+(ki>=5?' extra':'')+'" title="'+esc(k)+'">'+esc(k)+'</span>').join('');
  const thumbBtns='<div class="thumbbtns">'+
   '<button type="button" class="iconbtn" data-expand="'+i+'" title="Expand" aria-label="Expand">⛶</button>'+
   '<button type="button" class="iconbtn" data-i="'+i+'" data-copy="title" title="Copy title" aria-label="Copy title">⧉</button>'+
   (a.url?'<a class="iconbtn" href="'+esc(a.url)+'" target="_blank" rel="noopener" title="View on Adobe" aria-label="View on Adobe">↗</a>':'')+'</div>';
  return '<article class="card"><div class="thumb">'+media+
   '<input type="checkbox" class="selcheck" data-sel="'+i+'" aria-label="Select asset">'+
   (a.ai?'<span class="ai">● AI</span>':'')+
   '<button type="button" class="heart'+(on?' on':'')+'" data-i="'+i+'" title="Save">'+(on?'♥':'♡')+'</button>'+thumbBtns+'</div>'+
   '<div class="body">'+
   '<div class="titlebox"><h3>'+title+'</h3><span class="titleacts">'+
   '<button type="button" class="titleall">All</button>'+
   '<button type="button" class="copyicon" data-i="'+i+'" data-copy="title" title="Copy title" aria-label="Copy title">⧉</button></span></div>'+
   '<div class="statboxes">'+
   '<div class="dlbox"><small>DOWNLOADS</small><span class="sicon">⬇</span><div class="big">'+fmt(a.downloads)+'</div></div>'+
   '<div class="perfbox'+perfClass(score)+'"><small>PERFORMANCE</small><span class="sicon">⚡</span><div class="big">'+score+'/100 <span>~'+fmt(a.per_month)+'D/M</span></div></div></div>'+
   '<div class="chiprow">'+(a.category?'<span class="mchip" title="'+esc(a.category)+'">'+esc(a.category)+'</span>':'')+
   '<span class="mchip typechip">'+esc(a.type)+'</span>'+
   '<span class="mchip datechip">📅 '+esc(dateTxt)+esc(ago)+'</span></div>'+
   contribBar+
   '<div class="kwbox"><div class="kwhead"><span>🏷</span> KEYWORDS <span class="kwcount">'+kws.length+'</span>'+
   (kws.length>5?'<button type="button" class="allbtn">All</button>':'<span style="margin-left:auto"></span>')+
   '<button type="button" class="copyicon" data-i="'+i+'" data-copy="keywords" title="Copy keywords" aria-label="Copy keywords">⧉</button></div>'+
   (kws.length?'<div class="kwchips">'+kwChips+'</div>':'')+'</div>'+
   '</div></article>';
 }).join('')
 :(currentMode.asset
   ?'<div class="empty"><h3>এই ID-র ছবি পাওয়া যায়নি</h3><p>Asset ID '+esc(currentMode.asset)+' — ID ঠিক আছে কিনা দেখুন, অথবা Adobe asset link paste করুন। আবার Search চাপুন।</p></div>'
   :(currentMode.contributor
   ?'<div class="empty"><h3>এই contributor-এর ছবি পাওয়া যায়নি</h3><p>Contributor ID '+esc(currentMode.contributor)+' — এটা যদি <b>ছবির ID</b> হয়, তাহলে Search by Image box-এ দিয়ে <b>🎯 Track</b> চাপুন।</p></div>'
   :'<div class="empty"><h3>কিছু পাওয়া যায়নি</h3><p>এই keyword-এ '+(type!=='all'?esc(type)+' ':'')+'data নেই। বানান ঠিক করে আবার Search চাপুন, বা Content Type বদলে দেখুন।</p></div>'));
 bindVideos();
}
function bindVideos(){
 document.querySelectorAll('#grid .thumb video.preview').forEach(v=>{
  const box=v.closest('.thumb');
  const play=()=>{document.querySelectorAll('#grid video.preview').forEach(o=>{if(o!==v){o.pause();o.closest('.thumb').classList.remove('playing')}});
   v.play().then(()=>box.classList.add('playing')).catch(()=>{})};
  const pause=()=>{v.pause();box.classList.remove('playing')};
  box.addEventListener('mouseenter',play);
  box.addEventListener('mouseleave',pause);
  const toggle=e=>{e.preventDefault();e.stopPropagation();v.paused?play():pause()};
  const btn=box.querySelector('button.playbtn[data-lightbox]')?null:box.querySelector('button.playbtn');
  if(btn)btn.addEventListener('click',toggle);
 });
}
$('f').addEventListener('submit',e=>{e.preventDefault();run(true)});
$('prevPage').onclick=()=>{if(page>1){page--;run(false,true);$('grid').scrollIntoView({behavior:'smooth'})}};
$('nextPage').onclick=()=>{if(hasNext){page++;run(false,true);$('grid').scrollIntoView({behavior:'smooth'})}};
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
let authMode='signup';
function ownerRow(u){
 const acts=u.owner?'<span class="obadge">Owner · Unlimited</span>':
  '<div class="oacts">'+
  ['free','starter','pro'].map(pl=>'<button type="button" data-oact="set_plan" data-plan="'+pl+'" data-email="'+esc(u.email)+'">'+pl.charAt(0).toUpperCase()+pl.slice(1)+'</button>').join('')+
  (u.pending_plan?'<button type="button" class="approve" data-oact="approve_pending" data-email="'+esc(u.email)+'">✓ Approve '+esc(u.pending_plan)+'</button>':'')+
  (u.disabled?'<button type="button" data-oact="enable" data-email="'+esc(u.email)+'">Enable</button>'
             :'<button type="button" data-oact="disable" data-email="'+esc(u.email)+'">Disable</button>')+
  '</div>';
 return '<tr><td><b>'+esc(u.email)+'</b>'+(u.disabled?' <span class="obadge off">Disabled</span>':'')+'</td>'+
  '<td><span class="obadge">'+esc(u.plan)+'</span>'+(u.plan_expires?'<br><small>till '+esc(String(u.plan_expires).slice(0,10))+'</small>':'')+'</td>'+
  '<td>'+(u.pending_plan?'<span class="obadge pending">'+esc(u.pending_plan)+'</span>':'—')+'</td>'+
  '<td>'+fmt(u.searches_used_today)+'</td>'+
  '<td>'+esc(String(u.created_at||'—').slice(0,10))+'</td><td>'+acts+'</td></tr>';
}
async function openOwner(){
 $('ownerOverlay').classList.add('show');
 $('ownerBody').textContent='Loading…';
 try{
  const [r,vr]=await Promise.all([fetch('/api/owner/users'),
   fetch('/api/owner/visitors').catch(()=>null)]);
  const d=await r.json();
  if(!r.ok)throw new Error(d.error||'Could not load users');
  let vhtml='';
  try{if(vr&&vr.ok){const vd=await vr.json();
   vhtml='<div class="opending">👥 Visitors today: <b>'+fmt(vd.views_today)+
    '</b> (unique '+fmt(vd.unique_today)+') · Total: <b>'+fmt(vd.total_views)+'</b></div>';}}catch(e){}
  const c=d.counts||{};
  const pending=(d.users||[]).filter(u=>u.pending_plan);
  $('ownerBody').innerHTML=
   '<div class="ostats">'+
   '<div class="ostat"><small>Total users</small><b>'+fmt(d.total)+'</b></div>'+
   '<div class="ostat"><small>Free</small><b>'+fmt(c.free)+'</b></div>'+
   '<div class="ostat"><small>Starter</small><b>'+fmt(c.starter)+'</b></div>'+
   '<div class="ostat"><small>Pro</small><b>'+fmt(c.pro)+'</b></div>'+
   '<div class="ostat"><small>Pending payments</small><b>'+fmt(pending.length)+'</b></div>'+
   '<div class="ostat"><small>Disabled</small><b>'+fmt(c.disabled)+'</b></div></div>'+vhtml+
   (pending.length?'<div class="opending"><b>⏳ Pending payments:</b> '+
     pending.map(u=>esc(u.email)+' → <b style="text-transform:capitalize">'+esc(u.pending_plan)+'</b>').join(' · ')+
     '<br><small>Approve only after checking the bank/PayPal receipt.</small></div>':'')+
   '<div class="otablewrap"><table class="otable"><thead><tr><th>Email</th><th>Plan</th><th>Pending</th><th>Searches today</th><th>Created</th><th>Actions</th></tr></thead><tbody>'+
   (d.users||[]).map(ownerRow).join('')+'</tbody></table></div>'+
   '<p style="margin-top:12px"><small>Setting Starter/Pro gives 30 days. Free removes the paid plan.</small></p>';
 }catch(e){$('ownerBody').textContent=e.message}
}
$('ownerX').onclick=()=>$('ownerOverlay').classList.remove('show');
$('ownerOverlay').addEventListener('click',async e=>{
 if(e.target.id==='ownerOverlay'){e.target.classList.remove('show');return}
 const b=e.target.closest('[data-oact]');if(!b)return;
 b.disabled=true;
 try{
  const r=await fetch('/api/owner/update',{method:'POST',
   headers:{'Content-Type':'application/json'},
   body:JSON.stringify({email:b.dataset.email,action:b.dataset.oact,plan:b.dataset.plan||''})});
  const d=await r.json();
  if(!r.ok)throw new Error(d.error||'Update failed');
  showToast('Updated '+b.dataset.email);
  await openOwner();await fetchMe();
 }catch(err){showToast(err.message);b.disabled=false}
});
function avatarHtml(u,big){
 const initial=esc((u.name||u.email||'?').trim().charAt(0).toUpperCase()||'?');
 return '<span class="avatarbtn" '+(big?'':'role="button" tabindex="0" ')+
  'aria-label="Profile">'+(u.picture?
   '<img src="'+esc(u.picture)+'" alt="" referrerpolicy="no-referrer" '+
   'onerror="this.remove();this.parentNode.textContent=\''+initial+'\'">':initial)+'</span>';
}
function renderAuth(){
 const area=$('authArea');const u=me&&me.user;
 document.body.classList.toggle('guest',!u&&!window.__appForced);
 if(u){
  area.innerHTML='<span class="profilewrap">'+
   '<button class="avatarbtn" id="profileBtn" type="button" aria-haspopup="true" aria-expanded="false" title="'+esc(u.name||u.email)+'">'+
   (u.picture?'<img src="'+esc(u.picture)+'" alt="" referrerpolicy="no-referrer" onerror="this.remove()">':
    esc((u.name||u.email||'?').trim().charAt(0).toUpperCase()))+'</button>'+
   '<span class="profilemenu" id="profileMenu" role="menu">'+
    '<span class="profilehead2">'+avatarHtml(u,true)+
     '<span style="min-width:0"><span class="pname">'+esc(u.name||u.email.split('@')[0])+'</span><br>'+
     '<span class="pemail">'+esc(u.email)+'</span><br>'+
     '<span class="planchip">'+esc(u.plan)+(u.owner?' · Owner':'')+'</span></span></span>'+
    '<button class="pitem" id="menuDashBtn" type="button">📊 Dashboard</button>'+
    (u.owner?'<button class="pitem" id="menuOwnerBtn" type="button">👑 Owner Dashboard</button>':'')+
    '<button class="pitem" id="menuDarkBtn" type="button">'+darkLabel()+'</button>'+
    '<button class="pitem" id="logoutBtn" type="button">🚪 Logout</button>'+
   '</span></span>';
  const menu=$('profileMenu'),btn=$('profileBtn');
  btn.onclick=e=>{e.stopPropagation();const open=menu.classList.toggle('show');
   btn.setAttribute('aria-expanded',open?'true':'false')};
  menu.addEventListener('click',e=>e.stopPropagation());
  $('menuDashBtn').onclick=()=>{menu.classList.remove('show');openDashboard()};
  if(u.owner)$('menuOwnerBtn').onclick=()=>{menu.classList.remove('show');openOwner()};
  $('menuDarkBtn').onclick=()=>toggleDark();
  $('logoutBtn').onclick=async()=>{
   menu.classList.remove('show');
   try{await fetch('/api/logout',{method:'POST'})}catch(e){}
   if(window.google&&google.accounts&&google.accounts.id)google.accounts.id.disableAutoSelect();
   window.__appForced=false;
   resetSearchState();  // previous searches/results/recent are gone
   await fetchMe();window.scrollTo({top:0});
   openModal('👋','Logged out','You have been logged out.','','OK',()=>{});
  };
 }else{
  area.innerHTML=
   '<button class="btn" id="loginBtn" type="button">Login</button> '+
   '<button class="btn orange" id="signupBtn" type="button">Sign Up</button> '+
   '<button class="btn icon" id="darkBtn" type="button" title="Dark / Light mode">'+
   (document.body.classList.contains('dark')?'☀️':'🌙')+'</button>';
  $('loginBtn').onclick=()=>openAuth('login');
  $('signupBtn').onclick=()=>openAuth('signup');
  $('darkBtn').onclick=toggleDark;
  initGoogle();
 }
}
document.addEventListener('click',()=>{
 const m=$('profileMenu');if(m)m.classList.remove('show');
 const b=$('profileBtn');if(b)b.setAttribute('aria-expanded','false');
});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'){const m=$('profileMenu');if(m)m.classList.remove('show')}
});
async function fetchMe(){
 try{const r=await fetch('/api/me');me=await r.json()}catch(e){me={user:null,guest:{used:0,limit:2}}}
 renderAuth();return me;
}
function openAuth(mode){
 authMode=mode;$('authErr').textContent='';$('authErr').style.color='';
 const T={signup:['Create your account','Free account: 2 searches every day.','Sign Up'],
  login:['Welcome back','Log in to your Stock Tracker account.','Login'],
  forgot:['Forgot password?','Enter your account email — we will send a 6-digit code.','Send code'],
  reset:['Reset password','Enter the code from your email and choose a new password.','Set new password']}[mode];
 $('authTitle').textContent=T[0];$('authSub').textContent=T[1];$('authSubmit').textContent=T[2];
 $('authCodeWrap').style.display=mode==='reset'?'':'none';
 $('authCode').required=mode==='reset';if(mode!=='reset')$('authCode').value='';
 $('authPassWrap').style.display=mode==='forgot'?'none':'';
 $('authPass').required=mode!=='forgot';$('authPass').value='';
 $('authPassLabel').textContent=mode==='reset'?'New password':'Password';
 $('authPass').autocomplete=(mode==='signup'||mode==='reset')?'new-password':'current-password';
 $('authPass').type='password';$('passEye').textContent='👁️';
 $('passEye').setAttribute('aria-label','Show password');$('passEye').title='Show password';
 $('forgotRow').style.display=mode==='login'?'':'none';
 $('googleWrap').style.display=((mode==='login'||mode==='signup')&&ST_GOOGLE_ID)?'grid':'none';
 $('authSwitch').innerHTML=mode==='signup'
  ?'Already have an account? <button type="button">Login</button>'
  :mode==='login'?'New here? <button type="button">Sign Up free</button>'
  :'<button type="button">← Back to Login</button>';
 const sw=$('authSwitch').querySelector('button');
 if(sw)sw.onclick=()=>openAuth(mode==='signup'?'login':mode==='login'?'signup':'login');
 $('authOverlay').classList.add('show');
 setTimeout(()=>$(mode==='reset'?'authCode':'authEmail').focus(),50);
}
$('forgotBtn').onclick=()=>openAuth('forgot');
$('passEye').onclick=()=>{
 const p=$('authPass'),show=p.type==='password';
 p.type=show?'text':'password';
 $('passEye').textContent=show?'🙈':'👁️';
 $('passEye').setAttribute('aria-label',show?'Hide password':'Show password');
 $('passEye').title=show?'Hide password':'Show password';
 p.focus();
};
$('authX').onclick=()=>$('authOverlay').classList.remove('show');
$('authOverlay').addEventListener('click',e=>{if(e.target.id==='authOverlay')e.target.classList.remove('show')});
$('authForm').addEventListener('submit',async e=>{
 e.preventDefault();$('authErr').textContent='';$('authErr').style.color='';
 const btn=$('authSubmit');btn.disabled=true;
 const email=$('authEmail').value.trim();
 try{
  if(authMode==='forgot'){
   const r=await fetch('/api/password/forgot',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({email})});
   const d=await r.json();
   if(!r.ok){$('authErr').textContent=d.error||'Could not send the code. Try again.';return}
   openAuth('reset');
   $('authErr').style.color='#16a34a';$('authErr').textContent=d.message||'Code sent — check your email.';
   return;
  }
  if(authMode==='reset'){
   const r=await fetch('/api/password/reset',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({email,code:$('authCode').value.trim(),password:$('authPass').value})});
   const d=await r.json();
   if(!r.ok){$('authErr').textContent=d.error||'Could not reset password. Try again.';return}
   await afterAuth('Password changed');
   return;
  }
  const r=await fetch(authMode==='signup'?'/api/signup':'/api/login',{
   method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({email,password:$('authPass').value})});
  const d=await r.json();
  if(!r.ok){$('authErr').textContent=d.error||'Something went wrong. Try again.';return}
  await afterAuth(authMode==='signup'?'Account created':'Welcome back');
 }catch(err){$('authErr').textContent='Network error. Try again.'}
 finally{btn.disabled=false}
});
async function afterAuth(title){
 $('authOverlay').classList.remove('show');
 resetSearchState();  // login always lands on empty search
 await fetchMe();
 if(pendingPlanAfterAuth){const p=pendingPlanAfterAuth;pendingPlanAfterAuth=null;
  selectPlan(p);startCheckout(p);return}
 openModal('✅',title,'You are on the '+(me.user?me.user.plan:'free')+' plan.','',
  'Start searching',()=>window.scrollTo({top:0,behavior:'smooth'}));
}
async function handleGoogleCredential(resp){
 $('authErr').textContent='';
 try{
  const r=await fetch('/api/auth/google',{method:'POST',
   headers:{'Content-Type':'application/json'},
   body:JSON.stringify({credential:resp&&resp.credential})});
  const d=await r.json();
  if(!r.ok){const msg=d.error||'Google login failed. Try again.';
   if($('authOverlay').classList.contains('show'))$('authErr').textContent=msg;
   else openModal('⚠️','Google login failed',msg,'','OK',()=>{});
   return}
  await afterAuth(d.created?'Account created':'Welcome back');
 }catch(err){$('authErr').textContent='Network error. Try again.'}
}
let googleReady=false;
function initGoogle(){
 if(!ST_GOOGLE_ID){$('googleWrap').style.display='none';return}
 $('googleWrap').style.display='grid';
 if(!(window.google&&google.accounts&&google.accounts.id))return;
 if(!googleReady){
  google.accounts.id.initialize({client_id:ST_GOOGLE_ID,
   callback:handleGoogleCredential,auto_select:false});
  googleReady=true;
 }
 const opts={type:'standard',theme:'outline',size:'large',shape:'pill',
  text:'continue_with',logo_alignment:'left'};
 const mb=$('googleBtn');
 if(mb&&!mb.hasChildNodes())google.accounts.id.renderButton(mb,{...opts,width:320});
}
window.onGoogleLibraryLoad=initGoogle;
let googleTries=0;
const googleTimer=setInterval(()=>{initGoogle();
 if(googleReady||++googleTries>40||!ST_GOOGLE_ID)clearInterval(googleTimer)},250);
// Logo = refresh home: logged in, clear keyword/filters/results and
// show the empty Search home (write-a-keyword prompt, no feed).
// Logged out, keep the normal href="/" landing refresh.
$('logoLink').addEventListener('click',e=>{
 if(!me||!me.user)return;
 e.preventDefault();
 $('q').value='';$('portInput').value='';
 $('imgUrl').value='';$('imgKw').value='';$('imgFile').value='';showImgPreview('');
 $('sort').value='relevance';$('tbSort').value='relevance';
 type='all';$('ctype').value='all';$('tbType').value='all';
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x.dataset.t==='all'));
 ai='all';
 document.querySelectorAll('#aiRadios button').forEach(x=>x.classList.toggle('on',x.dataset.ai==='all'));
 currentMode={};page=1;hasNext=false;lastTotal=0;lastResults=[];searched=false;
 selected.clear();trendingLoaded=false;
 $('profileHead').classList.remove('show');$('profileHead').innerHTML='';
 $('savedPanel').classList.remove('show');
 $('lightbox').classList.remove('show');closeModal();
 history.replaceState(null,'','/');
 showSection('search');
 emptyState();
});
document.querySelectorAll('[data-lact]').forEach(b=>b.onclick=()=>{
 if(b.dataset.lact==='signup')openAuth('signup');
 else if(b.dataset.lact==='login')openAuth('login');
 else $('lfeatures').scrollIntoView({behavior:'smooth'});});
renderRecent();renderSaved();emptyState();renderTracked();
(async function(){
 const u=new URLSearchParams(location.search);
 const cid=extractContributorId(u.get('contributor')||'');
 const aid=extractAssetId(u.get('asset')||'');
 if(cid||aid)window.__appForced=true;
 await fetchMe();
 if(cid){showSection('portfolio');runProfile(cid,true)}
 else if(aid){$('q').value=aid;run(true,false,{asset:aid})}
 else emptyState();  // home/login: empty search only, no auto fetch
})();
</script></body></html>"""

def legal_page(title, sections):
    slug = "privacy" if title == "Privacy Policy" else "terms"
    body = "".join(f"<h2>{h}</h2><p>{p}</p>" for h, p in sections)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — Stock Tracker</title>
<meta name="description" content="{title} for Stock Tracker, the Adobe Stock download tracker for contributors.">
<meta name="robots" content="index,follow">
<link rel="canonical" href="https://stock-tracker-pqul.onrender.com/{slug}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Stock Tracker">
<meta property="og:url" content="https://stock-tracker-pqul.onrender.com/{slug}">
<meta property="og:title" content="{title} — Stock Tracker">
<meta property="og:description" content="{title} for Stock Tracker, the Adobe Stock download tracker for contributors.">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;background:#f4f6fb;color:#0b1e3a;line-height:1.65}}
header{{background:#071a3d;color:#fff;padding:16px 20px}}
header a{{color:#fff;text-decoration:none;font-weight:800;font-size:19px}}
header a span{{color:#ff5a00}}
main{{max-width:760px;margin:0 auto;padding:34px 20px 50px}}
h1{{font-size:31px;margin-bottom:6px}}
.updated{{color:#43597a;font-size:14px;margin-bottom:24px}}
h2{{font-size:19px;margin:24px 0 6px}}
p{{color:#24365a}}
a{{color:#ff5a00;font-weight:700}}
.back{{display:inline-block;margin-top:34px;background:#ff5a00;color:#fff;text-decoration:none;
padding:12px 24px;border-radius:999px;font-weight:700}}
footer{{text-align:center;color:#43597a;font-size:13px;padding:0 20px 30px}}
</style></head><body>
<header><a href="/">📈 Stock <span>Tracker</span></a></header>
<main><h1>{title}</h1><p class="updated">Last updated: 22 December 2026</p>
{body}
<a class="back" href="/">← Back to Stock Tracker</a></main>
<footer>Stock Tracker — built for stock contributors. ·
<a href="/privacy">Privacy Policy</a> · <a href="/terms">Terms of Service</a></footer>
</body></html>"""

STROKE_PAGE = r"""<!doctype html><html lang="bn"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stroke Vector — Image to Editable Stroke SVG</title>
<style>
body{font-family:system-ui,sans-serif;background:#f4f6fb;color:#0b1e3a;margin:0}
main{max-width:1100px;margin:0 auto;padding:20px 14px 40px}
a{color:#ff5a00;font-weight:700;text-decoration:none}
.drop{border:2px dashed #b9c8e2;border-radius:16px;background:#fff;padding:44px 16px;text-align:center;cursor:pointer}
.drop.over{border-color:#ff5a00}
.stage{background:#fff;border:1px solid #dbe3f0;border-radius:14px;padding:10px;min-height:160px;display:grid;place-items:center;margin-top:16px}
.stage img{max-width:100%;height:auto;max-height:420px}
button{background:#071a3d;color:#fff;border:0;border-radius:999px;padding:12px 22px;font-weight:700;cursor:pointer}
button:disabled{opacity:.45}
.note{color:#43597a;font-size:14px}
#cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px;margin-top:16px}
.card{background:#fff;border:1px solid #dbe3f0;border-radius:14px;padding:12px;position:relative;scroll-margin-top:12px}
.card h3{margin:0 0 8px;font-size:16px}
.card .view{min-height:180px;display:grid;place-items:center}
.card svg{max-width:100%;height:auto;max-height:300px}
.card button{padding:9px 16px;margin-top:10px}
.pencil{position:absolute;width:38px;height:38px;display:none;pointer-events:none;z-index:5;filter:drop-shadow(1px 2px 2px rgba(0,0,0,.35))}
.spin{width:44px;height:44px;border:5px solid #dbe3f0;border-top-color:#ff5a00;border-radius:50%;animation:sp .9s linear infinite;margin:0 auto 12px}
@keyframes sp{to{transform:rotate(360deg)}}
.waitbar{width:min(320px,80%);height:10px;background:#dbe3f0;border-radius:99px;overflow:hidden;margin:12px auto}
.waitbar i{display:block;height:100%;width:40%;background:#ff5a00;border-radius:99px;animation:wb 1.2s ease-in-out infinite alternate}
@keyframes wb{from{transform:translateX(-60%)}to{transform:translateX(210%)}}
#progwrap{height:10px;background:#dbe3f0;border-radius:99px;overflow:hidden;margin-top:12px;display:none}
#prog{height:100%;width:0;background:#ff5a00;border-radius:99px;transition:width .15s}
</style></head><body><main>
<p><a href="/">← Stock Tracker</a></p>
<h1>Stroke Vector</h1>
<p class="note">একটা artboard-এ অনেক design থাকলেও দিন — tool প্রতিটা design আলাদা করে, trace না করে basic shape দিয়ে পরিষ্কার করে নতুন করে বানাবে। পাতলা লাইন editable stroke (Illustrator-এ width/রঙ বদলানো যাবে), মোটা filled অংশ exact fill।</p>
<div class="drop" id="drop"><b>ছবি বাছুন</b><br><span class="note">JPG, PNG বা WebP</span></div>
<input type="file" id="file" accept="image/*" hidden>
<div class="stage" id="origwrap" style="display:none"><img id="orig" alt=""></div>
<div id="wait"></div>
<div id="progwrap"><div id="prog"></div></div>
<p><button id="dlall" disabled>সবগুলো ZIP ডাউনলোড</button> <button id="replay" disabled style="background:#ff5a00;font-size:16px">▶ আবার দেখুন</button> <span class="note" id="msg"></span></p>
<div id="cards"></div>
<script>
const drop=document.getElementById('drop'),file=document.getElementById('file'),
cards=document.getElementById('cards'),dlall=document.getElementById('dlall'),
replay=document.getElementById('replay'),msg=document.getElementById('msg'),
progwrap=document.getElementById('progwrap'),prog=document.getElementById('prog'),
wait=document.getElementById('wait');
let designs=[],name='stroke-vector',finalMsg='',animToken=0,waitTimer=null;
const PENCIL='<svg viewBox="0 0 40 40"><polygon points="6,30 26,8 33,15 13,36" fill="#ffb400" stroke="#b97a00"/><polygon points="6,30 13,36 2,39" fill="#f2d5a0" stroke="#b97a00"/><polygon points="5,35 8,38 2,39" fill="#222"/><rect x="25" y="6" width="9" height="7" transform="rotate(45 29 10)" fill="#ff8fa3" stroke="#b97a00"/></svg>';
function showWait(){const t0=Date.now();
 wait.innerHTML='<div class="stage"><div style="text-align:center;padding:24px 8px"><div class="spin"></div><b style="font-size:18px">Design আলাদা করে বানানো হচ্ছে…</b><div class="waitbar"><i></i></div><span class="note" id="waitsec">0 সেকেন্ড — বড় ছবিতে ১-২ মিনিট লাগতে পারে, অপেক্ষা করুন</span></div></div>';
 msg.textContent='Python engine কাজ করছে…';progwrap.style.display='none';
 clearInterval(waitTimer);waitTimer=setInterval(()=>{const el=document.getElementById('waitsec');if(el)el.textContent=Math.round((Date.now()-t0)/1000)+' সেকেন্ড — বড় ছবিতে ১-২ মিনিট লাগতে পারে, অপেক্ষা করুন'},1000)}
function stopWait(){clearInterval(waitTimer);waitTimer=null;wait.innerHTML=''}
drop.onclick=()=>file.click();
['dragenter','dragover'].forEach(n=>drop.addEventListener(n,e=>{e.preventDefault();drop.classList.add('over')}));
['dragleave','drop'].forEach(n=>drop.addEventListener(n,e=>{e.preventDefault();drop.classList.remove('over')}));
drop.addEventListener('drop',e=>{const f=e.dataTransfer.files[0];if(f)load(f)});
file.onchange=()=>{if(file.files[0])load(file.files[0]);file.value=''};
function maskB64(mask){let s='';for(let i=0;i<mask.length;i+=8192)s+=String.fromCharCode.apply(null,mask.subarray(i,i+8192));return btoa(s)}
function saveBlob(blob,filename){const a=document.createElement('a');
 a.href=URL.createObjectURL(blob);a.download=filename;a.click();
 setTimeout(()=>URL.revokeObjectURL(a.href),4000)}
function svgBlob(svg){return new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n'+svg],{type:'image/svg+xml'})}
function renderCards(){
 cards.innerHTML='';
 designs.forEach((d,i)=>{
  const card=document.createElement('div');card.className='card';
  card.innerHTML='<h3>Design '+(i+1)+'</h3><div class="view">'+d.svg+'</div>'+
   '<div class="pencil">'+PENCIL+'</div>'+
   '<button>SVG ডাউনলোড</button> <span class="note">'+d.paths+'টা path</span>';
  card.querySelector('button').onclick=()=>saveBlob(svgBlob(d.svg),name+'-design-'+(i+1)+'.svg');
  cards.appendChild(card);
 });
}
function animateCard(card,token,dur){
 return new Promise(resolve=>{
  const paths=[...card.querySelectorAll('.view path')];
  const pencil=card.querySelector('.pencil');
  if(!paths.length||matchMedia('(prefers-reduced-motion: reduce)').matches){resolve();return}
  const items=paths.map(p=>{
   if(!('origStroke' in p.dataset)){p.dataset.origStroke=p.getAttribute('stroke')||'';p.dataset.origWidth=p.getAttribute('stroke-width')||''}
   p.style.strokeDasharray='';p.style.strokeDashoffset='';p.style.opacity='';
   const fill=p.getAttribute('fill'),isFill=!!fill&&fill!=='none';
   let len=0;try{len=p.getTotalLength()}catch(e){}
   return{p,isFill,len,origStroke:p.dataset.origStroke||null,origWidth:p.dataset.origWidth||null,done:false};
  });
  const strokes=items.filter(i=>!i.isFill),fills=items.filter(i=>i.isFill);
  const totalW=strokes.reduce((s,i)=>s+30+i.len,0)||1;let acc=0;
  for(const i of strokes){i.start=acc/totalW;i.end=(acc+30+i.len)/totalW;acc+=30+i.len;
   if(i.len>0){i.p.style.strokeDasharray=i.len;i.p.style.strokeDashoffset=i.len}else i.p.style.opacity=0}
  fills.forEach(i=>{i.p.style.opacity=0});
  const t0=performance.now();
  function frame(now){
   if(token!==animToken){pencil.style.display='none';resolve();return}
   const t=Math.min(1,(now-t0)/dur);let active=null,activeK=0;
   for(const i of strokes){
    if(t>=i.end){if(!i.done){i.done=true;i.p.style.strokeDashoffset=0;i.p.style.opacity='';
      if(i.origStroke)i.p.setAttribute('stroke',i.origStroke);else i.p.removeAttribute('stroke');
      if(i.origWidth)i.p.setAttribute('stroke-width',i.origWidth);else i.p.removeAttribute('stroke-width')}}
    else if(t>i.start){const k=(t-i.start)/(i.end-i.start);active=i;activeK=k;
     i.p.setAttribute('stroke','#ff5a00');i.p.setAttribute('stroke-width',Math.max(3,(parseFloat(i.origWidth)||2)*2.2));
     if(i.len>0)i.p.style.strokeDashoffset=i.len*(1-k);else i.p.style.opacity=k}
   }
   fills.forEach(i=>{i.p.style.opacity=t>=1?'':t});
   if(active&&active.len>0){try{const pt=active.p.getPointAtLength(active.len*activeK);
    const svgEl=card.querySelector('.view svg'),r=svgEl.getBoundingClientRect(),fr=card.getBoundingClientRect();
    const vb=svgEl.viewBox.baseVal,sc=r.width/Math.max(vb.width,1);
    pencil.style.display='block';
    pencil.style.left=(r.left-fr.left+pt.x*sc-2)+'px';
    pencil.style.top=(r.top-fr.top+pt.y*sc-37)+'px';
    pencil.style.transform='rotate(-8deg)'}catch(e){pencil.style.display='none'}}
   else pencil.style.display='none';
   if(t<1)requestAnimationFrame(frame);
   else{strokes.forEach(i=>{i.p.style.strokeDasharray='';i.p.style.strokeDashoffset='';i.p.style.opacity='';
     if(i.origWidth)i.p.setAttribute('stroke-width',i.origWidth);else i.p.removeAttribute('stroke-width')});
    pencil.style.display='none';resolve()}
  }
  requestAnimationFrame(frame);
 });
}
async function animateAll(){
 const token=++animToken;
 const list=[...cards.querySelectorAll('.card')];
 if(!list.length)return;
 progwrap.style.display='block';prog.style.width='0%';
 const per=Math.max(900,Math.min(5000,9000/Math.max(list.length,1)));
 for(let i=0;i<list.length;i++){
  if(token!==animToken)return;
  msg.textContent='আঁকা হচ্ছে… Design '+(i+1)+'/'+list.length;
  list[i].scrollIntoView({behavior:'smooth',block:'center'});
  await new Promise(r=>setTimeout(r,250));
  await animateCard(list[i],token,per);
  prog.style.width=Math.round((i+1)/list.length*100)+'%';
 }
 if(token===animToken){msg.textContent=finalMsg}
}
async function load(f){
 animToken++;replay.disabled=true;dlall.disabled=true;cards.innerHTML='';
 name=(f.name||'stroke-vector').replace(/\.[^.]*$/,'')||'stroke-vector';
 const url=URL.createObjectURL(f);
 document.getElementById('orig').src=url;
 document.getElementById('origwrap').style.display='grid';
 const img=new Image();await new Promise((res,rej)=>{img.onload=res;img.onerror=rej;img.src=url});
 const scale=Math.min(1,1600/Math.max(img.naturalWidth,img.naturalHeight));
 const w=Math.max(1,Math.round(img.naturalWidth*scale)),h=Math.max(1,Math.round(img.naturalHeight*scale));
 const c=document.createElement('canvas');c.width=w;c.height=h;
 const ctx=c.getContext('2d',{willReadFrequently:true});ctx.drawImage(img,0,0,w,h);
 const d=ctx.getImageData(0,0,w,h).data;
 const bytes=Math.ceil(w*h/8),dark=new Uint8Array(bytes),accent=new Uint8Array(bytes);
 let dr=0,dg=0,db=0,dn=0,ar=0,ag=0,ab=0,an=0;
 for(let i=0;i<w*h;i++){const r=d[i*4],g=d[i*4+1],b=d[i*4+2],a=d[i*4+3];
  if(a<40)continue;
  const lum=.299*r+.587*g+.114*b,sat=Math.max(r,g,b)-Math.min(r,g,b);
  const isAccent=sat>70&&lum>=90&&!(r>200&&g>200&&b>200);
  if(isAccent){accent[i>>3]|=1<<(i&7);ar+=r;ag+=g;ab+=b;an++}
  else if(lum<150){dark[i>>3]|=1<<(i&7);dr+=r;dg+=g;db+=b;dn++}}
 const hex=(r,g,b,n)=>n?'#'+[r/n,g/n,b/n].map(v=>Math.round(v).toString(16).padStart(2,'0')).join(''):'#0a1f44';
 showWait();
 try{
  const res=await fetch('/api/stroke',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({w,h,layers:[{mask:maskB64(dark),color:hex(dr,dg,db,dn)},{mask:maskB64(accent),color:hex(ar,ag,ab,an)}]})});
  const j=await res.json();if(!res.ok||!j.designs||!j.designs.length)throw new Error(j.error||'failed');
  stopWait();designs=j.designs;renderCards();
  dlall.disabled=false;replay.disabled=false;
  finalMsg=designs.length+'টা design আলাদা করে তৈরি — প্রতিটা আলাদা SVG ডাউনলোড করা যাবে।';
  msg.textContent='হয়ে গেছে — এখন pencil দিয়ে আঁকা দেখুন 👇';
  setTimeout(animateAll,500);
 }catch(e){stopWait();msg.textContent='বানানো গেল না — আরেকটা ছবি দিয়ে দেখুন।'}
}
replay.onclick=()=>animateAll();
// minimal stored-ZIP writer for download-all
const CRC=(()=>{const t=[];for(let n=0;n<256;n++){let c=n;for(let k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;t[n]=c>>>0}
 return b=>{let c=0xFFFFFFFF;for(let i=0;i<b.length;i++)c=t[(c^b[i])&255]^(c>>>8);return (c^0xFFFFFFFF)>>>0}})();
dlall.onclick=()=>{
 const enc=new TextEncoder(),chunks=[],central=[];let offset=0;
 designs.forEach((d,i)=>{
  const fn=enc.encode(name+'-design-'+(i+1)+'.svg');
  const data=enc.encode('<?xml version="1.0" encoding="UTF-8"?>\n'+d.svg);
  const crc=CRC(data);
  const head=new DataView(new ArrayBuffer(30));
  head.setUint32(0,0x04034b50,true);head.setUint16(4,20,true);
  head.setUint32(14,crc,true);head.setUint32(18,data.length,true);head.setUint32(22,data.length,true);
  head.setUint16(26,fn.length,true);
  chunks.push(new Uint8Array(head.buffer),fn,data);
  const cen=new DataView(new ArrayBuffer(46));
  cen.setUint32(0,0x02014b50,true);cen.setUint16(4,20,true);cen.setUint16(6,20,true);
  cen.setUint32(16,crc,true);cen.setUint32(20,data.length,true);cen.setUint32(24,data.length,true);
  cen.setUint16(28,fn.length,true);cen.setUint32(42,offset,true);
  central.push(new Uint8Array(cen.buffer),fn);
  offset+=30+fn.length+data.length;
 });
 let cenSize=0;central.forEach(c=>cenSize+=c.length);
 const end=new DataView(new ArrayBuffer(22));
 end.setUint32(0,0x06054b50,true);end.setUint16(8,designs.length,true);end.setUint16(10,designs.length,true);
 end.setUint32(12,cenSize,true);end.setUint32(16,offset,true);
 saveBlob(new Blob([...chunks,...central,new Uint8Array(end.buffer)],{type:'application/zip'}),name+'-designs.zip');
};
</script></main></body></html>
"""

PRIVACY = legal_page("Privacy Policy", [
    ("What we collect",
     "When you create an account we store your email address and a securely hashed password "
     "(we never store your plain password). If you use Login with Google, we receive your "
     "Google account email address from Google to create and sign in to your account."),
    ("Searches and saved items",
     "We keep a count of your daily searches to apply your plan limit, and your recent "
     "searches and saved items are stored in your own browser so you can find them again."),
    ("Payments",
     "Paid plans are confirmed manually. When you pay by UPI or PayPal, we only record "
     "which plan you selected and activate it after we confirm the payment was received. "
     "We never see or store your card, bank, or UPI PIN details."),
    ("What we do not do",
     "We do not sell your data. We do not share your email address with advertisers."),
    ("Contact",
     'Questions about your data, or want your account deleted? Email us at '
     '<a href="mailto:mdsalium82@gmail.com">mdsalium82@gmail.com</a> and we will help.'),
])

TERMS = legal_page("Terms of Service", [
    ("The service",
     "Stock Tracker is an analytics tool for stock contributors. It helps you research "
     "keywords, download counts, and niches so you can decide what to create and upload."),
    ("Data accuracy",
     "Download numbers and other figures come from third-party data sources and are "
     "provided for research only. Accuracy is not guaranteed, numbers can change or be "
     "delayed, and past downloads do not guarantee future sales. Always use your own "
     "judgement before investing time in a niche."),
    ("Plans",
     "Free (₹0): 2 searches per day. Starter: 20 searches per day — ₹199 per month or "
     "₹1,999 per year in India via UPI (PayPal $4 per month or $40 per year outside India). "
     "Pro: unlimited searches with extra features — ₹399 per month or ₹3,999 per year in "
     "India via UPI (PayPal $8 per month or $80 per year outside India). Paid plans run "
     "for the period shown at checkout and activate after payment confirmation."),
    ("Fair use",
     "Please do not abuse the service, try to bypass plan limits, scrape the site in "
     "bulk, or resell access to your account. We may suspend accounts that do."),
    ("Refunds",
     'If something goes wrong with a paid plan, contact us at '
     '<a href="mailto:mdsalium82@gmail.com">mdsalium82@gmail.com</a> within 7 days of '
     "payment and we will review your case for a refund or plan fix."),
    ("Contact",
     'For any question about these terms, email '
     '<a href="mailto:mdsalium82@gmail.com">mdsalium82@gmail.com</a>.'),
])

def render_page():
    live = bool(APIFY_TOKEN)
    return (PAGE
        .replace("__BADGE_STYLE__", ' style="display:none"' if live else "")
        .replace("__FOOTER_NOTE__",
                 "Live Adobe Stock data." if live else
                 "Download numbers shown are sample data until live data is connected.")
        .replace("__LIVE__", "true" if live else "false")
        .replace("__UPI_ID__", re.sub(r"[^A-Za-z0-9@._-]", "", UPI_ID))
        .replace("__GOOGLE_CLIENT_ID__",
                 re.sub(r"[^A-Za-z0-9._-]", "", GOOGLE_CLIENT_ID))
        .replace("__PRICING_CSS__", "" if SHOW_PRICING else
                 "html body main>#pricing,html body.guest main>#pricing,"
                 'html body .lnav a[href="#pricing"],html body #upgradeBtn'
                 "{display:none!important}"))

def _preview_allowed(url):
    """Only Adobe Stock watermarked-preview URLs may be proxied."""
    try:
        p = urlparse(url or "")
        return (p.scheme == "https" and p.hostname == "stock.adobe.com"
                and not p.username and not p.password
                and p.port in (None, 443)
                and p.path.startswith("/Rest/Libraries/"))
    except Exception:
        return False

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype, headers=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def _json(self, code, obj, headers=None):
        self._send(code, json.dumps(obj), "application/json", headers)

    def _cookie(self, name):
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == name:
                    return v
        return ""

    def _secure_suffix(self):
        return "; Secure" if (self.headers.get("X-Forwarded-Proto", "").lower() == "https"
                              or self.headers.get("Host", "").endswith("onrender.com")) else ""

    def _session_cookie(self, email):
        token = make_token({"email": email, "exp": time.time() + SESSION_DAYS * 86400})
        return ("Set-Cookie", f"st_session={token}; HttpOnly; Path=/; "
                              f"Max-Age={SESSION_DAYS * 86400}; SameSite=Lax{self._secure_suffix()}")

    def _count_homepage_visit(self):
        """Count GET / unless the signed session is the owner's (checked
        from the token only, no DB hit). Returns extra headers to send.
        Any counter failure is swallowed: the page must always load."""
        try:
            data = read_token(self._cookie("st_session")) or {}
            if str(data.get("email") or "").strip().lower() == OWNER_EMAIL:
                return []
            vid = self._cookie("st_vid")
            headers = []
            if not re.match(r"^[A-Za-z0-9_-]{16,64}$", vid or ""):
                vid = secrets.token_urlsafe(18)
                headers.append(("Set-Cookie",
                                f"st_vid={vid}; HttpOnly; Path=/; "
                                f"Max-Age={180 * 86400}; SameSite=Lax{self._secure_suffix()}"))
            record_visit(vid)
            return headers
        except Exception:
            return []

    def current_user(self):
        data = read_token(self._cookie("st_session"))
        if not data or not data.get("email"):
            return None
        try:
            user = user_get(data["email"])
        except Exception:
            user = None
        if user:
            return user
        if str(data["email"]).strip().lower() == OWNER_EMAIL:
            # Local users.json is wiped on Render redeploy; a valid signed
            # owner token still proves the login, so owner stays logged in.
            # (Other users need Supabase for durable accounts/plans.)
            return {"email": OWNER_EMAIL, "plan": "pro", "name": "MD SALIM",
                    "searches_date": _today(), "searches_count": 0}
        return None

    def guest_usage(self):
        data = read_token(self._cookie("st_guest")) or {}
        used = int(data.get("c") or 0) if data.get("d") == _today() else 0
        return used

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
        except Exception:
            return {}

    def do_GET(self):
        u = urlparse(self.path); qs = parse_qs(u.query)
        if u.path == "/":
            self._send(200, render_page(), "text/html; charset=utf-8",
                       self._count_homepage_visit()
                       + [("Cache-Control", "no-cache")])
        elif u.path == "/health":
            self._json(200, {"ok": True, "source": "live" if APIFY_TOKEN else "sample",
                             "accounts": "supabase" if (SUPABASE_URL and SUPABASE_SERVICE_KEY) else "local",
                             "google_login": bool(GOOGLE_CLIENT_ID),
                             "password_reset_email": _brevo_configured(),
                             "razorpay": razorpay_configured(),
                             "razorpay_webhook": bool(RAZORPAY_WEBHOOK_SECRET),
                             "auth_secret": AUTH_SECRET_SOURCE,
                             "visitors_store": visitors_store(),
                             "rapidapi": bool(RAPIDAPI_KEY),
                             "session_days": SESSION_DAYS})
        elif u.path == "/api/me":
            user = self.current_user()
            headers = [self._session_cookie(user["email"])] if user else []
            self._json(200, {"user": public_user(user),
                             "guest": {"used": self.guest_usage(), "limit": PLAN_LIMITS["guest"]},
                             "live": bool(APIFY_TOKEN)}, headers)
        elif u.path == "/api/owner/users":
            self._owner_users()
        elif u.path == "/api/owner/visitors":
            self._owner_visitors()
        elif u.path == "/api/search":
            self._search(qs)
        elif u.path == "/api/preview":
            self._preview(qs)
        elif u.path == "/stroke":
            self._send(200, STROKE_PAGE, "text/html; charset=utf-8")
        elif u.path == "/privacy":
            self._send(200, PRIVACY, "text/html; charset=utf-8")
        elif u.path == "/terms":
            self._send(200, TERMS, "text/html; charset=utf-8")
        elif u.path in ("/favicon.ico", "/favicon.png"):
            import base64 as _b64
            self._send(200, _b64.b64decode(FAVICON_PNG_B64), "image/png",
                       [("Cache-Control", "public, max-age=86400")])
        elif u.path == "/robots.txt":
            self._send(200, "User-agent: *\nAllow: /\nDisallow: /api/\n"
                            f"Sitemap: {SITE_URL}/sitemap.xml\n", "text/plain")
        elif u.path == "/sitemap.xml":
            urls = "".join(
                f"<url><loc>{SITE_URL}{path}</loc><lastmod>2026-12-24</lastmod>"
                f"<changefreq>{freq}</changefreq><priority>{prio}</priority></url>"
                for path, freq, prio in [("/", "weekly", "1.0"),
                                         ("/privacy", "monthly", "0.5"),
                                         ("/terms", "monthly", "0.5")])
            self._send(200, '<?xml version="1.0" encoding="UTF-8"?>\n'
                            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                            + urls + "</urlset>", "application/xml; charset=utf-8")
        else:
            self._send(404, "Not found", "text/plain")

    def _preview(self, qs):
        url = qs.get("u", [""])[0]
        if not _preview_allowed(url):
            return self._json(403, {"error": "Preview URL not allowed."})
        headers = {"User-Agent": "Mozilla/5.0 StockTracker",
                   "Accept": "video/*,*/*;q=0.8"}
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng
        req = urllib.request.Request(url, headers=headers)
        try:
            # urlopen follows redirects (Adobe sends previews to its CDN).
            with urllib.request.urlopen(req, timeout=30) as r:
                self.send_response(r.status)
                self.send_header("Content-Type",
                                 r.headers.get("Content-Type") or "video/mp4")
                for h in ("Content-Length", "Content-Range", "Cache-Control"):
                    if r.headers.get(h):
                        self.send_header(h, r.headers[h])
                self.send_header("Accept-Ranges",
                                 r.headers.get("Accept-Ranges") or "bytes")
                self.end_headers()
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except urllib.error.HTTPError as e:
            try:
                body = e.read()[:512]
            except Exception:
                body = b""
            self._send(e.code, body, "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._json(502, {"error": f"Preview fetch failed: {e}"})
            except Exception:
                pass

    def _search(self, qs):
        count = qs.get("count", ["1"])[0] != "0"
        contributor = extract_contributor_id(qs.get("contributor", [""])[0])
        asset = extract_asset_id(qs.get("asset", [""])[0])
        if asset:
            contributor = ""  # asset lookup wins over a stale contributor param
        if not qs.get("q", [""])[0].strip() and not contributor and not asset:
            count = False  # empty search: nothing fetched, no quota
        if asset or contributor:
            # Tracking a single image / contributor is the core tracker
            # feature, not a keyword search: never block it on the
            # daily search limit (owner hit 429 and saw nothing).
            count = False
        user = self.current_user()
        headers = []
        if user and is_disabled(user):
            return self._json(403, {"error": "This account has been disabled. Contact support."})
        if user:
            plan = effective_plan(user)
            used, limit = usage_of(user), PLAN_LIMITS[plan]
            if count and limit is not None and used >= limit:
                return self._json(429, {"error": "Daily search limit reached",
                                        "usage": {"used": used, "limit": limit, "plan": plan}})
            if count:
                used += 1
                try:
                    user_update(user["email"], {"searches_date": _today(),
                                                "searches_count": used})
                except Exception:
                    pass
        else:
            plan, limit = "guest", PLAN_LIMITS["guest"]
            used = self.guest_usage()
            if count and used >= limit:
                return self._json(429, {"error": "Daily search limit reached",
                                        "usage": {"used": used, "limit": limit, "plan": plan}})
            if count:
                used += 1
                token = make_token({"d": _today(), "c": used,
                                    "exp": time.time() + 2 * 86400})
                headers.append(("Set-Cookie", f"st_guest={token}; HttpOnly; Path=/; "
                                              f"Max-Age={2 * 86400}; SameSite=Lax"))
        try:
            page = int(qs.get("page", ["1"])[0])
        except (TypeError, ValueError):
            page = 1
        page = max(1, min(MAX_PAGE, page))
        results, source, err, total = search(
            qs.get("q", [""])[0], qs.get("type", ["all"])[0],
            qs.get("sort", ["relevance"])[0], qs.get("ai", ["all"])[0], page=page,
            contributor=contributor, asset=asset)
        page_results, has_next = _paginate(results, page)
        if asset:
            page_results, has_next = results[:1], False
        self._json(200, {"source": source, "error": err, "results": page_results,
                         "contributor": contributor, "asset": asset,
                         "page": page, "per_page": PER_PAGE, "has_next": has_next,
                         "total": total or None,
                         "feed": None,
                         "usage": {"used": used, "limit": limit, "plan": plan}}, headers)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/logout":
            return self._json(200, {"ok": True},
                              [("Set-Cookie", "st_session=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax")])
        if u.path == "/api/razorpay/webhook":
            # Signature is over the RAW body — read bytes, never re-serialise.
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(max(0, min(n, 1_000_000)))
            except Exception:
                raw = b""
            status, payload = razorpay_webhook(
                raw, self.headers.get("X-Razorpay-Signature"))
            return self._json(status, payload)
        body = self._read_json()
        if u.path == "/api/stroke":
            if trace_layers is None:
                return self._json(503, {"error": "stroke engine unavailable"})
            try:
                w = int(body.get("w") or 0); h = int(body.get("h") or 0)
                if not (0 < w <= 2000 and 0 < h <= 2000 and w * h <= 3000000):
                    return self._json(400, {"error": "bad size"})
                layers = []
                for lay in (body.get("layers") or [])[:4]:
                    color = str(lay.get("color") or "#0a1f44")
                    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                        color = "#0a1f44"
                    layers.append((mask_from_b64(str(lay.get("mask") or ""), w, h), color))
                designs, dropped = split_designs(w, h, layers)
                if not designs:
                    svg, n = trace_layers(w, h, layers)
                    designs = [{"x": 0, "y": 0, "w": w, "h": h,
                                "svg": svg, "paths": n}]
                return self._json(200, {
                    "designs": designs, "count": len(designs),
                    "dropped": dropped,
                    "svg": designs[0]["svg"],
                    "paths": sum(d["paths"] for d in designs)})
            except Exception:
                return self._json(400, {"error": "trace failed"})
        if u.path in ("/api/signup", "/api/login"):
            return self._auth(u.path, body)
        if u.path == "/api/auth/google":
            return self._auth_google(body)
        if u.path == "/api/password/forgot":
            status, payload = request_password_reset(body.get("email"))
            return self._json(status, payload)
        if u.path == "/api/password/reset":
            status, payload, user = reset_password_with_otp(
                body.get("email"), body.get("code"), body.get("password"))
            headers = [self._session_cookie(user["email"])] if user else []
            return self._json(status, payload, headers)
        if u.path == "/api/owner/update":
            return self._owner_update(body)
        if u.path == "/api/plan/select":
            return self._plan_select(body)
        if u.path in ("/api/razorpay/order", "/api/razorpay/verify"):
            user = self.current_user()
            if not user:
                return self._json(401, {"error": "Please sign up or log in first."})
            if is_disabled(user):
                return self._json(403, {"error": "This account has been disabled. Contact support."})
            if u.path == "/api/razorpay/order":
                status, payload = razorpay_create_order(
                    user, str(body.get("plan") or "").lower(),
                    str(body.get("billing") or "monthly"))
            else:
                status, payload = razorpay_verify_payment(
                    user, body.get("razorpay_order_id"),
                    body.get("razorpay_payment_id"),
                    body.get("razorpay_signature"))
            return self._json(status, payload)
        self._send(404, "Not found", "text/plain")

    def _require_owner(self):
        user = self.current_user()
        if not user or user.get("email", "").lower() != OWNER_EMAIL:
            self._json(403, {"error": "Owner access only."})
            return None
        return user

    def _owner_users(self):
        if not self._require_owner():
            return
        try:
            rows = users_list()
        except Exception as e:
            return self._json(500, {"error": f"Could not load users: {e}"})
        users, counts = [], {"free": 0, "starter": 0, "pro": 0, "disabled": 0}
        for u in rows:
            if not isinstance(u, dict) or not u.get("email"):
                continue
            plan = effective_plan(u)
            counts[plan] = counts.get(plan, 0) + 1
            if is_disabled(u):
                counts["disabled"] += 1
            users.append({"email": u["email"], "plan": plan,
                          "plan_expires": u.get("plan_expires"),
                          "pending_plan": u.get("pending_plan"),
                          "searches_used_today": usage_of(u),
                          "created_at": u.get("created_at"),
                          "disabled": is_disabled(u),
                          "owner": u["email"].lower() == OWNER_EMAIL})
        users.sort(key=lambda x: (not x["owner"], x["email"]))
        self._json(200, {"ok": True, "total": len(users), "counts": counts,
                         "pending": [x for x in users if x["pending_plan"]],
                         "users": users})

    def _owner_visitors(self):
        if not self._require_owner():
            return
        try:
            self._json(200, {"ok": True, **visitor_stats()})
        except Exception as e:
            self._json(500, {"error": f"Could not load visitors: {e}"})

    def _owner_update(self, body):
        if not self._require_owner():
            return
        email = str(body.get("email") or "").strip().lower()
        action = str(body.get("action") or "").strip()
        if not email or action not in ("set_plan", "approve_pending", "disable", "enable"):
            return self._json(400, {"error": "Unknown owner action."})
        if email == OWNER_EMAIL:
            return self._json(400, {"error": "Owner account is always Pro unlimited."})
        try:
            target = user_get(email)
        except Exception as e:
            return self._json(500, {"error": f"Account storage error: {e}"})
        if not target:
            return self._json(404, {"error": "User not found."})
        expires = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        if action == "set_plan":
            plan = str(body.get("plan") or "").lower()
            if plan not in ("free", "starter", "pro"):
                return self._json(400, {"error": "Unknown plan."})
            fields = {"plan": plan, "pending_plan": None,
                      "plan_expires": None if plan == "free" else expires}
        elif action == "approve_pending":
            plan = str(target.get("pending_plan") or "").lower()
            if plan not in ("starter", "pro"):
                return self._json(400, {"error": "No pending paid plan for this user."})
            fields = {"plan": plan, "pending_plan": None, "plan_expires": expires}
        elif action == "disable":
            fields = {"disabled": True}
        else:
            fields = {"disabled": False}
        try:
            updated = user_update(email, fields)
        except Exception as e:
            return self._json(500, {"error": f"Could not update user: {e}"})
        if not updated:
            return self._json(404, {"error": "User not found."})
        self._json(200, {"ok": True, "user": public_user(updated)})

    def _auth(self, path, body):
        email = str(body.get("email") or "").strip().lower()
        pw = str(body.get("password") or "")
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return self._json(400, {"error": "Enter a valid email address."})
        if len(pw) < 6:
            return self._json(400, {"error": "Password must be at least 6 characters."})
        try:
            existing = user_get(email)
        except Exception as e:
            return self._json(500, {"error": f"Account storage error: {e}"})
        if path == "/api/signup":
            if existing:
                return self._json(409, {"error": "Account already exists. Please log in."})
            user = {"email": email, "name": email.split("@")[0], "picture": "",
                    "password_hash": hash_password(pw),
                    "plan": "pro" if email == OWNER_EMAIL else "free",
                    "plan_expires": None, "pending_plan": None,
                    "searches_date": _today(), "searches_count": 0, "disabled": False,
                    "created_at": datetime.now(timezone.utc).isoformat()}
            try:
                user_create(user)
            except Exception as e:
                return self._json(500, {"error": f"Could not create account: {e}"})
            return self._json(200, {"ok": True, "user": public_user(user)},
                              [self._session_cookie(email)])
        # login
        if existing and not (existing.get("password_hash") or ""):
            return self._json(401, {"error": "This account uses Login with Google."})
        if not existing or not verify_password(pw, existing.get("password_hash") or ""):
            return self._json(401, {"error": "Wrong email or password."})
        if is_disabled(existing):
            return self._json(403, {"error": "This account has been disabled. Contact support."})
        if email == OWNER_EMAIL and effective_plan(existing) != "pro":
            existing = user_update(email, {"plan": "pro"}) or existing
        return self._json(200, {"ok": True, "user": public_user(existing)},
                          [self._session_cookie(email)])

    def _auth_google(self, body):
        if not GOOGLE_CLIENT_ID:
            return self._json(503, {"error": "Google login is not configured yet."})
        credential = body.get("credential")
        if not credential:
            return self._json(400, {"error": "Missing Google credential."})
        try:
            profile = verify_google_profile(credential)
            email = profile["email"]
        except ValueError:
            return self._json(401, {"error": "Google login could not be verified. Try again."})
        try:
            existing = user_get(email)
        except Exception as e:
            return self._json(500, {"error": f"Account storage error: {e}"})
        created = False
        if not existing:
            existing = {"email": email, "password_hash": "",
                        "name": profile.get("name") or email.split("@")[0],
                        "picture": profile.get("picture") or "",
                        "auth_provider": "google",
                        "plan": "pro" if email == OWNER_EMAIL else "free",
                        "plan_expires": None, "pending_plan": None,
                        "searches_date": _today(), "searches_count": 0, "disabled": False,
                        "created_at": datetime.now(timezone.utc).isoformat()}
            try:
                user_create(existing)
            except Exception as e:
                return self._json(500, {"error": f"Could not create account: {e}"})
            created = True
        elif is_disabled(existing):
            return self._json(403, {"error": "This account has been disabled. Contact support."})
        else:
            updates = {}
            if profile.get("name") and existing.get("name") != profile["name"]:
                updates["name"] = profile["name"]
            if profile.get("picture") and existing.get("picture") != profile["picture"]:
                updates["picture"] = profile["picture"]
            if email == OWNER_EMAIL and effective_plan(existing) != "pro":
                updates["plan"] = "pro"
            if updates:
                existing = user_update(email, updates) or {**existing, **updates}
        return self._json(200, {"ok": True, "created": created,
                                "user": public_user(existing)},
                          [self._session_cookie(email)])

    def _plan_select(self, body):
        user = self.current_user()
        if not user:
            return self._json(401, {"error": "Please sign up or log in first."})
        if is_disabled(user):
            return self._json(403, {"error": "This account has been disabled. Contact support."})
        plan = str(body.get("plan") or "").lower()
        billing = "annual" if str(body.get("billing") or "") == "annual" else "monthly"
        if plan not in ("free", "starter", "pro"):
            return self._json(400, {"error": "Unknown plan."})
        if plan == "free":
            if user["email"].lower() != OWNER_EMAIL:
                user = user_update(user["email"],
                                   {"plan": "free", "plan_expires": None,
                                    "pending_plan": None}) or user
            return self._json(200, {"ok": True, "activated": True,
                                    "user": public_user(user)})
        # Paid: record pending only — never auto-activate on click.
        user = user_update(user["email"], {"pending_plan": plan}) or user
        return self._json(200, {"ok": True, "activated": False,
                                "checkout": checkout_info(plan, billing, user["email"]),
                                "user": public_user(user)})

    def log_message(self, *a):
        pass

if __name__ == "__main__":
    print(f"Stock Tracker on port {PORT} (source: {'live Apify' if APIFY_TOKEN else 'sample data'})")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
