from app.parse import parse_altyn_message, parse_kopecks


def test_kopecks():
    assert parse_kopecks("3 000.00") == 300000
    assert parse_kopecks("1 068,03") == 106803
    assert parse_kopecks("7 104") == 710400
    assert parse_kopecks("1.5") == 150
    assert parse_kopecks("abc") is None


def test_code():
    ev = parse_altyn_message("Ваш код подтверждения 3DS: 482913")
    assert ev.kind == "code" and ev.code == "482913"


def test_old_deposit():
    ev = parse_altyn_message("Поступление 3 000.00 ₽\nДоступно: 10 900.79 ₽")
    assert ev.kind == "deposit"
    assert ev.amount_kop == 300000 and ev.balance_kop == 1090079


def test_old_debit_with_details():
    ev = parse_altyn_message(
        "Платёж выполнен\nСписано 1 068.03 ₽\nКарта •••• 7951 · BOOTH · 1 200.00 JPY\nДоступно: 9 832.76 ₽"
    )
    assert ev.kind == "debit"
    assert ev.amount_kop == 106803 and ev.balance_kop == 983276
    assert ev.last4 == "7951" and ev.merchant == "BOOTH"
    assert ev.orig_amount == 1200.0 and ev.orig_currency == "JPY"


def test_new_signed_purchase():
    ev = parse_altyn_message(
        "−1 997,61 ₽ (29,55 SGD) · PAYPAL *235391J8BL\nПокупка · Долларовая ··7951 · Доступно 1 591 ₽"
    )
    assert ev.kind == "debit"
    assert ev.amount_kop == 199761 and ev.balance_kop == 159100
    assert ev.orig_amount == 29.55 and ev.orig_currency == "SGD"
    assert ev.merchant == "PAYPAL *235391J8BL" and ev.last4 == "7951"


def test_new_signed_withdrawal():
    ev = parse_altyn_message("−2 500 ₽ · Карта ··4931\nВывод на карту в Т-Банк · Доступно 7 104 ₽")
    assert ev.kind == "debit"
    assert ev.amount_kop == 250000 and ev.balance_kop == 710400
    assert ev.merchant == "Вывод на карту в Т-Банк"


def test_unknown():
    assert parse_altyn_message("Привет! У нас новая акция") is None


def test_reworded_code_still_caught():
    for text, code in [
        ("Код для оплаты в BOOTH: 731904. Никому его не сообщайте", "731904"),
        ("3DS-подтверждение покупки 1 200 JPY\n558201", "558201"),
        ("Your verification code is 4417", "4417"),
        ("Одноразовый пароль: 90817265", "90817265"),
    ]:
        ev = parse_altyn_message(text)
        assert ev and ev.kind == "code" and ev.code == code and ev.extra.get("loose"), text


def test_loose_code_ignores_card_mask_and_operations():
    assert parse_altyn_message("Подтвердите вход в приложение. Карта ··7951") is None
    ev = parse_altyn_message("−1 997,61 ₽ (29,55 SGD) · PAYPAL *235391J8BL\nПокупка · Долларовая ··7951 · Доступно 1 591 ₽")
    assert ev.kind == "debit"
    assert parse_altyn_message("Ваш код подтверждения 3DS: 482913").extra == {}


def test_declined_is_known_but_not_an_operation():
    for text in ("Не прошла: 932,16\xa0₽ (1\xa0700\xa0JPY) · BOOTH\nПлатёж не прошёл по техническим причинам. "
                 "Повторите позже · Долларовая ··7951",
                 "Не прошла: 98,47\xa0₽ (1,12\xa0$) · PAYPAL\nОперация по карте отклонена · Долларовая ··7951"):
        assert parse_altyn_message(text).kind == "declined"


def test_debit_without_balance_or_card():
    ev = parse_altyn_message("Списано 150.00 ₽")
    assert (ev.kind, ev.amount_kop, ev.balance_kop, ev.last4) == ("debit", 15000, None, None)
    ev = parse_altyn_message("−150 ₽\nКомиссия")
    assert (ev.kind, ev.amount_kop, ev.balance_kop, ev.merchant) == ("debit", 15000, None, "Комиссия")
