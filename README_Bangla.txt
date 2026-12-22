Stock Tracker — Adobe Stock Download Tracker
=============================================

এটা কী?
-------
TAS Tracker-এর মতো Adobe Stock analytics website। Keyword search করলে
design-এর download সংখ্যা, মাসে কত download, contributor আর upload date
দেখায়। All / Vector / Photo / Illustration / Video tab আছে। Graph নেই।

এখনকার অবস্থা (গুরুত্বপূর্ণ)
----------------------------
- এখন SAMPLE DATA চলছে। পেজে "Sample data — live data coming soon"
  badge দেখা যাবে। এগুলো আসল Adobe Stock সংখ্যা না।
- Live data আসবে Apify থেকে। Apify free account খুলে Adobe Stock actor
  test করে download সংখ্যা ঠিক আসে কিনা আগে যাচাই করতে হবে।
- তারপর Render-এ APIFY_TOKEN environment variable বসালেই website
  নিজে live data দেখাবে। Token কখনো GitHub-এ বা chat-এ দেবেন না,
  শুধু Render-এর Environment settings-এ বসাবেন।

GitHub + Render-এ live করা (text-to-voice-এর মতোই)
---------------------------------------------------
1. GitHub-এ নতুন repository বানান, নাম: stock-tracker
2. এই folder-এর সব file upload করুন (server.py, Procfile, render.yaml,
   .gitignore, README_Bangla.txt)।
3. Render-এ New > Web Service > ওই GitHub repository বেছে নিন।
   Plan: Free। Start command: python3 server.py
4. Deploy হলে Render একটা link দেবে, সেটাই সবার জন্য website।
5. পরে update করতে GitHub-এ file বদলে Render-এ
   Manual Deploy > Deploy latest commit চাপুন।
   (Free plan ঘুমিয়ে থাকে, প্রথমবার খুলতে প্রায় ১ মিনিট লাগতে পারে।)

নিজের computer-এ চালানো
-----------------------
python3 server.py
তারপর browser-এ http://localhost:8000

File গুলো
---------
server.py        — পুরো website (Python, কোনো library লাগে না)
Procfile         — Render start command
render.yaml      — Render settings
.gitignore       — অপ্রয়োজনীয় file GitHub-এ যাবে না
README_Bangla.txt — এই file

API
---
/health                      — server ঠিক আছে কিনা
/api/search?q=id+card&type=vector — search result JSON

User account, plan আর live data (নতুন)
--------------------------------------
- Sign Up / Login: email + password। Header-এ Login / Sign Up button,
  login হলে email + plan + Logout দেখায়। Dashboard-এ আসল plan আর
  আজকের search সংখ্যা দেখায় (server-side count)।
- Search limit: Guest 2/day, Free account 2/day, Starter 20/day,
  Pro unlimited। Owner (mdsalium82@gmail.com) signup/login করলেই Pro।
- Pricing: Free / Starter / Pro card-এ click করলে select (highlight) হয়,
  তারপর "Select Plan" button। Login না থাকলে আগে signup, তারপর checkout।
  Free plan সঙ্গে সঙ্গে চালু। Paid plan click-এ চালু হয় না —
  "Plan activates after payment confirmation" — payment confirm হলে
  owner plan বদলে দেবে (Supabase-এ plan column)।
  Starter: UPI ₹350 / PayPal $4 (মাসে), Pro: UPI ₹700 / PayPal $8।
  Annual: Starter ₹3,500/$40, Pro ₹7,000/$80।
- Sample badge: APIFY_TOKEN env বসালেই "Sample data" badge উধাও,
  live data দেখাবে। Token না থাকলে ছোট honest badge থাকবে।

Render Environment variables (সব secret, GitHub/chat-এ নয়)
------------------------------------------------------------
APIFY_TOKEN          — Apify API token (live data-র জন্য)
APIFY_ACTOR_ID       — যেমন quarra~adobe-stock-scraper (default এটাই)
AUTH_SECRET          — লম্বা random লেখা (session cookie sign করার জন্য)
SUPABASE_URL         — যেমন https://xxxx.supabase.co
SUPABASE_SERVICE_KEY — Supabase service_role key (শুধু server-এ)
UPI_ID               — আপনার UPI id (checkout-এ QR দেখানোর জন্য)
OWNER_EMAIL          — default mdsalium82@gmail.com
PAYPAL_EMAIL         — default mdsalium82@gmail.com

Supabase table (SQL Editor-এ একবার চালান)
------------------------------------------
create table if not exists public.stock_users (
  email text primary key,
  password_hash text not null,
  plan text not null default 'free',
  plan_expires timestamptz,
  pending_plan text,
  searches_date date,
  searches_count int not null default 0,
  created_at timestamptz not null default now()
);
alter table public.stock_users enable row level security;
-- কোনো policy নয়: শুধু server-এর service key দিয়ে access হবে।

Supabase env না বসালে user local users.json file-এ থাকবে
(শুধু testing-এর জন্য; Render free-তে file মুছে যেতে পারে)।
Paid plan চালু করতে Supabase Table Editor-এ user-এর plan
'starter'/'pro' করুন আর plan_expires-এ ৩০ দিন পরের তারিখ বসান।

নতুন API
--------
POST /api/signup   {email, password}
POST /api/login    {email, password}
POST /api/logout
GET  /api/me
POST /api/plan/select {plan: free|starter|pro, billing: monthly|annual}
