"""The YouTube sign-in from Chrome: asked for only when needed, checked, and never kept."""
import http.cookiejar
import threading
import urllib.request

import pytest

from telecue_host import account, resolver
from telecue_host.account import Account, checked, fill

GOOD = {"domain": ".youtube.com", "path": "/", "name": "SID", "value": "abc"}
BOT = "Sign in to confirm you\u2019re not a bot. Use --cookies"
URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_only_youtube_cookies_are_taken():
    raw = [GOOD, {**GOOD, "domain": "www.youtube.com", "name": "b"}, {**GOOD, "domain": ".google.com"},
           {**GOOD, "domain": "notyoutube.com"}, {**GOOD, "path": "x"}, {**GOOD, "name": "a b"},
           {**GOOD, "value": "a\r\nX: y"}, {**GOOD, "value": "a;b"}, {**GOOD, "value": 5}, "junk", None]
    assert checked(raw) == [(".youtube.com", "/", "SID", "abc"), ("www.youtube.com", "/", "b", "abc")]
    assert checked([]) is None and checked(None) is None and checked({"a": 1}) is None


def test_cookies_go_to_youtube_over_https_only():
    jar = http.cookiejar.CookieJar()
    fill(jar, checked([GOOD]))

    def sent(url):
        req = urllib.request.Request(url)
        jar.add_cookie_header(req)
        return req.get_header("Cookie")

    assert sent("https://www.youtube.com/watch") == "SID=abc"
    assert sent("http://www.youtube.com/watch") is None
    assert sent("https://rr1---sn-x.googlevideo.com/videoplayback") is None


def test_the_extension_is_asked_and_answers():
    sent = []
    acc = Account(lambda m: (sent.append(m), threading.Thread(
        target=acc.answer, args=(m["rid"], [GOOD])).start()), lambda: True)
    assert acc.cookies() == [(".youtube.com", "/", "SID", "abc")]
    assert sent == [{"type": "cookies_wanted", "rid": 1}]
    acc.answer(1, [GOOD])  # late: ignored
    acc.answer("1", [GOOD])


def test_nothing_is_asked_while_the_setting_is_off(monkeypatch):
    sent = []
    assert Account(sent.append, lambda: False).cookies() is None and not sent
    monkeypatch.setattr(account, "ANSWER_TIMEOUT", 0.01)
    assert Account(sent.append, lambda: True).cookies() is None  # no answer


class FakeAccount:
    def __init__(self, enabled=True, cookies=(("d", "/", "n", "v"),)):
        self.enabled, self._cookies, self.asked = enabled, cookies and list(cookies), 0

    def cookies(self):
        self.asked += 1
        return self._cookies


@pytest.fixture
def rig(monkeypatch):
    calls = []

    def setup(acc, anon=BOT, signed=None, embedded=BOT):
        """The error each way to ask YouTube ends with. The embedded player, tried before the
        sign-in for a bot check, fails here unless a test says otherwise."""
        def extract(url, referer, cookies=None, embedded=False):
            way = "signed" if cookies else "embedded" if embedded else "anon"
            calls.append(way)
            err = errors[way]
            if err:
                raise resolver.ResolveError(err)
            return {"id": "dQw4w9WgXcQ", "title": "t", "extractor_key": "Youtube", "formats": []}, FakeYdl
        errors = {"anon": anon, "signed": signed, "embedded": embedded}
        monkeypatch.setattr(resolver, "_extract", extract)
        monkeypatch.setattr(resolver, "account", acc)
        monkeypatch.setattr(resolver, "_embedded_until", 0.0)
        monkeypatch.setattr(resolver, "_signed_in_until", 0.0)
        return calls
    return setup


class FakeYdl:
    cookiejar = "jar"


def test_the_sign_in_is_used_only_when_youtube_asks(rig):
    acc = FakeAccount()
    calls = rig(acc, anon=None)
    assert resolver.resolve(URL).cookiejar == "jar"
    assert calls == ["anon"] and acc.asked == 0


def test_a_bot_check_is_passed_with_the_sign_in_and_remembered(rig):
    acc = FakeAccount()
    calls = rig(acc)
    assert resolver.resolve(URL).cookiejar is None  # the relay must not get the cookies
    resolver.resolve(URL)
    # the embedded player is tried once, then the sign-in at once; fresh cookies each time
    assert calls == ["anon", "embedded", "signed", "signed"] and acc.asked == 2


def test_the_sign_in_is_not_used_while_the_embedded_player_gets_past_the_bot_check(rig):
    acc = FakeAccount()
    calls = rig(acc, embedded=None)
    assert resolver.resolve(URL).cookiejar == "jar"
    resolver.resolve(URL)
    assert calls == ["anon", "embedded", "embedded"] and acc.asked == 0


def test_an_age_check_is_not_remembered(rig):
    calls = rig(FakeAccount(), anon="Sign in to confirm your age.")
    resolver.resolve(URL)
    resolver.resolve(URL)
    assert calls == ["anon", "signed"] * 2


@pytest.mark.parametrize("acc, signed, message", [
    (None, None, resolver.SIGN_IN),
    (FakeAccount(enabled=False), None, resolver.SIGN_IN),
    (FakeAccount(cookies=None), None, resolver.SIGN_IN_FAILED),
    (FakeAccount(), BOT, resolver.SIGN_IN_FAILED),
    (FakeAccount(), "Video unavailable", "Video unavailable"),
])
def test_what_the_user_hears_when_it_does_not_work(rig, acc, signed, message):
    rig(acc, signed=signed)
    with pytest.raises(resolver.ResolveError) as e:
        resolver.resolve(URL)
    assert str(e.value) == message
    assert resolver._signed_in_until == 0.0


def test_other_errors_and_other_sites_never_ask_for_the_sign_in(rig):
    acc = FakeAccount()
    rig(acc, anon="Video unavailable")
    with pytest.raises(resolver.ResolveError, match="Video unavailable"):
        resolver.resolve(URL)
    rig(acc)
    for url in ("https://videos.example/1", "https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ"):
        with pytest.raises(resolver.ResolveError, match="not a bot"):
            resolver.resolve(url)
    assert acc.asked == 0
