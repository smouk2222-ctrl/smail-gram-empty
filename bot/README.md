# Boxgram Login Bot

Bot and Owpengram OTP webhook receiver. Owpengram remains responsible for generating, verifying, expiring and consuming OTP codes; this service only delivers them to the Telegram account bound to the matching phone number.

## Important
Random invented phone numbers cannot create working Owpengram accounts. Only real, provisioned numbers that you control can be assigned. The user must share their own contact with the bot and the OTP recipient must match it. This starter includes a SQLite product catalog, stock, manual balance credit, purchase history and admin commands. It does not yet integrate Telegram Stars checkout or Fragment collectible-number purchases.

## Install
Copy .env.example to /opt/boxgram-bot/.env, fill it locally, then install requirements and run bot.py. Never commit .env.
Set ADMIN_IDS to comma-separated numeric Telegram user IDs.

## Owpengram
Set in the Owpengram .env:
TELESRV_PHONE_CODE_DELIVERY_PROVIDER=webhook
TELESRV_OTP_WEBHOOK_URL=http://127.0.0.1:2800/v1/otp/deliveries
TELESRV_OTP_WEBHOOK_SECRET=the-same-long-random-secret
TELESRV_OTP_WEBHOOK_TIMEOUT=5s

Restart Owpengram after changing config. Both services must share the host network namespace for 127.0.0.1 to work.

## Commands
Users: /start, /shop, /buy ID, /history. Share contact with the keyboard button.
Admins: /additem category|title|price|stock|delivery, /credit TELEGRAM_ID AMOUNT, /assign TELEGRAM_ID REAL_PHONE.
