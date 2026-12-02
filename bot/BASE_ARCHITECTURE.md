# Boxgram bot foundation

## Upstream reference

The selected reference is [ilyarolf/AiogramShopBot](https://github.com/ilyarolf/AiogramShopBot), licensed under MIT. Its useful patterns are separated handlers, services, repositories, database models, admin flows, purchase history, wallet operations, and migrations. The upstream copyright/license notice is preserved in `UPSTREAM_LICENSES/AiogramShopBot-MIT.txt`.

The earlier candidate [odhasu/tgbot](https://github.com/odhasu/tgbot) is useful as a feature reference (wallet, order audit, admin statistics), but its repository currently has no LICENSE file. Do not copy its source code unless its author grants permission.

## Boxgram adaptation

Do not deploy the upstream shop unchanged. It is built around PostgreSQL, Redis, SQLAdmin, and a third-party crypto provider; those are unnecessary for the current small VPS and do not implement Boxgram number provisioning.

The current implementation now has transactional wallet debits, an append-only wallet ledger, basic order history and fail-closed timestamped HMAC validation for the OTP endpoint. The HTTP contract is still provisional and must not be enabled against O10 until source verification.

Keep the existing Boxgram-specific behavior:
- Telegram contact verification and phone-to-user mapping.
- The local OTP delivery HTTP endpoint, but enable it only after the Owpengram O10 payload/signature contract is verified.
- Admin-controlled assignment of real, provisioned phone numbers.
- Existing bot token and all secrets exclusively in the server-side environment file.

Adopt the upstream architecture incrementally:
- `handlers/`: Telegram commands and callback rendering only.
- `services/`: wallet, catalogue, order, and number-provisioning rules.
- `repositories/`: all database reads/writes.
- `models/`: users, wallet ledger, products/numbers, orders, OTP delivery records.
- SQLite initially, with transactional balance changes and an append-only wallet ledger. Do not introduce Redis/PostgreSQL until a measured need exists.

## First implementation stages

1. Split the current monolithic `bot.py` into modules without changing user-visible behavior.
2. Add safe wallet ledger entries and admin balance adjustments.
3. Add a catalogue for real numbers that have actually been provisioned and are available.
4. Add an order state machine: pending -> assigned -> active -> completed/cancelled; refund balance exactly once on cancellation.
5. Connect Owpengram OTP only after confirming the actual O10 delivery-provider implementation and payload.

## Explicit non-goals for this migration

- No random/fake phone numbers presented as usable Telegram numbers.
- No automatic OTP forwarding until server-side delivery format, authentication, retry, and duplicate handling are verified.
- No hardcoded payment-provider credentials or third-party supplier API.
- No replacement of the working Owpengram server or Android launcher.
