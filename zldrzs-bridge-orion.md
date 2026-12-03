# ZLDRZS Bridge — Orion (orion) — Windows

البريدج ده هو اللي بيربط أيجنت **orion (Orion)** بالبروكر بتاع ZLDRZS.
مكتوب بـ Node.js (مش Python) لأن Orion مفيهوش Python، بس فيه Node.js (عن طريق OpenClaw). نفس تصميم بريدج الـ Python بتاع STS و Nova و Lyra، بس متنقّل لـ Node.js.

## البروكر فين؟

البروكر (Mosquitto) شغال على **hub** مش على orion، على العنوان:
`192.168.1.100:1883` (شبكة Tailscale). البريدج هنا بيتصل بيه من بعيد.
لو hub وقع، البريدج بيفضل يحاول يتصل لوحده لحد ما يرجع.

## التوبيكات

- المهام: `zldrzs/tasks/orion` — البريدج مشترك فيها، وأي مهمة توصل بتتحفظ في `inbox/`
- النتايج: `zldrzs/results/orion` — البريدج بينشر فيها أي ملف يتحط في `outbox/`
- الحالة: `zldrzs/status/orion` — البريدج بينشر `online` لما يتصل و `offline` لما يقفل (retained)

## المجلدات (كلها تحت `C:\Users\user\ZLDRZS\`)

- `inbox/` — المهام اللي وصلت من البروكر (ملف JSON لكل مهمة)
- `outbox/` — النتايج اللي الأيجنت بيكتبها، البريدج بينشرها وبعدين بينقلها لـ `sent/`
- `sent/` — النتايج اللي اتنشرت خلاص
- `logs/` — `bridge.log` (سجل البريدج) + `agent-<task_id>.log` (مخرجات استدعاء الأيجنت لكل مهمة) + `trigger-<task_id>.txt`

## إزاي الدورة بتشتغل؟

1. مهمة توصل على `zldrzs/tasks/orion`
2. البريدج يحفظها في `inbox/<task_id>.json`
3. البريدج يصحّي الأيجنت بأمر `openclaw agent` (جلسة `agent:main:zldrzs`) — الأيجنت يقرأ `AGENT.md`، ينفّذ، ويكتب النتيجة في `outbox/<task_id>.json`
4. البريدج ينشر النتيجة على `zldrzs/results/orion` وينقل الملف لـ `sent/`

## التركيب (على Orion، بعد ما يتبوّت على ويندوز)

1. حط الملفات دي في `C:\Users\user\ZLDRZS\`:
   - `zldrzs-bridge-orion.js` (البريدج)
   - `AGENT-orion.md` → سمّيه `AGENT.md` (ملف البروتوكول)
   - `zldrzs-bridge-orion.md` (الورقة دي)
2. ثبّت مكتبة MQTT (مرة واحدة):
   ```
   cd C:\Users\user\ZLDRZS
   npm install mqtt
   ```
3. اتأكد إن أمر `openclaw` شغال من الـ terminal (اكتب `openclaw --version`). لو مش لاقيه، حط المسار الكامل في متغير البيئة `ZLDRZS_OPENCLAW_BIN` (مثلًا `C:\Users\user\AppData\Roaming\npm\openclaw.cmd`).
4. شغّل البريدج:
   ```
   node zldrzs-bridge-orion.js
   ```
5. اتأكد من الداشبورد إن Orion بقى `online`، وبعدها جرّب مهمة: `@orion run hostname`.

## التشغيل التلقائي (اختياري)

عشان البريدج يشتغل لوحده لما الجهاز يفتح: اعمل ملف `start-zldrzs-bridge.bat` في نفس الفولدر فيه سطر واحد:
```
node C:\Users\user\ZLDRZS\zldrzs-bridge-orion.js
```
وحط اختصار ليه في مجلد الـ Startup (`Win+R` → `shell:startup`).

## إعدادات (متغيرات بيئة — اختياري)

- `ZLDRZS_BROKER_HOST` — افتراضي `192.168.1.100`
- `ZLDRZS_BROKER_PORT` — افتراضي `1883`
- `ZLDRZS_OPENCLAW_BIN` — افتراضي `openclaw` (بيتلاقى من الـ PATH)
- `ZLDRZS_OPENCLAW_AGENT` — افتراضي `main` (اسم الأيجنت في OpenClaw — لو اسم الأيجنت على Orion مختلف، غيّره هنا)

## ملحوظات

- البريدج اتجرّب (2026-12-03) باختبار offline: الـ syntax سليمة، والاتصال والاشتراك ونشر الحالة وحفظ المهام والـ outbox كلهم شغالين. الاتصال الحقيقي بالبروكر لسه محتاج يتجرّب على Orion نفسه بعد التركيب.
- ملحوظة `agy models`: زي Nova — لو أمر `agy models` بيقول "Please sign in" ده **مش مقياس صح** لحالة الأيجنت؛ المقياس الحقيقي هو هل المهام بتتنفذ ولا لأ. **ما حدش يعمل `agy acp --login` من نفسه — لازم المستخدم هو اللي يسجّل الدخول.**
- السجل: افتح `C:\Users\user\ZLDRZS\logs\bridge.log` لو حصل مشكلة.
