CloudStoringBot — Phase 1 (Revised)
===================================

এই ভার্সনে যা আছে
------------------
1. /start দিলে আপডেট করা Welcome Message দেখাবে।
2. নিচে Persistent Reply Keyboard থাকবে:
   My Links       | Many Files
   Clone Bots     | Help
   Default settings
3. শুধু Many Files চাপলে @StorageBotNews Channel membership চেক হবে।
4. Join না করলে Join Channel ও I've Joined বাটন দেখাবে।
5. I've Joined চাপলে আবার membership যাচাই হবে।
6. User Channel leave করার পর Many Files চাপলে আবার Join চাইবে।
7. Help-এ @ZinnBro দেখাবে।
8. Firebase সেটআপ থাকলে /start করা User-এর তথ্য users/USER_ID-তে সংরক্ষণ হবে।
9. Startup-এ Bot Channel access এবং নিজের admin status যাচাই করার চেষ্টা করবে।
10. Membership check ব্যর্থ হলে Bot ক্র্যাশ না করে কারণের ইঙ্গিত দেখাবে এবং Logs-এ পরিষ্কার error লিখবে।
11. HTTPX INFO logs বন্ধ, যাতে Telegram API request URL-এ Bot Token logs-এ প্রকাশ না পায়।

গুরুত্বপূর্ণ সীমাবদ্ধতা
----------------------
এটি এখনও প্রথম ধাপের ভিত্তি। File Telegram Storage Channel-এ save করা, link তৈরি,
My Links-এর পূর্ণ ফিচার, Clone Bots এবং বাস্তব Download/Share ফিচার এখনও যোগ করা হয়নি।
কেউ এখন ফাইল পাঠালে Bot স্পষ্ট করে জানাবে যে ফাইলটি save হয়নি।

Render Setup
------------
এই বর্তমান Free Web Service-এ Deploy করলে:
Runtime: Python 3
Build Command: pip install -r requirements.txt
Start Command: python bot.py

কোড Render-এর PORT environment variable পেলে 0.0.0.0-তে /health endpoint খুলবে,
যাতে Web Service port scan পাস করতে পারে। PORT Render নিজে সেট করে; আলাদা করে দিতে হবে না।
Paid Background Worker ব্যবহার করলে HTTP health endpoint প্রয়োজন নেই, PORT না থাকলে এটি চালু হবে না।

Render Environment Variables:
- PYTHON_VERSION = 3.11.9
- BOT_TOKEN = নতুন BotFather token
- CHANNEL_USERNAME = @StorageBotNews
- CHANNEL_URL = https://t.me/StorageBotNews
- ADMIN_USERNAME = @ZinnBro
- FIREBASE_DATABASE_URL = Firebase Realtime Database URL
- FIREBASE_SERVICE_ACCOUNT_JSON = Firebase service-account JSON-এর সম্পূর্ণ content
- LOG_LEVEL = INFO

Project root-এ .python-version ফাইলও আছে, যাতে Render Python 3.11.9 নির্বাচন করে।
Environment variable PYTHON_VERSION সেট করা থাকলে সেটিই অগ্রাধিকার পাবে।

Free Web Service নোট:
Render Free Web Service ১৫ মিনিট inbound HTTP traffic না পেলে sleep করতে পারে।
Telegram long polling নিজে inbound HTTP traffic নয়, তাই কিছু সময় নিষ্ক্রিয় থাকলে Bot-এ
cold start/delay হতে পারে। এটি Render Free plan-এর সীমাবদ্ধতা; health endpoint শুধু port
binding সমস্যাটি সমাধান করে, sleep হওয়া বন্ধ করে না। Always-on public bot-এর জন্য
continuous-running hosting প্রয়োজন।

Telegram Channel Setup
----------------------
@StorageBotNews Channel-এ @CloudStoringBot-কে Admin করো। Membership check অন্য User-এর
জন্য নির্ভরযোগ্যভাবে কাজ করার জন্য Telegram-এর নিয়ম অনুযায়ী Bot-কে Channel Admin হতে হবে।
Bot-কে Admin করার পর নতুন deploy-এর startup logs-এ দেখবে:
"Channel setup verified: bot is admin in @StorageBotNews."

যদি Channel setup incomplete বা Could not access channel দেখায়:
- CHANNEL_USERNAME ঠিক @StorageBotNews আছে কি না দেখো।
- Channel public এবং Bot-এর কাছে accessible কি না দেখো।
- Bot-কে Channel Admin করো।

Firebase
--------
Firebase Realtime Database-এ users/USER_ID path ব্যবহার হবে। Firebase credentials গোপন রাখবে।
Firebase credentials না থাকলেও Bot চালু হবে, কিন্তু User registration persistent হবে না।

Security
--------
- Bot Token কখনো Screenshot, GitHub বা Chat-এ প্রকাশ করবে না।
- Token প্রকাশ হয়ে গেলে BotFather-এর /revoke দিয়ে পুরোনো Token বাতিল করে নতুন Token Render-এ বসাবে।
- Firebase Service Account private key গোপন রাখবে।
- .env বা Service Account JSON GitHub-এ commit করবে না।
