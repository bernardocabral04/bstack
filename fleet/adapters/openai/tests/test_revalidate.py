"""Conditional pricing checks. All HTTP responses and times are synthetic."""
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_openai import eligibility_prices as prices

MODEL = "gpt-6-luna"
STAMP = "Tue, 29 Dec 2026 18:38:47 GMT"
THEN = prices.http_date(STAMP)
TAG = '"strong-v1"'
POLICY = "public, max-age=0, must-revalidate"
HEADERS = {"Accept": "text/html", "Accept-Encoding": "identity", "Cache-Control": "no-cache"}
OTHERS = ["GPT-5.6 Sol", "Daybreak Blue", "Daybreak Red", "GPT-5.6 Terra", "GPT-6 Rosalind Research *",
          "GPT-5.5 Rosalind Research", "GPT-5.5 Rosalind Discovery", "GPT-Image-2 (image)", "GPT-Image-2 (text)"]


def rows():
    return [[name, "2.5", "0.25", "12.5"] if name == "GPT-6 Luna" else [name, "10", "20", "1000"]
            for name in [*prices.NAMES, *OTHERS]]


def page(data=None, footer=""):
    head = "".join("<th>" + name + "</th>" for name in prices.HEAD)
    body = ""
    for row in rows() if data is None else data:
        cells = "".join(f"<td>{value} credits</td>" for value in row[1:])
        body += "<tr><td>" + row[0] + "</td>" + cells + "</tr>"
    return ("<table><tr>" + head + "</tr>" + body + footer + "</table>").encode()


class Catalogue(unittest.TestCase):
    def test_extra_prices_checked_before_returning_only_the_client_catalogue(self):
        notes = [prefix + "additional text." for prefix in (
            "A typical Codex task with ", "For USD usage-based billing at Standard speed, ",
            "Daybreak access requires Trusted Access for Cyber approval. ")]
        footer = '<tfoot>' + "".join(f'<tr><td colspan="4">{text}</td></tr>' for text in notes) + '</tfoot>'
        table = prices.table(page(footer=footer))
        self.assertEqual(table, prices.catalogue(rows()))
        self.assertEqual(set(table), set(prices.PUBLIC.values()))
        self.assertEqual(table[MODEL], ["2.5", "0.25", "12.5"])
        for bad in (footer.replace('colspan="4"', 'colspan="1"'), footer.replace("A typical", "Unlisted"),
                    footer.replace("tfoot", "tbody"), '<tr><td>Model not priced</td></tr>'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prices.table(page(footer=bad))

    def test_unrecognized_duplicate_malformed_or_newly_cheaper_extra_model_is_rejected(self):
        for other in (["GPT-7", "30", "2", "100"], ["New", "1", "1", "1"], ["GPT-5.6 Sol", "1"],
                      ["Daybreak Blue", "0", "1", "1"], ["GPT-5.6 Luna", "2.5", "20", "30"]):
            with self.subTest(other=other), self.assertRaises(ValueError):
                prices.table(page([*rows()[:9], other]))
        for field in (1, 2, 3):
            values = rows()
            values[-1][field] = "0.001"
            with self.subTest(field=field), self.assertRaises(ValueError):
                prices.table(page(values))

    def test_browser_rows_must_already_be_normalized(self):
        for bad in (None, {}, tuple(rows()), rows()[:8], [*rows()[:9], rows()[-1], rows()[-1]],
                    [*rows()[:9], None], [*rows()[:9], [[], "30", "30", "30"]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prices.catalogue(bad)
        for value in (True, 123, "1,000", "50 credits", "012", "NaN", "5 ", "0", "-1", "5e8", "１２"):
            data = rows()
            data[-1][-1] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                prices.catalogue(data)


class Response:
    def __init__(self, status, body=b"", **updates):
        self.body, self.status = body, status
        self.headers = {"ETag": TAG, "Date": STAMP, "Vary": "Accept", "Cache-Control": POLICY}
        if status == 200:
            self.headers.update({"Age": "4101", "Content-Type": "text/html; charset=utf-8",
                                 "Content-Length": str(len(body)), "Last-Modified": STAMP.replace("47", "12")})
        self.headers.update(updates)
        self.headers = {key: value for key, value in self.headers.items() if value is not None}
        self.getheader = self.headers.get
        self.read = Mock(return_value=body)
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


class Conditional(unittest.TestCase):
    def setUp(self):
        self.previous = signal.getsignal(signal.SIGALRM)
        for key, obj, name, default in [("connect", prices.http.client, "HTTPSConnection", None),
                                        ("clock", prices.time, "time", THEN + 0.3),
                                        ("elapsed", prices.time, "monotonic", 0.5)]:
            p = patch.object(obj, name, return_value=default)
            setattr(self, key, p.start())
            self.addCleanup(p.stop)

    def serve(self, *replies):
        self.links = []
        self.connect.reset_mock()
        for reply in replies:
            conn = Mock()
            if isinstance(reply, BaseException):
                conn.getresponse.side_effect = reply
            else:
                conn.getresponse.return_value = reply
            self.links.append(conn)
        self.connect.side_effect = self.links

    def check_closed(self, count):
        self.assertEqual(self.connect.call_count, count)
        for link in self.links[:count]:
            link.close.assert_called_once_with()
        self.assertEqual(self.previous, signal.getsignal(signal.SIGALRM))
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_freshness_is_per_query_and_each_revalidation_is_conditional_on_the_first_get(self):
        first, second = Response(200, page()), Response(304)
        self.serve(first, second, Response(200, page(), ETag='"new"'), Response(304, ETag='"new"', Age="0"))
        self.elapsed.side_effect = [10, 12, 14, 30, 35, 38]
        self.assertEqual(prices.read_table(), prices.catalogue(rows()))
        self.assertEqual(prices.read(MODEL)["input"], "2.5")
        self.assertEqual(self.connect.call_args_list, [call("learn.chatgpt.com", timeout=d) for d in (15, 13, 15, 10)])
        for conn, tag in zip(self.links, (None, TAG, None, '"new"')):
            expected = HEADERS if tag is None else {**HEADERS, "If-None-Match": tag}
            conn.request.assert_called_once_with("GET", "/docs/pricing", headers=expected)
        first.read.assert_called_once_with(prices.LIMIT + 1)
        second.read.assert_called_once_with(1)
        self.assertTrue(first.closed and second.closed)
        self.check_closed(4)

    def test_direct_fresh_response_keeps_single_get_and_no_price_is_reused_after_error(self):
        self.serve(Response(200, page(), Age=None, **{"Cache-Control": "no-store"}), TimeoutError())
        self.assertEqual(prices.read(MODEL)["input"], "2.5")
        with self.assertRaises(TimeoutError):
            prices.read(MODEL)
        self.check_closed(2)

    def test_weak_or_unsafe_identifiers_and_non_revalidatable_pages_never_cause_a_second_get(self):
        for changes in ([{"ETag": t} for t in (None, "*", "wrong", 'W/"weak"', '""', '"a", "b"', '"a,b"',
                                             '"a\r\nX: b"', '"' + "a" * 257 + '"')] +
                        [{"Cache-Control": c} for c in ("no-cache", "max-age=0", POLICY + ", no-store",
                                                       POLICY + ", private", POLICY + ", max-age=60")] +
                        [{"Age": "-1"}, {"Vary": "*"}, {"Vary": "Cookie"}, {"Warning": "stale"},
                         {"Expires": STAMP}, {"Content-Length": "1"}, {"Content-Encoding": "gzip"},
                         {"Date": None}, {"Date": STAMP.replace("47", "48")}, {"Date": STAMP.replace("Tue", "Wed")}]):
            with self.subTest(changes=changes):
                self.serve(Response(200, page(), **changes))
                with self.assertRaises(prices.OldQuote):
                    prices.read(MODEL)
                self.check_closed(1)

    def test_304_requires_matching_current_strong_proof_and_consistent_metadata(self):
        for changes in ({"ETag": None}, {"ETag": '"other"'}, {"ETag": 'W/"strong-v1"'},
                        {"Vary": None}, {"Vary": "Accept-Encoding"}, {"Vary": "Accept, Accept"},
                        {"Age": "1"}, {"Age": "00"}, {"Age": "bad"}, {"Warning": "110"},
                        {"Date": STAMP.replace("47", "46")}, {"Date": STAMP.replace("47", "48")},
                        {"Date": None}, {"Cache-Control": None}, {"Cache-Control": POLICY + ",no-store"},
                        {"Content-Type": "text/xml"}, {"Content-Encoding": "identity"}, {"Content-Length": "0"},
                        {"Content-Range": "bytes 0-5/100"}, {"Content-Language": "pt"},
                        {"Content-Location": "/other"}, {"Transfer-Encoding": "chunked"},
                        {"Last-Modified": STAMP}, {"Expires": STAMP}):
            with self.subTest(changes=changes):
                self.serve(Response(200, page()), Response(304, **changes))
                with self.assertRaises(prices.OldQuote):
                    prices.read(MODEL)
                self.check_closed(2)

    def test_match_can_include_the_original_length_and_last_modified(self):
        data = page()
        self.serve(Response(200, data), Response(304, **{"Content-Length": str(len(data)),
                   "Last-Modified": STAMP.replace("47", "12"), "Content-Type": "text/html; charset=utf-8"}))
        self.assertIsNone(prices.read("gpt-6-astra"))
        self.check_closed(2)

    def test_redirect_changed_content_body_or_interruption_never_reuses_previous_prices(self):
        for response in (Response(200, page()), Response(302), Response(304, b"x"), Response(403),
                         Response(500), TimeoutError(), OSError()):
            with self.subTest(response=response):
                self.serve(Response(200, page()), response)
                with self.assertRaises((ValueError, OSError)):
                    prices.read(MODEL)
                self.check_closed(2)

    def test_second_date_must_belong_to_second_request_and_clock_cannot_reverse(self):
        for times in ((0, 0, 1, 2), (0, 0.3, 0.2), (0, 0.2, 0.5, 0.4)):
            with self.subTest(times=times):
                self.clock.side_effect = [THEN + delta for delta in times]
                self.serve(Response(200, page()), Response(304))
                with self.assertRaises(prices.OldQuote):
                    prices.read(MODEL)
                self.check_closed(1 if len(times) == 3 else 2)

    def test_no_second_attempt_when_out_of_time_and_no_late_result(self):
        for ticks in ([10, 25], [10, 24.9, 25.1]):
            with self.subTest(ticks=ticks):
                self.serve(Response(200, page()), Response(304))
                self.elapsed.side_effect = ticks
                with self.assertRaises(TimeoutError):
                    prices.read(MODEL)
                self.check_closed(len(ticks) - 1)

    def test_existing_process_timer_is_never_replaced(self):
        with patch.object(signal, "getitimer", return_value=(7, 0)), patch.object(signal, "setitimer") as arm:
            with self.assertRaises(ValueError):
                prices.read(MODEL)
            arm.assert_not_called()
            self.connect.assert_not_called()
