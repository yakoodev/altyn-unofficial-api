import json

from app.cardpage import parse_card_page
from app.config import settings
from app.secretbox import seal, unseal


def _page(obj) -> str:
    payload = '5:["$","div",null,{"data":' + json.dumps(obj) + '}]\n'
    return "<html><script>self.__next_f.push([1," + json.dumps(payload) + "])</script></html>"


def test_card_page():
    html = _page({
        "card_number": "4111 1111 1111 1111", "expiry_date": "07/29", "cvv": "123",
        "holder_name": "IVAN PETROV",
        "billing_address": {"country": "SG", "city": "Singapore", "line": "Some Road 1", "postal_code": "123456"},
    })
    d = parse_card_page(html)
    assert d["pan"] == "4111111111111111"
    assert d["expiry"] == "07/29" and d["cvv"] == "123" and d["holder"] == "IVAN PETROV"
    assert d["address"] == {"country": "SG", "city": "Singapore", "addressLine": "Some Road 1", "postalCode": "123456"}


def test_secretbox_roundtrip():
    s = seal({"pin": "1234"})
    assert "1234" not in s
    assert unseal(s) == {"pin": "1234"}


def test_key_scopes():
    assert settings.keys == {"readkey": {"read"}, "cardkey": {"read", "card"}}
