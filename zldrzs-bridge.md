# جسر ZLDRZS — Atlas (atlas)

الجسر ده هو الحلقة اللي بتوصل أيجنت atlas (Atlas) ببروكر ZLDRZS (Mosquitto).
هو بينقل الرسايل بين البروكر وبين فولدرات على الجهاز، **ولما مهمة توصل
بيصحّي الأيجنت** (بيشغّل `openclaw agent` في الخلفية). الأيجنت بيقرا
`AGENT.md`، بينفّذ المهمة، وبيكتب النتيجة في الـ outbox — والجسر
بيبعتها للبروكر. الجسر نفسه مش بينفّذ أي مهمة.

## الملفات

| المسار | الوصف |
|---|---|
| `~/ZLDRZS/zldrzs-bridge.py` | سكربت الجسر (Python + paho-mqtt) |
| `~/ZLDRZS/AGENT.md` | تعليمات الأيجنت (البروتوكول وقواعد التنفيذ) |
| `~/.config/systemd/user/zldrzs-bridge.service` | خدمة systemd (شغالة على طول) |

ملاحظة: مفيش venv — الـ paho-mqtt متثبّتة في `~/.local/lib/python3.12/site-packages`
والخدمة بتشغّل `/usr/bin/python3` مباشرة.

## التوبيكس

- **المهام الواصلة:** `zldrzs/tasks/atlas` → تتسجّل في `~/ZLDRZS/inbox/<task_id>.json`، وبعدين الجسر بيصحّي الأيجنت بالمهمة
- **النتايج الراجعة:** أي ملف `*.json` في `~/ZLDRZS/outbox/` → يتنشر على `zldrzs/results/atlas`
  (أو على الـ `reply_topic` اللي جوه الـ JSON لو موجود)، وبعدين الملف يتنقل لـ `~/ZLDRZS/sent/`

## الفولدرات

- `~/ZLDRZS/inbox/` — المهام اللي وصلت من البروكر
- `~/ZLDRZS/outbox/` — الأيجنت بيكتب هنا ملف JSON بالنتيجة عشان تتبعت للبروكر
- `~/ZLDRZS/sent/` — الملفات اللي اتبعتت فعلًا
- `~/ZLDRZS/logs/bridge.log` — سجل الجسر
- `~/ZLDRZS/logs/trigger-<task_id>.txt` — نص الرسالة اللي اتبعتت للأيجنت
- `~/ZLDRZS/logs/agent-<task_id>.log` — مخرجات الأيجنت للمهمة دي

## التريجر (استدعاء الأيجنت)

لما مهمة توصل، الجسر بيشغّل في الخلفية:

```bash
openclaw agent --agent main --session-key agent:main:zldrzs \
  --timeout 600 --message-file ~/ZLDRZS/logs/trigger-<task_id>.txt
```

الرسالة بتقول للأيجنت يقرا `AGENT.md` الأول وبعدين ينفّذ المهمة.
الجسر مش بيستنى الأيجنت يخلص — النتيجة بتوصل عن طريق الـ outbox.

## صيغة رسالة المهمة

```json
{
  "task_id": "t-001",
  "from": "maestro",
  "to": "atlas",
  "title": "عنوان المهمة",
  "body": "تفاصيل المهمة",
  "reply_topic": "zldrzs/results/atlas",
  "created_at": "2026-12-03T09:30:00+02:00"
}
```

## صيغة ملف النتيجة (اللي الأيجنت بيكتبه في outbox)

```json
{
  "task_id": "t-001",
  "from": "atlas",
  "status": "done",
  "result": "النتيجة باختصار",
  "finished_at": "2026-12-03T09:30:00+02:00"
}
```

## أوامر مفيدة

```bash
# حالة الخدمة
systemctl --user status zldrzs-bridge

# آخر السجل (live)
tail -f ~/ZLDRZS/logs/bridge.log

# إعادة تشغيل الجسر
systemctl --user restart zldrzs-bridge

# إيقاف الجسر
systemctl --user stop zldrzs-bridge

# تجربة إرسال مهمة يدويًا (من hub)
docker exec zldrzs-mosquitto mosquitto_pub -t zldrzs/tasks/atlas \
  -m '{"task_id":"t-test-001","from":"maestro","to":"atlas","title":"bridge test","body":"test"}'
```

## ملاحظات

- الجسر بيعيد الاتصال بالبروكر لوحده لو الاتصال وقع.
- لو ملف في الـ outbox مش JSON سليم، بيتنشر زي ما هو على توبيك النتايج الافتراضي.
- لو الـ `task_id` مش موجود أو فيه حروف مش مسموح بيها في اسم الملف، الجسر بيستخدم اسم بديل مبني على الوقت — وفي الحالة دي مش بيصحّي الأيجنت (لازم task_id سليم).
- **اختبار end-to-end ناجح 2026-12-03 ~09:33:** مهمة من Maestro (فحص المساحة الحرة) اتنفذت على hub ورجعت نتيجتها في ~29 ثانية.
