# Boxgram Login Bot

A Telegram shop/login companion built with aiogram 3.15. Owpengram remains responsible for account creation and OTP generation, validation, expiry and consumption. This bot is only a delivery client and shop interface.

## Current features

- Telegram self-contact binding (the user must share their own contact).
- Product catalogue and stock.
- Transactional balance debit on purchase.
- Telegram Stars (XTR) wallet top-ups with pre-checkout validation, payment-intent matching and duplicate-charge protection. Unmatched/duplicate successful payments are stored for admin reconciliation. Unmatched or duplicate successful-payment events are recorded for admin reconciliation.
- Append-only wallet ledger for admin credits and purchases.
- Purchase history and basic admin statistics.
- Per-unit digital inventory with atomic reservation and automatic delivery after purchase (`/addstock`).
- Idempotent admin refunds: restores the buyer's wallet atomically; already delivered credentials are permanently retired and never resold.
- Manual assignment of real, already-provisioned phone numbers.
- OTP webhook endpoint with timestamped HMAC verification, replay window and duplicate-delivery handling.

## Safety and deployment notes

- Never commit `.env` or send the bot token in chat.
- Set `ADMIN_IDS` to comma-separated numeric Telegram user IDs.
- Set a long random `TELESRV_OTP_WEBHOOK_SECRET` before enabling OTP delivery. If it is missing, the webhook fails closed with HTTP 503.
- Do not configure Owpengram to use this webhook until its exact O10 provider payload, signature construction and retry semantics have been verified against the checked-out O10 source. The example route and header names are not proof of compatibility.
- Only sell or assign real numbers that are legally provisioned and controlled by the operator. Do not invent random numbers or promise that they can receive Telegram SMS.
- Telegram Stars wallet top-ups are implemented; they credit the internal wallet only. External number-provider integration and automatic provider-side cancellation/refunds are not implemented; `/refund` only reverses an internal bot purchase and does not cancel an external phone-number provider order.

## Install

```bash
cd /opt/boxgram-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Create `/opt/boxgram-bot/.env` locally with:

```dotenv
BOT_TOKEN=
ADMIN_IDS=
DATABASE_PATH=/opt/boxgram-bot/data.sqlite3
TELESRV_OTP_WEBHOOK_SECRET=
WEBHOOK_HOST=127.0.0.1
WEBHOOK_PORT=2800
```

Restrict permissions: `chmod 600 /opt/boxgram-bot/.env`.

## User commands

- `/start` — register and show menu.
- `/topup AMOUNT` — create a Telegram Stars invoice and credit the internal wallet after confirmed payment.
- `/shop` — catalogue.
- `/buy ID` — purchase an in-stock item.
- `/history` — recent purchases.
- Share own contact with the menu button to bind a phone.

## Admin commands

- `/additem category|title|price|stock|description`
- `/credit TELEGRAM_ID AMOUNT`
- `/assign TELEGRAM_ID REAL_PHONE`
- `/addstock ITEM_ID|DELIVERY_DATA` — add one unique digital item to stock; it is delivered automatically to the next buyer.
- `/stock` — show item stock and digital-unit states (admin only).
- `/orders` — show the latest 20 orders (admin only).
- `/paymentissues` — list successful Stars payment events that need manual review.
- `/resolvepayment ID` — mark a reviewed event as closed; this does not credit a wallet.
- `/paymentissues` — list unmatched/duplicate successful Stars payments requiring manual review.
- `/resolvepayment ID` — close a reviewed payment event; this does not credit a wallet.
- `/refund ORDER_ID` — refund a paid order once; repeated requests do not credit the wallet again; delivered credentials are retired rather than returned to stock.
- `/stats`

## Database

SQLite uses WAL mode and explicit write transactions. Existing user balances are migrated into the wallet ledger on first startup. The bot is intentionally kept on SQLite for this initial deployment: 8 GB RAM does not itself justify adding Redis and PostgreSQL before the application needs them. The schema can be migrated later when there is a measured operational reason.

## Owpengram OTP integration

Not enabled by default. First inspect the exact O10 implementation of the phone-code delivery provider and verify its request body, headers, signature, retry behavior and response contract. Only then align this receiver and configure the Owpengram environment. Never forward OTP codes to a third party or to a phone/account that does not match the authenticated recipient.
