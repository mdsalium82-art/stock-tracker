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
