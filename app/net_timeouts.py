"""
Give every HTTP request a time limit unless the caller set one.

alpaca-py sends requests without a timeout, so when Alpaca is unreachable
(an outage, maintenance, a network fault) a call can hang for minutes. In
the dashboard that held a worker and left pages stuck on "Loading"; in the
bot it stalled the trading loop. Importing this module once, at start-up,
caps every call: 5 s to connect, 30 s to read (long enough for large
historical-bar downloads).
"""
import requests

DEFAULT_TIMEOUT = (5, 30)

if not getattr(requests.Session.request, "_kestrel_timeout", False):
    _original = requests.Session.request

    def _request_with_timeout(self, method, url, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = DEFAULT_TIMEOUT
        return _original(self, method, url, **kwargs)

    _request_with_timeout._kestrel_timeout = True
    requests.Session.request = _request_with_timeout
