"""
Alpaca's own service status, from their public status page (Atlassian Statuspage).

    https://status.alpaca.markets/api/v2/summary.json

No API keys needed, and it is hosted by Atlassian rather than Alpaca, so it
still answers while Alpaca itself is down: exactly when the dashboard needs it.
Only the parts of Alpaca this bot uses are considered (the trading API for the
current mode, paper or live, and stock market data), so trouble in something
unrelated, such as crypto streaming, does not raise an alarm.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import requests

SUMMARY_URL = "https://status.alpaca.markets/api/v2/summary.json"
PAGE_URL = "https://status.alpaca.markets"
_CACHE = {"at": 0.0, "value": None}
_OK_TTL, _FAIL_TTL = 300, 60  # seconds

# worst first wins
_RANK = {"operational": 0, "under_maintenance": 1, "degraded_performance": 2, "partial_outage": 3, "major_outage": 4}
_LEVEL = {0: "ok", 1: "maintenance", 2: "degraded", 3: "outage", 4: "outage"}
_WORDS = {"under_maintenance": "under maintenance", "degraded_performance": "running slowly",
          "partial_outage": "partly down", "major_outage": "down", "operational": "working normally"}


def _relevant_ids(components, mode):
    """Ids of the components this bot depends on, for 'paper' or 'live' mode."""
    trading = re.compile(r"^paper\b|paper trading" if mode == "paper" else r"^live trading", re.I)
    data = re.compile(r"market data stocks rest|data\.alpaca\.markets/v2/stocks/(bars|trades|quotes|snapshots)", re.I)
    picked = {c["id"] for c in components if trading.search(c.get("name", "")) or data.search(c.get("name", ""))}
    # the children of a picked group count too
    for c in components:
        if c.get("group_id") in picked:
            picked.add(c["id"])
    return picked


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _plain_groups(names):
    """Alpaca's component names in plain words: 'Paper Order API', 'https://data.alpaca.markets/v2/stocks/bars'
    and so on become 'paper trading', 'live trading' and 'market data', in that order, without repeats."""
    found = []
    for n in names:
        low = n.lower()
        label = ("paper trading" if "paper" in low else
                 "market data" if "data" in low else
                 "live trading" if "live" in low or "trading" in low or low.endswith(" api") else "other services")
        if label not in found:
            found.append(label)
    order = ["paper trading", "live trading", "market data", "other services"]
    return sorted(found, key=order.index)


def _join(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def summarise(summary, mode, now=None):
    """Turn summary.json into what the dashboard shows. Pure function: easy to test."""
    now = now or datetime.now(timezone.utc)
    components = summary.get("components") or []
    by_id = {c["id"]: c for c in components}
    relevant = _relevant_ids(components, mode)
    if not relevant:  # names changed upstream: fall back to every component rather than miss trouble
        relevant = set(by_id)

    affected = [c for c in components if c["id"] in relevant and not c.get("group")
                and c.get("status", "operational") != "operational"]
    if not affected:  # some pages only set the status on the group
        affected = [c for c in components if c["id"] in relevant and c.get("status", "operational") != "operational"]
    worst = max((_RANK.get(c.get("status"), 0) for c in affected), default=0)

    def touches_us(item):
        ids = {c.get("id") for c in item.get("components") or []}
        return not ids or bool(ids & relevant)

    events = []
    for m in summary.get("scheduled_maintenances") or []:
        starts, ends = _parse_time(m.get("scheduled_for")), _parse_time(m.get("scheduled_until"))
        upcoming = m.get("status") == "scheduled" and starts and starts - now < timedelta(hours=24)
        if (m.get("status") in ("in_progress", "verifying") or upcoming) and touches_us(m):
            note = ((m.get("incident_updates") or [{}])[0].get("body") or "").strip()
            events.append({"kind": "maintenance", "name": m.get("name"), "status": m.get("status"),
                           "starts": m.get("scheduled_for"), "ends": m.get("scheduled_until"),
                           "link": m.get("shortlink") or PAGE_URL, "note": note[:400]})
            if m.get("status") != "scheduled":
                worst = max(worst, 1)
    for i in summary.get("incidents") or []:
        if i.get("status") not in ("resolved", "postmortem") and touches_us(i):
            note = ((i.get("incident_updates") or [{}])[0].get("body") or "").strip()
            events.append({"kind": "incident", "name": i.get("name"), "status": i.get("status"),
                           "impact": i.get("impact"), "starts": i.get("started_at") or i.get("created_at"),
                           "ends": None, "link": i.get("shortlink") or PAGE_URL, "note": note[:400]})
            worst = max(worst, {"critical": 4, "major": 3, "minor": 2}.get(i.get("impact"), 2))

    level = _LEVEL[worst]
    names = [c["name"] for c in affected][:6]
    groups = _plain_groups([c["name"] for c in affected])
    if level == "ok":
        text = "All Alpaca services the bot uses are working normally."
    else:
        what = _join(groups) or "Some services"
        text = f"{what[0].upper() + what[1:]} {'is' if len(groups) == 1 else 'are'} {_WORDS.get(affected[0]['status'] if affected else 'under_maintenance')}."
    return {"known": True, "level": level, "text": text, "affected": names, "affected_groups": groups, "events": events,
            "page_url": PAGE_URL, "updated_at": (summary.get("page") or {}).get("updated_at")}


def status(mode):
    """Cached status for the dashboard: never slow, never raises."""
    now = time.time()
    cached = _CACHE["value"]
    if cached is not None and cached.get("mode") == mode:
        ttl = _OK_TTL if cached.get("known") else _FAIL_TTL
        if now - _CACHE["at"] < ttl:
            return cached
    try:
        r = requests.get(SUMMARY_URL, timeout=(3, 5), headers={"Accept": "application/json"})
        r.raise_for_status()
        value = summarise(r.json(), mode)
    except Exception as exc:  # status page unreachable: say so, don't break the page
        value = {"known": False, "level": "unknown", "text": "Couldn't reach Alpaca's status page.",
                 "error": str(exc)[:200], "events": [], "affected": [], "page_url": PAGE_URL}
    value["mode"] = mode
    _CACHE.update(at=now, value=value)
    return value
