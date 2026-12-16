"""Telegram calls retry transient failures instead of aborting the scan."""
from unittest import mock

import requests

from src import telegram_commands as tc


class R:
    def __init__(self, code=200, headers=None):
        self.status_code, self.headers = code, headers or {}
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))
    def json(self):
        return {"result": []}


def run(side_effects):
    with mock.patch.object(tc.requests, "request", side_effect=side_effects) as m, mock.patch.object(tc.time, "sleep") as sl:
        try:
            out = tc.telegram_request("POST", "https://x", json={})
        except Exception as e:
            out = e
        return out, m.call_count, sl.call_count


def test_recovers_from_connection_reset_and_5xx():
    ok = R()
    out, calls, _ = run([requests.ConnectionError("reset"), requests.ConnectionError("reset"), ok])
    assert out is ok and calls == 3
    out, calls, _ = run([R(502), R(429, {"Retry-After": "2"}), ok])
    assert out is ok and calls == 3


def test_gives_up_after_the_last_retry():
    out, calls, _ = run([requests.ConnectionError("reset")] * 4)
    assert isinstance(out, requests.ConnectionError) and calls == 4
    out, calls, _ = run([requests.Timeout("slow")] * 4)
    assert isinstance(out, requests.Timeout) and calls == 4


def test_client_errors_are_not_retried():
    out, calls, _ = run([R(400), R()])
    assert isinstance(out, requests.HTTPError) and calls == 1


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
    print("all passed")
