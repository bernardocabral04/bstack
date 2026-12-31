"""Compare uncached first-party public list prices. Neither page proves cloud availability or billing."""
from email.utils import parsedate_to_datetime
import http.client
import re
import time

MODEL = "claude-haiku-5-5"
TITLE = "Claude Haiku 5.5"
SHORT = TITLE + " (for prompts up to 100,000 tokens)"
COLUMNS = "| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |"
HOST = "platform.claude.com"
TABLE = "/docs/en/about-claude/pricing.md"
CATALOG = "/docs/en/models/overview.md"
MAX_BYTES = 1 << 20


class Stale(ValueError):
    pass


def _document(path, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    start = time.time()
    conn = http.client.HTTPSConnection(HOST, timeout=min(remaining, 6))
    try:
        # No proxy settings, cookies, credentials, query, redirects or disk cache.
        conn.request("GET", path, headers={"Accept": "text/markdown", "Cache-Control": "no-cache",
                                          "Accept-Encoding": "identity"})
        response = conn.getresponse()
        headers = response.getheaders()

        def values(name):
            return [value.strip() for key, value in headers if key.lower() == name]

        types = values("content-type")
        if (response.status != 200 or len(types) != 1 or types[0].lower().split(";")[0] != "text/markdown"
                or values("content-encoding") not in ([], ["identity"])):
            raise ValueError
        dates = values("date")
        if len(dates) != 1 or values("age") not in ([], ["0"]):
            raise Stale
        try:
            date = parsedate_to_datetime(dates[0])
            if date.tzinfo is None or not start - 2 <= date.timestamp() <= time.time() + 1:
                raise Stale
        except (ValueError, TypeError, OverflowError, OSError):
            raise Stale from None
        raw = response.read(MAX_BYTES + 1)
        if not 0 < len(raw) <= MAX_BYTES or time.monotonic() > deadline:
            raise ValueError
        return raw.decode("utf-8")
    finally:
        conn.close()


def _cells(line):
    if not line.startswith("|") or not line.endswith("|"):
        raise ValueError
    return [cell.strip() for cell in line[1:-1].split("|")]


def _thousandths(cell):
    amount = re.fullmatch(r"\$([0-9]{1,6})(?:\.([0-9]{1,3}))? / MTok(?:<sup>[0-9]+</sup>)?", cell)
    if not amount:
        raise ValueError
    return 1000 * int(amount[1]) + int((amount[2] or "").ljust(3, "0"))


def _minimum(prices, models):
    if prices.count(COLUMNS) != 1:
        raise ValueError
    section = prices.split(COLUMNS)[1].split("\n\n")[0].splitlines()
    if len(section) < 4 or section[0] or not section[1].startswith("| :---"):
        raise ValueError
    rows = {}
    for line in section[2:]:
        cells = _cells(line)
        if len(cells) != 6 or not cells[0].startswith("Claude ") or cells[0] in rows:
            raise ValueError
        rows[cells[0]] = [_thousandths(value) for value in cells[1:]]
    features = [_cells(line) for line in models.splitlines() if line.startswith("| Feature |") and TITLE in line]
    ids = [_cells(line) for line in models.splitlines() if line.startswith("| Claude API ID |") and MODEL in line]
    sku = f"`{MODEL}`"
    if (SHORT not in rows or len(features) != 1 or len(ids) != 1 or len(features[0]) != len(ids[0])
            or features[0].count(TITLE) != 1 or ids[0].count(sku) != 1
            or ids[0][features[0].index(TITLE)] != sku):
        raise ValueError
    return all(all(a <= b for a, b in zip(rows[SHORT], other)) for other in rows.values())


def read(deadline):
    try:
        cheapest = _minimum(_document(TABLE, deadline), _document(CATALOG, deadline))
    except Stale:
        return "price_stale"
    except (OSError, ValueError, OverflowError, http.client.HTTPException):
        return "price_unconfirmed"
    return "ok" if cheapest else "minimum_price_unconfirmed"
