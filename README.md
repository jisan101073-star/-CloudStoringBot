# CloudStoringBot — Batch-based Dual Channel Storage

এই Project-টি আগের `CloudStoringBot_Phase3_BotAPI.zip` পর্যালোচনা করে নতুন Batch-based নিয়ম অনুযায়ী সাজানো হয়েছে। এটি **শুধু Telegram Bot API** ব্যবহার করে; Personal Account, user session বা Session String ব্যবহার করে না।

## 1. বর্তমান আচরণ

### Many Files / Batch

1. User `📁 Many Files` চাপলে News Channel membership যাচাই হয়। অন্য Menu Option-এ এই Check হয় না।
2. Bot একটি নতুন Batch খোলে এবং একটি `Make my link` ও `Cancel` Button দেখায়।
3. Batch-এর প্রথম item গ্রহণ করার সময় Pair Reserve হয়। Pair Rotation: 1 → 2 → 3 → 4 → 5 → 1।
4. Batch-এর সব item একই Pair-এর A ও B Channel-এ যায়। যেমন Pair 1 হলে সব item শুধু A1 এবং B1-এ যাবে।
5. একই file-এর Telegram `file_unique_id` আগে পাওয়া থাকলে Duplicate Upload বাদ দেওয়া হয়। Telegram update পুনরায় এলে update ID দিয়েও duplicate আটকানো হয়।
6. একটি Batch-এ সর্বোচ্চ 200টি message/item। Text message-ও একটি item হিসেবে গণনা হয়। 200 হলে Batch স্বয়ংক্রিয়ভাবে বন্ধ হয়।
7. `Make my link` চাপলে Batch বন্ধ হয়। Batch-এর দুই Copy সফল হলে প্রত্যেক item-এর আলাদা Permanent Share Link সক্রিয় হয়। Link-এর ব্যবহারে কোনো count/expiry limit নেই; Owner Delete করলে Link invalid হয়।
8. Active Batch চলাকালে আবার `Many Files` চাপলে আগের Batch Finalize হয় এবং নতুন Batch শুরু হয়। আগের Batch-এর pending upload আগের Pair-এই Retry হয়।
9. `Cancel` বর্তমান Session-এ নতুন item নেওয়া বন্ধ করে, কিন্তু ইতিমধ্যে পাওয়া item মুছে ফেলে না; সেগুলো নিরাপদে Finalize/Retry করা হয়।

### Dual Storage

- প্রতিটি item-এর `copies.A` ও `copies.B` আলাদা Firebase record-এ Channel ID এবং Telegram Message ID রাখে।
- A/B দুই কপি একই Batch Pair-এ না গেলে Mapping Integrity Check item-টিকে Failed করে; অন্য Pair-এ পাঠায় না।
- একটি Copy সফল এবং অন্যটি ব্যর্থ হলে Status `partial`; সফল Copy রেখে শুধু অনুপস্থিত Copy-টি Retry করা হয়।
- Bot Restart হলে Firebase-এর `upload_queue` থেকে pending/partial item পুনরুদ্ধার হয়।
- `Make my link` করার আগে কোনো Link Active হয় না। Finalize হওয়ার পরও প্রতিটি item-এর দুই Copy সম্পন্ন না হলে তার Link Active হবে না।
- Retrieval-এ প্রথমে A, ব্যর্থ হলে একই Pair-এর B চেষ্টা হয়।
- Delete করলে Firebase-এ Link আগে invalid হয়; তারপর A ও B Delete হয়। কোনো দিক সাময়িকভাবে ব্যর্থ হলে `delete_queue`-তে রেখে Retry হয়।
- **গুরুত্বপূর্ণ Delete সীমা:** Telegram Bot API `deleteMessage` দিয়ে Storage Channel-এর Message পাঠানোর ৪৮ ঘণ্টার মধ্যে Delete করতে হয়। ৪৮ ঘণ্টা পেরিয়ে গেলে Bot Link invalid করতে পারবে, কিন্তু Telegram-এর Bot API দিয়ে পুরোনো Channel Copy মুছতে পারবে না। সেই Copy Channel থেকে Admin-কে হাতে Delete করতে হবে। এই ক্ষেত্রে Record `blocked` থাকবে; Bot সেটিকে Deleted বলে দাবি করবে না।

## 2. গুরুত্বপূর্ণ Telegram Bot API Verification সীমা

Telegram Bot API-তে কোনো Channel-এর নির্দিষ্ট `message_id` দিয়ে Message-এর সম্পূর্ণ কনটেন্ট পুনরায় পড়ার সাধারণ `getMessage` Method নেই। তাই এই Project-এ প্রতিটি Copy তখনই `verified` হয়, যখন Telegram-এর `copyMessage` সফলভাবে একটি `MessageId` ফেরত দেয় এবং সেটি Firebase-এ সংরক্ষিত হয়। এটি **Telegram API acknowledgement / ID verification**, সম্পূর্ণ Binary Read-back বা SHA-256 Integrity Proof নয়।

দুটি `copyMessage` সফল না হলে Link কখনো Active করা হয় না। বাস্তব Telegram Channel-এ Upload, Retrieval ও Delete Test Deploy করার পরে করতে হবে। এই ZIP-এ বাস্তব Bot Token বা Channel Access নেই, তাই Live Telegram Test করা হয়নি।

Telegram `copyMessage` সব ধরনের Message কপি করতে পারে না। Service Message, Paid Media, Giveaway-সম্পর্কিত Message এবং কিছু বিশেষ Message কপি করা যায় না; Quiz Poll-এর ক্ষেত্রেও Bot-এর কাছে প্রয়োজনীয় correct option IDs না থাকলে Copy ব্যর্থ হতে পারে। এই ধরনের unsupported item Link পাবে না; Upload Queue-তে retry/partial status থাকবে।

আরেকটি Telegram UX সীমা: কেউ Share Link খুললে Bot-এর Chat-এ Start করতে হবে। Telegram Bot কোনো নতুন User-কে তার প্রথম Start-এর আগে unsolicited Message পাঠাতে পারে না। Start করার পরই Bot File পাঠানোর চেষ্টা করবে।
আরেকটি গুরুত্বপূর্ণ সীমা হলো Telegram Bot API-এর `deleteMessage`: একটি Message কেবল পাঠানোর ৪৮ ঘণ্টার মধ্যে Delete করা যায়। তাই ৪৮ ঘণ্টার বেশি পুরোনো Storage Copy থাকলে Owner-এর Delete চাপার সঙ্গে সঙ্গে Share Link invalid হবে, কিন্তু ওই Channel Copy Bot API দিয়ে আর মুছতে পারবে না; Channel Admin-কে সেটি হাতে Delete করতে হবে। এ ধরনের Copy-কে `blocked` হিসেবে দেখানো হবে, `deleted` বলা হবে না।

## 3. Project Files

- `bot.py` — Start, Many Files Session, subscription, My Links, Admin Panel handlers
- `storage_manager.py` — Dual Channel copy, retrieval fallback, channel delete
- `firebase_manager.py` — Firebase data access, Batch, Pair Reservation, indexes, queues
- `link_manager.py` — unique deep link generation/validation
- `queue_manager.py` — durable upload/delete retry workers
- `admin_manager.py` — Admin-only channel setup/permission checks
- `config.py` — environment settings
- `health_server.py` — optional `/health` endpoint for Render Web Service
- `requirements.txt` — Python dependencies
- `.env.example` — Render Environment variable template
- `tests/test_core.py` — Firebase fake-DB and storage logic tests

## 4. Channel Setup

প্রথমে একই `@CloudStoringBot`-কে ১০টি Private Storage Channel-এ Admin করো। প্রতিটি Channel-এ:

- Post Messages
- Delete Messages

Permission থাকতে হবে। `@StorageBotNews`-এও Bot Admin থাকতে হবে যাতে membership check করা যায়।

তারপর Bot-এ Admin Telegram Account থেকে `/admin` পাঠাও:

1. `A1` Button চাপো।
2. A1 Channel-এর একটি Post Bot-এ Forward করো। Forward করা সম্ভব না হলে `-100...` Numeric Channel ID পাঠাও।
3. Bot Channel Type, Bot Admin Status, Post Messages ও Delete Messages Permission যাচাই করে Save করবে।
4. একইভাবে A2–A5 এবং B1–B5 configure করো।
5. `Check all 10 channels` চাপ দিয়ে সব Permission যাচাই করো।

প্রতিটি Slot-এ আলাদা Channel ID লাগবে। একই Channel দুই Slot-এ বসালে Firebase Configuration Reject করবে। Forward করার সময় যে Slot Button চাপবে, সেটি যেন ঠিক সেই Channel-এর হয়—Channel title ও ID দেখে নিশ্চিত হবে।

## 5. Firebase

আগের Firebase Project-এর একই Realtime Database URL ও Service Account JSON ব্যবহার করো। এই Bot-এর সব Read/Write `CloudStoringBot/` Root-এর ভেতরেই হয়; অন্য Bot-এর `users/`, root-level data বা অন্য namespace পরিবর্তন করা হয় না।

প্রধান Structure:

```text
CloudStoringBot/
  users/
  storage_pairs/
  settings/next_pair
  batches/
  user_batches/
  batch_items/
  files/
  links/
  user_files/
  dedupe/
  updates/
  upload_queue/
  delete_queue/
```

## 6. Render Deployment (Bangla)

### A. GitHub

1. ZIP Extract করে সব File একটি GitHub Repository-তে Upload করো।
2. Real `.env`, Bot Token বা Service Account Key কখনো GitHub-এ Upload করবে না।
3. Project-এ `.env.example` থাকবে; সেটি Real Secret File নয়।

### B. Render

একটি মাত্র Render Service/Worker চালাবে—একই Bot Token দিয়ে একাধিক polling instance একসঙ্গে চালাবে না।

**Build Command**

```bash
pip install -r requirements.txt
```

**Start Command**

```bash
python bot.py
```

**Python Version**

```text
3.11.9
```

### C. Render Environment Variables

নিচের Variables Render → Environment-এ বসাও:

| Variable | Value |
|---|---|
| `BOT_TOKEN` | BotFather token |
| `BOT_USERNAME` | `CloudStoringBot` (ঐচ্ছিক; Bot API-র username-ও ব্যবহার হবে) |
| `ADMIN_ID` | তোর Telegram numeric User ID |
| `ADMIN_USERNAME` | `@ZinnBro` |
| `CHANNEL_USERNAME` | `@StorageBotNews` |
| `CHANNEL_URL` | `https://t.me/StorageBotNews` |
| `FIREBASE_DATABASE_URL` | আগের Firebase RTDB URL |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | আগের Firebase Service Account JSON-এর সম্পূর্ণ content |
| `LOG_LEVEL` | `INFO` |

পুরোনো ZIP থেকে migration দরকার হলে `STORING_A1_ID` ... `STORING_B5_ID` Optional ENV Values দেওয়া যায়। এগুলো কেবল Firebase-এ Slot ফাঁকা থাকলে seed করবে; Admin Panel-এ আগে থেকে Save করা Channel ID overwrite করবে না। Admin Panel ব্যবহার করাই সহজ।

### D. Deploy-এর পর

1. Render Logs-এ `CloudStoringBot started` দেখো।
2. Admin Account থেকে `/admin` চালাও এবং ১০টি Channel Configure করো।
3. `Check all 10 channels` চালিয়ে সব ১০টি Slot-এর Permission OK দেখো।
4. News Channel-এ Bot Admin আছে কিনা নিশ্চিত করো।
5. User Account থেকে `Many Files` চাপো, News Channel Join Check সম্পন্ন করো, একটি ছোট Test File পাঠাও।
6. A ও B Channel-এ একই Pair নম্বরের পৃথক Message তৈরি হয়েছে কিনা দেখো।
7. `Make my link` চাপো; অন্য Telegram Account-এ Link খুলে Start করে Retrieval Test করো।
8. My Links থেকে Delete করে Link invalid ও দুই Channel-এর Copy মুছে গেছে কিনা যাচাই করো।

`PORT` Environment থাকলে Project `/health` এবং `/` endpoint চালু করে; Render Web Service-এ Health Check Path `/health` দিতে পারো। Background Worker-এ HTTP Health Check ব্যবহার করা হয় না; Logs/Status দিয়ে Process Monitor করতে হবে।

## 7. Local Tests

Python 3.11.9 ব্যবহার করে:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m py_compile *.py tests/*.py
python bot.py
```

Unit Tests Firebase-এর in-memory fake database ও fake Telegram Bot দিয়ে Pair Rotation, 30-item single-pair assignment, 200-item guard, duplicate detection, partial retry, B-side fallback, deletion mapping এবং Deep Link পরীক্ষা করে। এগুলো **Real Firebase বা Live Telegram Channel Test নয়**।

## 8. Operational Notes

- Retry Queue indefinite recovery-oriented; transient permission/network errors হলে partial item Link Active হয় না, missing side-এ retry চলবে।
- Bot process একসঙ্গে একটি upload worker ব্যবহার করে; এটি Pair consistency ও deterministic ordering-কে অগ্রাধিকার দেয়।
- Telegram, Firebase বা Render স্থায়ীভাবে unavailable হলে data availability নিশ্চয়তা দেওয়া যায় না। Telegram Storage Channel-কে একমাত্র permanent backup হিসেবে ধরে নেওয়া উচিত নয়।
- Telegram-এ Message ID পাওয়া মানে API Copy request accepted; এটি binary checksum validation নয়।
