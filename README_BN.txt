CloudStoringBot — First Version
================================

এই ভার্সনে যা আছে
------------------
1. /start দিলে নির্ধারিত Welcome Message দেখাবে।
2. Reply Keyboard:
   My Links       | Many Files
   Clone Bots     | Help
   Default settings
3. শুধু Many Files চাপলে @StorageBotNews Channel membership চেক হবে।
4. Join না করলে Join Channel ও I've Joined বাটন দেখাবে।
5. I've Joined চাপলে আবার membership যাচাই হবে।
6. Help-এ @ZinnBro দেখাবে।
7. Firebase সেটআপ থাকলে /start করা User-এর তথ্য Realtime Database-এ users/USER_ID-তে সংরক্ষণ হবে।
8. My Links, Clone Bots, Default settings আপাতত placeholder; পরে একে একে ফিচার যোগ করা হবে।

গুরুত্বপূর্ণ সীমাবদ্ধতা
----------------------
এটি প্রথম ধাপের ভিত্তি। এখনো ফাইল Telegram Storage Channel-এ সেভ করা, লিংক তৈরি,
My Links-এর পূর্ণ ফিচার, Clone Bots এবং বাস্তব Download/Share ফিচার যোগ করা হয়নি।
কেউ এখন ফাইল পাঠালে Bot জানাবে যে ফাইলটি এখনো সেভ হয়নি।

লোকালি চালানো
--------------
1. Python 3.11.9 ব্যবহার করো।
2. pip install -r requirements.txt
3. .env.example কপি করে .env নাম দাও।
4. .env-এ BOT_TOKEN বসাও।
5. Firebase চালু করতে FIREBASE_DATABASE_URL এবং FIREBASE_SERVICE_ACCOUNT_JSON বসাও।
6. python bot.py

Render-এ চালানো
----------------
Render-এ Background Worker তৈরি করো (Web Service নয়)।
Build Command: pip install -r requirements.txt
Start Command: python bot.py
Environment Variables:
- PYTHON_VERSION = 3.11.9
- BOT_TOKEN = BotFather token
- CHANNEL_USERNAME = @StorageBotNews
- CHANNEL_URL = https://t.me/StorageBotNews
- ADMIN_USERNAME = @ZinnBro
- FIREBASE_DATABASE_URL = Firebase Realtime Database URL
- FIREBASE_SERVICE_ACCOUNT_JSON = Firebase service-account JSON-এর সম্পূর্ণ content

Telegram Channel সেটআপ
----------------------
@StorageBotNews Channel-এ @CloudStoringBot-কে Admin করো।
Bot Admin না হলে Telegram-এর getChatMember দিয়ে অন্য User-এর membership
নির্ভরযোগ্যভাবে যাচাই করা যায় না।

Firebase Database
-----------------
Realtime Database-এ users/USER_ID path ব্যবহার হবে। Firebase service-account key
গোপন রাখবে। GitHub-এ .env বা service-account JSON আপলোড করবে না।

নিরাপত্তা
---------
- Bot token বা Firebase private key কাউকে পাঠাবে না।
- GitHub repository public হলে secret file কখনো commit করবে না।
- Firebase credentials না থাকলেও Bot চালু হবে, কিন্তু User registration স্থায়ীভাবে
  Firebase-এ save হবে না।
