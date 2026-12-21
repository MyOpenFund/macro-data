import httpx
import pytest

from macro_data.http import USER_AGENT, HttpError, RateLimitedClient


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def make(handler, rate=60):
    c = Clock()
    cl = RateLimitedClient(
        "alfred",
        rate_per_min=rate,
        transport=httpx.MockTransport(handler),
        clock=c.now,
        sleep=c.sleep,
        wall=lambda: 0.0,
    )
    return cl, c


def test_limiter_spaces_requests():
    seen = []

    def handler(req):
        seen.append(req.headers["user-agent"])
        return httpx.Response(200, json={})

    cl, c = make(handler)
    for _ in range(3):
        cl.get("https://x/a")
    assert c.sleeps == [1.0, 1.0]
    assert seen == [USER_AGENT] * 3 and "Mozilla" not in USER_AGENT


def test_retry_after_honoured():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"ok": 1})

    cl, c = make(handler, rate=6000)
    assert cl.get("https://x/a").json() == {"ok": 1}
    assert 7.0 in c.sleeps


def test_backoff_then_give_up():
    cl, c = make(lambda req: httpx.Response(503), rate=6000)
    with pytest.raises(HttpError) as exc:
        cl.get("https://x/a")
    assert exc.value.status == 503
    assert [s for s in c.sleeps if s >= 2] == [2.0, 4.0, 8.0, 16.0]


def test_client_error_not_retried():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(400)

    cl, _ = make(handler)
    with pytest.raises(HttpError):
        cl.get("https://x/a", params={"api_key": "secret"})
    assert len(calls) == 1


def test_error_message_has_no_url_or_key():
    cl, _ = make(lambda req: httpx.Response(400))
    with pytest.raises(HttpError) as exc:
        cl.get("https://x/a", params={"api_key": "secret"})
    assert "secret" not in str(exc.value)


def test_key_not_logged_by_httpx(caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    cl, _ = make(lambda req: httpx.Response(200, json={}))
    cl.get("https://x/a", params={"api_key": "SECRETKEY123"})
    assert "SECRETKEY123" not in caplog.text


def test_http_error_keeps_provider_message():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(
            400,
            json={"error_code": 400, "error_message": "Bad Request.  The series does not exist."},
        )

    cl, _ = make(handler)
    with pytest.raises(HttpError) as exc:
        cl.get("https://x/a", params={"api_key": "secret"})
    assert exc.value.status == 400
    assert "series does not exist" in exc.value.detail
    assert exc.value.detail in str(exc.value)
    assert len(calls) == 1


def test_http_error_detail_scrubs_key():
    def handler(req):
        return httpx.Response(400, text="Bad Request. api_key=abcd1234 is not registered; abcd1234")

    cl, _ = make(handler)
    with pytest.raises(HttpError) as exc:
        cl.get("https://x/a", params={"api_key": "abcd1234"})
    assert "abcd1234" not in str(exc.value)
    assert "<redacted>" in exc.value.detail
