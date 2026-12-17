# API мини-аппа Altyn (результаты исследования, 13.12.2026)

Мини-апп `@Altyn_Wallet_bot` (main app) открывается по адресу
`https://lk.altyn.one/telegram/mini-app`. Это фронтенд на Next.js. Бэкенд —
`https://api.lk.altyn.one`, REST, JSON, `Authorization: Bearer <session>`. Клиент
шлёт заголовок `X-Brand-Slug: altyn`.

## Вход

1. Получить initData: `messages.RequestMainWebView(peer=bot, bot=bot, platform="android")`.
   initData лежит во фрагменте URL, в `tgWebAppData`.
2. `POST /auth/from-telegram/ {"init_data": "..."}` возвращает
   `{status:"authenticated", session:<uuid>, needs_pin, pin_enabled, needs_phone_verification, ...}`.
   `session` — это Bearer-токен.
3. `POST /auth/verify-pin/ {"pin_code":"NNNN"}` возвращает `{detail, need_change_pin}`.
   - `check-pin` на свежей сессии отвечает `403 need_verify_pin=true`: для разблокировки
     при входе нужен именно `verify-pin`.
   - `GET /auth/pin-status/` показывает `pin_verified`, `pin_recently_confirmed` и
     `pin_remaining_attempts`. **Перед любой попыткой ввода ПИНа смотреть
     `pin_remaining_attempts`.**
   - Верный ПИН иногда временно отклоняется (17.12.2026, около получаса, в самом приложении тоже).
     Поэтому сервис повторяет его через 5, 30 и 60 минут и останавливается, когда осталось 2 попытки.
   - Разблокировка гаснет после простоя: через 166 с ещё держалась, через 300 с уже просит ПИН.
     До отказа 17.12 витрины опрашивали мини-апп раз в 5 минут, то есть ПИН вводился ~12 раз в час.
4. Ошибки авторизации приходят как `{detail, need_verify_pin, session_is_closed}`. При
   `session_is_closed=true` нужен новый вход.

## Чтение

| Запрос | Что отдаёт |
|---|---|
| `GET /profile/me/` | ФИО, телефон аккаунта, `telegram_client` |
| `GET /account/` | `{results:[{account_number, currency, balance}]}`: рублёвый счёт и его баланс |
| `GET /transaction/?cursor=` | `{next, results:[...]}` по 20 штук. Поля: `token` (UUID), `amount`, `currency`, `created_at`, `status`, `type` (deposit / withdraw / transfer_out ...), `label`, `details`, `original_amount`, `original_currency`, `card_last4`, `mcc`, `mcc_description`, `method_key`, `fee`, `rate`, `receipt_url`, `created_by{name, code_name, base_url}` |
| `GET /transaction/{token}/` | детали операции |
| `GET /lk/transaction/{token}/receipt/` | квитанция (arraybuffer) |
| `GET /transaction/filters/methods/` | справочник `method_key` → название и группа |
| `GET /conditions/limits/?type=deposit\|withdraw\|payment` | лимиты |
| `GET /cards/` | карты: `id`, `last_4_digits`, `holder_name`, `effective_status`, `card_type`, `payment_system`, лимиты, Apple/Google Pay |
| `GET /lk/cards/requisites/` | личные данные владельца для выпуска карты: ФИО, паспорт, дата рождения, адрес, телефон. **Чувствительные данные.** |
| `GET /notification/`, `/notification/unread-count/` | уведомления |
| `GET /processing/?type=deposit\|withdraw` | способы пополнения и вывода (`id`, `name`, `code_name`, `base_url`) |
| `GET /processing/catalog/` | каталог оплат (игры, сервисы) |

## Реквизиты карты

1. `GET /lk/cards/{id}/iframe/` возвращает
   `{iframe_url:null, challenge:{type:"pin_verification", challenge_url:"/cards/verify-pin/"}}`.
2. `POST /lk/cards/verify-pin/ {"card_id":<id>, "pin_code":"NNNN"}` (ПИН приложения)
   возвращает `{iframe_url}` вида `https://cards-processing.altyn.in/cards/<token>/` (308 →
   нужно идти по редиректу).
3. Страница отрисована на сервере (Next RSC). В её данных есть `card_number`,
   `expiry_date`, `cvv`, `holder_name` и
   `billing_address{country, city, line, postal_code}`.

## Пополнение, вывод и переводы: движок processing

Каждый способ работает как отдельный сервис с пошаговыми формами в формате
react-jsonschema-form.

- `POST <start_url> {}` открывает форму и возвращает
  `{type:"form", data:{json_schema, ui_schema, submit:{url, autosubmit}}}`.
- `POST <submit.url> {поля}` отправляет шаг. **Именно здесь двигаются деньги.**

### Пополнение криптой (адрес и курс видны сразу в форме, отправлять ничего не надо)

- USDT: `POST /crypto-processing/api/altspot/{net}/deposit/start/`, где `net` — `ton`,
  `bsc`, `polygon`, `ethereum` или `arbitrum`. Без `{net}/` получится TRC20.
- USDC: `.../altspot/usdc-{net}/deposit/start/`.
- В форме: `address.default`, `rate.default` (например «81.52 ₽»),
  `blockchain_network.default` и `enum` (TRC20, TON, POLYGON, ETHEREUM, BEP20, ARBITRUM),
  `crypto_qr`.

### Остальные способы пополнения
Т-Банк (`altyn-processing/api/bank-requisites/tbank-transfer/deposit/start/`), СБП
(`mts-processing/api/sbp/deposit/start/`).

### Перевод на другой кошелёк Алтын
Проверено реальным переводом 13.12.2026. Три шага:
1. `POST /altyn-processing/api/transfer/start/ {}` возвращает форму «Перевод в Алтын»: поля
   `altyn_wallet` (счёт-источник, default `A-…`), `divider`, `phone` (format tel),
   `amount` (number, maximum = баланс).
2. `POST /altyn-processing/api/transfer/submit/ {phone, amount, altyn_wallet}` **деньги не
   двигает**. Ответ: форма «Подтверждение» (`ui:screen: confirm_card`), все поля с
   `default`: `phone` (форматированный), `name` (имя получателя, например «Иван И.»),
   `bank`, `amount_verbose`, `commission`, `summary` (итого), скрытые `token`,
   `commission_quote` (подписанная котировка комиссии) и `amount`. Если номер не в Алтыне,
   ответ будет другим (пока не видели).
3. `POST /altyn-processing/api/transfer/confirm/` со всеми `default` из шага 2 **переводит
   деньги**. Ответ: `{"type": "redirect", "data": {"url": "/status/<uuid>"}}`, а в истории
   появляется `transfer_out` с `method_key: altyn_wallet`.

### Вывод
`/processing/?type=withdraw`: USDT, USDC, СБП по номеру телефона, Т-Банк, карта РФ,
зарубежная карта, мобильная связь, Apple Gift Card, SEPA.
