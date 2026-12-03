# ZLDRZS — نشر الـ MVP (Phase 1)

الهدف: بروكر Mosquitto شغال على hub، ورسالة رايحة جاية عليه.

## الخطوات (على hub)

```bash
cd ~/ZLDRZS          # أو مكان الفولدر النهائي
docker compose up -d
./test-roundtrip.sh  # لازم يطبع ROUNDTRIP OK
```

## التحقق

- `docker ps` → الحاوية `zldrzs-mosquitto` شغالة.
- `docker logs zldrzs-mosquitto` → مفيش errors.
- `test-roundtrip.sh` → ‏`ROUNDTRIP OK`.
- من جهاز تاني على نفس الشبكة: `mosquitto_sub -h <hub-ip> -t 'zldrzs/test'` يستقبل رسالة من `mosquitto_pub`.

## ملحوظات

- البروكر من غير auth في الـ MVP (الشبكة محلية / Tailscale بس). الـ auth هو السؤال المفتوح رقم 2 في PLAN.md — يتقرر قبل النشر.
- البورتات: 1883 للـ MQTT، 9001 للـ WebSockets (الداشبورد بعدين).
- الـ data والـ logs في `mosquitto/data` و `mosquitto/log` جنب الـ compose file.
