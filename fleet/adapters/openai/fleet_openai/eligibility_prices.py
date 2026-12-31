"""Parse only the public, unauthenticated Codex pricing table. No cookies or redirects."""
from contextlib import closing, contextmanager
from decimal import Decimal
from html.parser import HTMLParser
import calendar
import http.client
import re
import signal
import time

HOST = "learn.chatgpt.com"
PATH = "/docs/pricing"
URL = "https://" + HOST + PATH
LIMIT = 4 << 20
HEAD = ["Credits per 1M tokens", "Input Tokens", "Cached input tokens", "Output Tokens"]
NAMES = ("GPT-6.3 Astra", "GPT-6.2 Astra", "GPT-6 Astra", "GPT-6.2 Sol", "GPT-6.1 Sol",
         "GPT-6.1 Terra", "GPT-6 Sol", "GPT-6 Luna", "GPT-5.6 Luna")
PUBLIC = {s: s.lower().replace(" ", "-") for s in NAMES}
# Reviewed additional rows on the same public table. They are outside the
# nine-model client catalogue, but must never lower a claimed minimum.
ADDITIONAL = frozenset(("GPT-5.6 Sol", "GPT-5.6 Terra", "Daybreak Blue", "Daybreak Red",
                        "GPT-6 Rosalind Research *", "GPT-5.5 Rosalind Research", "GPT-5.5 Rosalind Discovery",
                        "GPT-Image-2 (image)", "GPT-Image-2 (text)"))
NOTES = ("A typical Codex task with ", "For USD usage-based billing at Standard speed, ",
         "Daybreak access requires Trusted Access for Cyber approval. ")
NUMBER = r"(?:0|[1-9]\d{0,5}|[1-9]\d{0,2},\d{3})(?:\.\d{1,8})?"


def need(condition):
    if not condition:
        raise ValueError()


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.footer = False
        self.table = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            need(self.table is None)
            self.table = []
        elif self.table is not None and tag == "tfoot":
            need(not self.footer and self.row is None)
            self.footer = True
        elif self.table is not None and tag == "tr":
            need(self.row is None)
            self.row = []
        elif self.table is not None and tag in ("td", "th"):
            need(self.row is not None and self.cell is None)
            if self.footer and self.table and self.table[0] == HEAD:
                need(tag == "td" and dict(attrs).get("colspan") == "4")
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if self.table is None:
            return
        if tag in ("td", "th"):
            need(self.cell is not None)
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr":
            need(self.cell is None and self.row is not None)
            if self.footer and self.table and self.table[0] == HEAD:
                need(len(self.row) == 1 and self.row[0].startswith(NOTES))
            else:
                self.table.append(self.row)
            self.row = None
        elif tag == "tfoot":
            need(self.footer and self.row is None)
            self.footer = False
        elif tag == "table":
            need(self.row is None and not self.footer)
            self.tables.append(self.table)
            self.table = None


def table(page):
    need(0 < len(page) <= LIMIT)
    html = Tables()
    html.feed(page.decode("utf-8"))
    html.close()
    need(html.table is None)
    data, = [t for t in html.tables if t and t[0] == HEAD]
    rows = []
    for row in data[1:]:
        need(len(row) == 4 and all(re.fullmatch(NUMBER + r" credits", s, re.ASCII) for s in row[1:]))
        rows.append([row[0], *(s.removesuffix(" credits").replace(",", "") for s in row[1:])])
    return catalogue(rows)


def catalogue(rows):
    """Check all normalized rows and return the nine reviewed client prices."""
    need(isinstance(rows, list) and len(PUBLIC) <= len(rows) <= len(PUBLIC) + len(ADDITIONAL))
    amounts = {}
    for row in rows:
        need(isinstance(row, list) and len(row) == 4 and isinstance(row[0], str))
        name = row[0]
        need(name not in amounts and (name in PUBLIC or name in ADDITIONAL))
        need(all(valid_amount(s) for s in row[1:]))
        amounts[name] = row[1:]
    prices = {model: amounts[name] for name, model in PUBLIC.items() if name in amounts}
    validate(prices)
    for i in range(3):
        need(min(Decimal(row[i]) for row in amounts.values()) == min(Decimal(row[i]) for row in prices.values()))
    return prices


def valid_amount(s):
    return isinstance(s, str) and "," not in s and re.fullmatch(NUMBER, s, re.ASCII) and Decimal(s) > 0


def validate(prices):
    need(isinstance(prices, dict) and set(prices) == set(PUBLIC.values()))
    for values in prices.values():
        need(isinstance(values, list) and len(values) == 3)
        need(all(valid_amount(v) for v in values))


def cheapest(prices, model):
    validate(prices)
    return all(Decimal(v) == min(Decimal(other[i]) for other in prices.values())
               for i, v in enumerate(prices[model]))


class OldQuote(ValueError):
    """The public page cannot demonstrate freshness for a new decision."""


def http_date(stamp):
    try:
        fmt = "%a, %d %b %Y %H:%M:%S GMT"
        instant = calendar.timegm(time.strptime(stamp, fmt))
        if time.strftime(fmt, time.gmtime(instant)) != stamp:
            raise OldQuote()
        return instant
    except (ValueError, TypeError, OverflowError):
        raise OldQuote() from None


def seconds(value):
    if not re.fullmatch(r"[0-9]{1,12}", value):
        raise OldQuote()
    return int(value)


def freshness(response, started, finished):
    """RFC 9111 sections 4.2.1 and 4.2.3. Never guess a cached price's lifetime."""
    date = http_date(response.getheader("Date", ""))
    if date > finished or finished < started:
        raise OldQuote()
    age = response.getheader("Age")
    current = max(finished - date, seconds(age if age is not None else "0") + finished - started)
    controls = {}
    for token in response.getheader("Cache-Control", "").lower().split(","):
        key, _, value = token.strip().partition("=")
        if key.strip() in ("s-maxage", "max-age", "no-cache"):
            if key.strip() in controls:
                raise OldQuote()
            controls[key.strip()] = value.strip()
    if "no-cache" in controls:
        raise OldQuote()
    if age is not None and "s-maxage" in controls:
        duration = seconds(controls["s-maxage"])
    elif "max-age" in controls:
        duration = seconds(controls["max-age"])
    elif response.getheader("Expires") is not None:
        duration = http_date(response.getheader("Expires")) - date
    elif age is None and int(started) <= date:
        return  # Direct response dated during the request, never used again.
    else:
        raise OldQuote()
    if current >= duration:
        raise OldQuote()


def confirm(condition):
    if not condition:
        raise OldQuote()


def validator(result, length, started, finished):
    """Support only the observed revalidation policy. Never reuse a no-store response."""
    controls = sorted(s.strip().lower() for s in result.getheader("Cache-Control", "").split(","))
    confirm(controls == ["max-age=0", "must-revalidate", "public"])
    confirm(all(result.getheader(k) is None for k in ("Expires", "Warning", "Content-Encoding",
                "Content-Language", "Content-Location", "Content-Range", "Transfer-Encoding")))
    confirm(result.getheader("Content-Length") in (None, str(length)))
    tag = result.getheader("ETag", "")
    confirm(re.fullmatch(r'"[!#-\x2b\x2d-\x7e]{1,256}"', tag))
    vary = result.getheader("Vary")
    fields = sorted(x.strip().lower() for x in vary.split(",")) if vary is not None else []
    confirm(fields in ([], ["accept"], ["accept-encoding"], ["accept", "accept-encoding"]))
    date = http_date(result.getheader("Date", ""))
    confirm(started <= finished and date <= finished)
    if result.getheader("Age") is not None:
        seconds(result.getheader("Age"))
    modified = result.getheader("Last-Modified")
    if modified is not None:
        confirm(http_date(modified) <= date)
    return tag, fields, date


def revalidate(headers, previous, length, started, finished, remaining):
    tag, fields, date = validator(previous, length, started, finished)
    now = time.time()
    confirm(now >= finished)
    with closing(http.client.HTTPSConnection(HOST, timeout=remaining())) as conn:
        conn.request("GET", PATH, headers={**headers, "If-None-Match": tag})
        with conn.getresponse() as result:
            confirm(result.status == 304 and not result.read(1))
            current, vary, stamp = validator(result, length, now, time.time())
            confirm((current, vary) == (tag, fields) and stamp >= max(int(now), date))
            confirm(result.getheader("Age") in (None, "0"))
            for key in ("Content-Type", "Last-Modified"):
                confirm(result.getheader(key) in (None, previous.getheader(key)))


@contextmanager
def request_budget():
    """One wall-clock limit for both GETs, including DNS, transfer and parsing in the synchronous CLI."""
    def expired(*_):
        raise TimeoutError()

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            expired()
        return left

    need(signal.getitimer(signal.ITIMER_REAL) == (0, 0))
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        deadline = time.monotonic() + 15
        signal.setitimer(signal.ITIMER_REAL, 15)
        yield remaining
        remaining()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def read_table():
    """Obtain prices for this comparison only. No cross-request cache, cookies or redirects."""
    headers = {"Accept": "text/html", "Accept-Encoding": "identity", "Cache-Control": "no-cache"}
    with request_budget() as remaining:
        started = time.time()
        with closing(http.client.HTTPSConnection(HOST, timeout=15)) as conn:
            conn.request("GET", PATH, headers=headers)
            with conn.getresponse() as result:
                need(result.status == 200 and result.getheader("Content-Type", "").split(";")[0] == "text/html")
                body = result.read(LIMIT + 1)
                tariffs = table(body)
                finished = time.time()
                try:
                    freshness(result, started, finished)
                except OldQuote:
                    revalidate(headers, result, len(body), started, finished, remaining)
        return tariffs


def read(model):
    tariffs = read_table()
    if not cheapest(tariffs, model):
        return None
    return dict(model=model, unit="credits_per_million", input=tariffs[model][0],
                cachedInput=tariffs[model][1], output=tariffs[model][2])
