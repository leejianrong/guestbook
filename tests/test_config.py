import pytest

from guestbook.clientip import resolve_client
from guestbook.config import Settings, parse_networks
from guestbook.service import client_key


def test_defaults_trust_and_enable_nothing():
    settings = Settings.from_env({})
    assert settings.trusted_proxies == ()
    assert settings.invite_code == settings.admin_secret == ""
    assert settings.host == "127.0.0.1"


@pytest.mark.parametrize("value", ["0.0.0.0/0", "::/0", "*", "nonsense"])
def test_trusting_everything_is_refused(value):
    with pytest.raises(ValueError):
        parse_networks(value)


def test_short_admin_secret_is_refused():
    with pytest.raises(ValueError):
        Settings.from_env({"ADMIN_SECRET": "short"})


def test_resolve_client():
    trusted = parse_networks("10.0.0.0/8")
    xff = [(b"x-forwarded-for", b"6.6.6.6, 198.51.100.1, 10.1.1.1")]
    assert resolve_client("10.0.0.1", xff, trusted) == "198.51.100.1"
    assert resolve_client("::ffff:10.0.0.1", xff, trusted) == "198.51.100.1"
    assert resolve_client("203.0.113.1", xff, trusted) == "203.0.113.1"
    assert resolve_client("10.0.0.1", [(b"x-forwarded-for", b"junk")], trusted) == "10.0.0.1"


def test_one_ipv6_network_is_one_client():
    assert client_key("2001:db8::1") == client_key("2001:db8::ffff:2")
    assert client_key("2001:db8::1") != client_key("2001:db8:0:1::1")
    assert client_key("::ffff:192.0.2.1") == "192.0.2.1"
