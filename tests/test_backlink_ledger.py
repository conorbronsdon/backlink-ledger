"""Backlink parser, ledger state machine, counts history and GSC import.

No network: pages and Bing responses are fixtures. Each state test asserts the
exact resulting status, not just that a check ran.
"""
import importlib.util
import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("backlink_ledger", ROOT / "backlink_ledger.py")
bl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bl)
bl.set_site("example.org")

BS = chr(92)  # a literal backslash, kept out of string escapes on purpose

DOFOLLOW_PAGE = """<html><body>
<p>Great shows: <a href="https://example.org/podcast/60-x/">the Example Show</a></p>
<a href="https://another-show.example/">Another Show</a>
</body></html>"""

NOFOLLOW_PAGE = """<html><body>
<a rel="nofollow noopener" href="https://example.org/">our site</a>
<a rel="ugc" href="https://www.example.org/podcast/1-a/">our episode</a>
</body></html>"""

SPONSORED_AND_FOLLOWED = """<a rel="sponsored" href="https://example.org/a">x</a>
<a href="https://example.org/b">y</a>"""

META_NOFOLLOW_PAGE = """<html><head><meta name="robots" content="index, nofollow"></head>
<body><a href="https://example.org/">our site</a></body></html>"""

NO_LINK_PAGE = """<html><body><p>We love the Example Show, find it on
<a href="https://podcasts.example/show/abc">another app</a> or
<a href="https://notexample.org/">a lookalike</a> or
<a href="https://example.org.evil.example/">a spoof</a>.</p></body></html>"""

RELATIVE_BASE_PAGE = """<html><head><base href="https://example.org/"></head>
<body><a href="podcast/7-x/">relative to our site via base</a></body></html>"""

# Hydrated page: the URL ships in a JSON payload, no <a> in the server HTML.
JSON_PAYLOAD_PAGE = ('<html><script>self.__next_f.push({"externalUrl":"https:'
                     + BS + '/' + BS + '/example.org' + BS + '/podcast' + BS
                     + '/52-x' + BS + '/?utm_source=g' + BS + 'u0026utm_medium=r"})'
                     + '</script></html>')


def page(html, status=200):
    return lambda url: {"http_status": status, "final_url": url, "html": html,
                        "truncated": False, "error": None}


def failure(status=None, error="unreachable: timed out"):
    return lambda url: {"http_status": status, "final_url": url, "html": None,
                        "truncated": False, "error": error}


def entry(status="promised", promised_on="2026-09-28", **extra):
    e = {"id": "x", "page_url": "https://example.com/press",
         "promised_on": promised_on, "status": status}
    e.update(extra)
    return e


TODAY = date(2026, 10, 3)


class ParseLinks(unittest.TestCase):
    def test_dofollow_link_is_found_with_exact_href(self):
        got = bl.parse_links(DOFOLLOW_PAGE, "https://example.com/")
        self.assertEqual(got["links"], [{"href": "https://example.org/podcast/60-x/",
                                         "rel": [], "follow": True}])
        self.assertEqual(bl.link_kind(got["links"]), "dofollow")

    def test_nofollow_and_ugc_are_recorded_as_not_followed(self):
        got = bl.parse_links(NOFOLLOW_PAGE, "https://example.com/")
        self.assertEqual([(l["href"], l["rel"], l["follow"]) for l in got["links"]], [
            ("https://example.org/", ["nofollow", "noopener"], False),
            ("https://www.example.org/podcast/1-a/", ["ugc"], False)])
        self.assertEqual(bl.link_kind(got["links"]), "nofollow/ugc")

    def test_comma_separated_rel_is_not_dofollow(self):
        for rel in ("nofollow,ugc", "ugc, nofollow", "noopener,sponsored"):
            with self.subTest(rel=rel):
                links = bl.parse_links(f'<a rel="{rel}" href="https://example.org/">x</a>',
                                       "https://partner.example/")["links"]
                self.assertEqual([link["follow"] for link in links], [False])
                self.assertNotIn("dofollow", bl.link_kind(links))

    def test_comma_separated_rel_without_a_nofollow_value_is_still_dofollow(self):
        links = bl.parse_links('<a rel="noopener,noreferrer" href="https://example.org/">x</a>',
                               "https://partner.example/")["links"]
        self.assertEqual(bl.link_kind(links), "dofollow")
        self.assertEqual(links[0]["rel"], ["noopener", "noreferrer"])

    def test_one_followed_link_makes_the_page_dofollow(self):
        got = bl.parse_links(SPONSORED_AND_FOLLOWED, "https://example.com/")
        self.assertEqual([l["follow"] for l in got["links"]], [False, True])
        self.assertEqual(bl.link_kind(got["links"]), "dofollow")

    def test_page_level_meta_nofollow_overrides_a_plain_anchor(self):
        got = bl.parse_links(META_NOFOLLOW_PAGE, "https://example.com/")
        self.assertTrue(got["page_nofollow"])
        self.assertEqual([l["follow"] for l in got["links"]], [False])
        self.assertEqual(bl.link_kind(got["links"]), "nofollow (page meta robots)")

    def test_page_level_meta_none_after_a_comma_space_is_nofollow(self):
        page = META_NOFOLLOW_PAGE.replace("index, nofollow", "noindex, none")
        got = bl.parse_links(page, "https://example.com/")
        self.assertTrue(got["page_nofollow"])
        self.assertEqual([l["follow"] for l in got["links"]], [False])

    def test_lookalike_and_spoofed_hosts_are_not_our_links(self):
        got = bl.parse_links(NO_LINK_PAGE, "https://example.com/")
        self.assertEqual(got["links"], [])
        self.assertEqual(got["data_links"], [])
        self.assertIsNone(bl.link_kind(got["links"]))

    def test_base_href_resolves_relative_links(self):
        got = bl.parse_links(RELATIVE_BASE_PAGE, "https://example.com/")
        self.assertEqual([l["href"] for l in got["links"]], ["https://example.org/podcast/7-x/"])

    def test_relative_link_without_base_points_at_the_host_page_not_us(self):
        got = bl.parse_links('<a href="/podcast/7-x/">x</a>', "https://example.com/")
        self.assertEqual(got["links"], [])

    def test_json_escaped_url_in_hydration_payload_is_decoded(self):
        got = bl.parse_links(JSON_PAYLOAD_PAGE, "https://vendor.example/company/press")
        self.assertEqual(got["links"], [])
        self.assertEqual(got["data_links"],
                         ["https://example.org/podcast/52-x/?utm_source=g&utm_medium=r"])


class CheckEntry(unittest.TestCase):
    def test_promised_page_with_link_becomes_live(self):
        out = bl.check_entry(entry(), TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(out["status"], "live")
        self.assertEqual(out["first_verified_live"], "2026-10-03")
        self.assertEqual(out["last_check"]["http_status"], 200)
        self.assertEqual(out["last_check"]["link_kind"], "dofollow")
        self.assertEqual(out["last_check"]["evidence_type"], "anchor")
        self.assertEqual(out["transitions"], [{"date": "2026-10-03", "from": "promised", "to": "live"}])

    def test_nofollow_link_is_still_live_but_recorded_as_nofollow(self):
        out = bl.check_entry(entry(), TODAY, page(NOFOLLOW_PAGE))
        self.assertEqual(out["status"], "live")
        self.assertEqual(out["last_check"]["link_kind"], "nofollow/ugc")

    def test_live_page_that_drops_the_link_becomes_lost(self):
        live = bl.check_entry(entry(), date(2026, 9, 29), page(DOFOLLOW_PAGE))
        out = bl.check_entry(live, TODAY, page(NO_LINK_PAGE))
        self.assertEqual(out["status"], "lost")
        self.assertIs(out["last_check"]["found"], False)
        self.assertEqual(out["first_verified_live"], "2026-09-29")
        self.assertEqual(out["last_verified_live"], "2026-09-29")
        self.assertEqual(out["transitions"][-1], {"date": "2026-10-03", "from": "live", "to": "lost"})

    def test_lost_link_that_returns_is_live_again(self):
        out = bl.check_entry(entry(status="lost"), TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(out["status"], "live")

    def test_promised_page_without_link_stays_promised_not_lost(self):
        out = bl.check_entry(entry(), TODAY, page(NO_LINK_PAGE))
        self.assertEqual(out["status"], "promised")
        self.assertNotIn("transitions", out)

    def test_fetch_failure_never_marks_a_live_link_lost(self):
        for fetcher in (failure(), failure(403, "HTTP 403"), page(None, status=200)):
            out = bl.check_entry(entry(status="live"), TODAY, fetcher)
            self.assertEqual(out["status"], "live")
            self.assertIsNone(out["last_check"]["found"])
            self.assertTrue(out["last_check"]["error"])

    def test_failed_check_after_live_keeps_the_last_live_evidence(self):
        live = bl.check_entry(entry(), date(2026, 9, 29), page(DOFOLLOW_PAGE))
        out = bl.check_entry(live, TODAY, failure(403, "HTTP 403"))
        self.assertEqual(out["status"], "live")
        self.assertIsNone(out["last_check"]["link_kind"])
        self.assertEqual(out["last_live_evidence"]["date"], "2026-09-29")
        self.assertEqual(out["last_live_evidence"]["link_kind"], "dofollow")

    def test_comment_and_image_urls_are_not_links(self):
        html = ('<!-- <a href="https://example.org/">old</a> -->'
                '<img src="https://example.org/logo.png">'
                '<p>https://example.org/ in plain text</p>')
        got = bl.parse_links(html, "https://example.com/")
        self.assertEqual((got["links"], got["data_links"]), ([], []))
        out = bl.check_entry(entry(status="live"), TODAY, page(html))
        self.assertEqual(out["status"], "lost")

    def test_non_200_page_with_html_is_not_parsed(self):
        out = bl.check_entry(entry(status="live"), TODAY, page(NO_LINK_PAGE, status=404))
        self.assertEqual(out["status"], "live")
        self.assertEqual(out["last_check"]["error"], "HTTP 404")

    def test_fetch_failure_keeps_promised_and_lost_states_too(self):
        for status in ("promised", "lost"):
            for fetcher in (failure(), failure(status=503, error="HTTP 503")):
                with self.subTest(status=status):
                    out = bl.check_entry(entry(status=status), TODAY, fetcher)
                    self.assertEqual(out["status"], status)
                    self.assertNotIn("transitions", out)
                    self.assertIsNone(out["last_check"]["found"])

    def test_truncated_page_without_a_link_never_marks_a_live_link_lost(self):
        truncated = lambda url: {"http_status": 200, "final_url": url, "html": NO_LINK_PAGE,
                                 "truncated": True, "error": None}
        out = bl.check_entry(entry(status="live"), TODAY, truncated)
        self.assertEqual(out["status"], "live")
        self.assertNotIn("transitions", out)
        self.assertIn("page truncated", out["last_check"]["error"])

    def test_expected_target_is_a_plain_prefix_match(self):
        html = '<a href="https://example.org/episodes/12-partner/">x</a>'
        short = bl.check_entry(entry(expected_target="https://example.org/episodes/1"), TODAY, page(html))
        self.assertTrue(short["last_check"]["expected_target_found"])
        slashed = bl.check_entry(entry(expected_target="https://example.org/episodes/1/"), TODAY, page(html))
        self.assertFalse(slashed["last_check"]["expected_target_found"])

    def test_lost_entry_whose_page_still_has_no_link_stays_lost(self):
        out = bl.check_entry(entry(status="lost"), TODAY, page(NO_LINK_PAGE))
        self.assertEqual(out["status"], "lost")
        self.assertNotIn("transitions", out)
        self.assertFalse(bl.is_overdue(out, TODAY))

    def test_first_verified_live_is_kept_when_a_live_link_is_seen_again(self):
        seen = entry(status="live", first_verified_live="2026-09-01", last_verified_live="2026-09-20")
        out = bl.check_entry(seen, TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(out["first_verified_live"], "2026-09-01")
        self.assertEqual(out["last_verified_live"], "2026-10-03")

    def test_truncated_page_without_a_link_leaves_promised_and_lost_alone(self):
        truncated = lambda url: {"http_status": 200, "final_url": url, "html": NO_LINK_PAGE,
                                 "truncated": True, "error": None}
        for status in ("promised", "lost"):
            with self.subTest(status=status):
                out = bl.check_entry(entry(status=status), TODAY, truncated)
                self.assertEqual(out["status"], status)
                self.assertNotIn("transitions", out)

    def test_entry_without_page_url_is_unverifiable_not_lost(self):
        out = bl.check_entry(entry(page_url=None), TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(out["status"], "promised")
        self.assertIn("no page URL", out["last_check"]["error"])

    def test_hydrated_payload_counts_as_live_with_weaker_evidence(self):
        out = bl.check_entry(entry(), TODAY, page(JSON_PAYLOAD_PAGE))
        self.assertEqual(out["status"], "live")
        self.assertEqual(out["last_check"]["evidence_type"], "page_data")
        self.assertEqual(out["last_check"]["link_kind"], bl.DATA_LINK_KIND)

    def test_expected_target_match_is_reported(self):
        hit = bl.check_entry(entry(expected_target="https://example.org/podcast/60-"),
                             TODAY, page(DOFOLLOW_PAGE))
        miss = bl.check_entry(entry(expected_target="https://example.org/podcast/61-"),
                              TODAY, page(DOFOLLOW_PAGE))
        self.assertIs(hit["last_check"]["expected_target_found"], True)
        self.assertIs(miss["last_check"]["expected_target_found"], False)

    def test_unknown_status_is_rejected(self):
        with self.assertRaises(ValueError):
            bl.check_entry(entry(status="pending"), TODAY, page(DOFOLLOW_PAGE))

    def test_input_entry_is_not_mutated(self):
        e = entry()
        bl.check_entry(e, TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(e["status"], "promised")
        self.assertNotIn("last_check", e)


class Overdue(unittest.TestCase):
    def test_boundary_is_strictly_more_than_14_days(self):
        self.assertFalse(bl.is_overdue(entry(promised_on="2026-09-19"), TODAY))  # 14 days
        self.assertTrue(bl.is_overdue(entry(promised_on="2026-09-18"), TODAY))   # 15 days

    def test_live_and_lost_entries_are_never_overdue(self):
        self.assertFalse(bl.is_overdue(entry(status="live", promised_on="2026-01-01"), TODAY))
        self.assertFalse(bl.is_overdue(entry(status="lost", promised_on="2026-01-01"), TODAY))

    def test_declined_follow_up_is_never_overdue_and_says_so_in_the_summary(self):
        declined = entry(promised_on="2026-01-01",
                         no_follow_up={"date": "2026-11-25", "by": "Sam", "reason": "they already shared it elsewhere"})
        self.assertFalse(bl.is_overdue(declined, TODAY))
        self.assertEqual(bl.ledger_counts([declined], TODAY)["overdue"], 0)
        summary = bl.render_summary({"records": []}, {"entries": [declined]}, TODAY)
        self.assertIn("promised (no follow-up: Sam, 2026-11-25)", summary)
        self.assertNotIn("overdue (", summary)

    def test_declined_follow_up_shorthand_true_still_renders(self):
        # A hand edit may write "no_follow_up": true instead of the dict.
        declined = entry(promised_on="2026-01-01", no_follow_up=True)
        self.assertFalse(bl.is_overdue(declined, TODAY))
        summary = bl.render_summary({"records": []}, {"entries": [declined]}, TODAY)
        self.assertIn("promised (no follow-up: owner, ?)", summary)

    def test_malformed_no_follow_up_stops_the_check(self):
        for bad in ({"reason": "no reply after 3 nudges"},
                    {"date": "2026-11-25", "reason": "x"},
                    {"date": "soon", "by": "Sam", "reason": "x"},
                    {"date": "20261125", "by": "Sam", "reason": "x"},
                    {"date": "2026-W48-3", "by": "Sam", "reason": "x"},
                    {"date": "2026-02-30", "by": "Sam", "reason": "x"},
                    {"date": "2026-11-25", "by": "Sam", "reason": ""},
                    "true", 1):
            with self.subTest(no_follow_up=bad), self.assertRaises(ValueError):
                bl.check_entry(entry(no_follow_up=bad), TODAY, page(DOFOLLOW_PAGE))
        for good in (True, False, None, {"date": "2026-11-25", "by": "Sam", "reason": "x"}):
            with self.subTest(no_follow_up=good):
                bl.check_entry(entry(no_follow_up=good), TODAY, page(DOFOLLOW_PAGE))

    def test_malformed_no_follow_up_stops_the_summary_command(self):
        with TemporaryDirectory() as tmp:
            d = bl.data_dir(Path(tmp))
            (d / "ledger.json").write_text(json.dumps(
                {"site": "example.org", "entries": [entry(promised_on="2026-01-01", no_follow_up="true")]}))
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", TODAY.isoformat()]), 1)
            self.assertFalse((d / "summary.md").exists())

    def test_declined_follow_up_still_goes_live_when_the_link_appears(self):
        declined = entry(no_follow_up={"date": "2026-11-25", "by": "Sam", "reason": "x"})
        checked = bl.check_entry(declined, TODAY, page(DOFOLLOW_PAGE))
        self.assertEqual(checked["status"], "live")
        self.assertEqual(checked["no_follow_up"], {"date": "2026-11-25", "by": "Sam", "reason": "x"})
        summary = bl.render_summary({"records": []}, {"entries": [checked]}, TODAY)
        self.assertIn("live (no follow-up: Sam, 2026-11-25)", summary)

    def test_counts_split_states_and_dofollow_domains(self):
        entries = [
            {**entry(status="live", page_url="https://www.a.com/x"), "last_check": {"found": True, "link_kind": "dofollow"}},
            {**entry(status="live", page_url="https://a.com/y"), "last_check": {"found": True, "link_kind": "nofollow"}},
            {**entry(status="live", page_url="https://b.com/"), "last_check": {"found": True, "link_kind": "nofollow"}},
            # Live, but this check could not fetch it: kept live, not counted.
            {**entry(status="live", page_url="https://d.com/"),
             "last_check": {"found": None, "error": "HTTP 403", "link_kind": None}},
            entry(status="lost", page_url="https://c.com/"),
            entry(promised_on="2026-09-01"),
            entry(promised_on="2026-10-01"),
        ]
        self.assertEqual(bl.ledger_counts(entries, TODAY), {
            "promised": 2, "live": 4, "lost": 1, "total": 7, "overdue": 1,
            "live_unverified_this_check": 1,
            "live_referring_domains": 2, "live_dofollow_referring_domains": 1})


class FakeBing:
    """Paged GetLinkCounts / GetUrlLinks responses keyed like the real API."""

    def __init__(self, link_pages, url_links, crawl=None):
        self.link_pages, self.url_links, self.crawl = link_pages, url_links, crawl
        self.calls = []

    def __call__(self, method, **params):
        self.calls.append((method, params))
        if method == "GetLinkCounts":
            return {"Links": self.link_pages[params["page"]], "TotalPages": len(self.link_pages)}
        if method == "GetUrlLinks":
            pages = self.url_links.get(params["link"], [[]])
            return {"Details": pages[params["page"]], "TotalPages": len(pages) if pages != [[]] else 0}
        if method == "GetCrawlStats":
            return self.crawl
        raise AssertionError(method)


class BingCounts(unittest.TestCase):
    def test_links_and_domains_are_summed_across_pages(self):
        fake = FakeBing(
            link_pages=[[{"Url": "https://example.org/", "Count": 3}],
                        [{"Url": "https://example.org/podcast/1/", "Count": 2}]],
            url_links={
                "https://example.org/": [
                    [{"Url": "https://www.code.example/a"}, {"Url": "https://directory.example/ai-podcasts/"}],
                    [{"Url": "https://code.example/b"}]],
                "https://example.org/podcast/1/": [
                    [{"Url": "https://partner-three.example/press"}, {"Url": "https://example.org/x"}]],
            })
        self.assertEqual(bl.bing_link_metrics(fake), {"backlinks": 5, "referring_domains": 3,
                                                      "target_pages": 2})
        pages_asked = [p["page"] for m, p in fake.calls if m == "GetLinkCounts"]
        self.assertEqual(pages_asked, [0, 1])

    def test_empty_site_is_a_real_zero(self):
        # The shape Bing returns for a verified site it has no link data for.
        empty = lambda m, **p: {"Links": [], "TotalPages": 0}
        self.assertEqual(bl.bing_link_metrics(empty),
                         {"backlinks": 0, "referring_domains": 0, "target_pages": 0})

    def test_unexpected_shape_raises_instead_of_reading_zero(self):
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(lambda m, **p: {"Message": "throttled"})

    def test_null_rows_or_missing_pagination_are_errors_not_zeros(self):
        for payload in ({"Links": None, "TotalPages": 4}, {"Links": []},
                        {"Links": [], "TotalPages": "2"}):
            with self.assertRaises(bl.BingError, msg=payload):
                bl.bing_link_metrics(lambda m, p=payload, **kw: p)

    def test_rows_with_zero_total_pages_are_inconsistent(self):
        def bing(method, **params):
            if method == "GetLinkCounts":
                return {"Links": [{"Url": "https://example.org/", "Count": 1}], "TotalPages": 0}
            return {"Details": [{"Url": "https://a.com/"}], "TotalPages": 1}
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(bing)

    def test_total_pages_changing_mid_collection_is_an_error(self):
        totals = iter([2, 3])  # under the cap: only the mismatch can fail it
        shifting = lambda m, **p: {"Links": [], "TotalPages": next(totals)}
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(shifting)

    def test_pagination_over_the_cap_is_an_error_not_a_short_count(self):
        big = lambda m, **p: {"Links": [], "TotalPages": bl.MAX_BING_PAGES + 1}
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(big)

    def test_non_integer_count_is_an_error(self):
        rows = lambda m, **p: ({"Links": [{"Url": "https://example.org/", "Count": "3"}], "TotalPages": 1}
                               if m == "GetLinkCounts" else {"Details": [], "TotalPages": 0})
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(rows)

    def test_transport_errors_never_echo_the_key(self):
        from unittest import mock
        from urllib.error import URLError
        key = "SECRET-KEY-123"
        boom = URLError(f"bad url https://ssl.bing.com/x?apikey={key}")
        with mock.patch.object(bl, "urlopen", side_effect=boom):
            with self.assertRaises(bl.BingError) as ctx:
                bl.bing_caller(key)("GetLinkCounts", siteUrl="s", page=0)
        self.assertNotIn(key, str(ctx.exception))
        self.assertEqual(str(ctx.exception), "Bing GetLinkCounts failed: URLError")

    def test_crawl_inlinks_takes_the_newest_dated_row(self):
        rows = [{"Date": "/Date(1781308800000)/", "InLinks": 162},
                {"Date": "/Date(1781395200000)/", "InLinks": 170},
                {"Date": "/Date(1781222400000)/", "InLinks": 150}]
        self.assertEqual(bl.bing_crawl_inlinks(lambda m, **p: rows),
                         {"inlinks": 170, "as_of": "2026-06-14"})


class History(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def history(self):
        return json.loads((self.root / "history.json").read_text(encoding="utf-8"))

    def test_failed_source_records_error_without_metrics(self):
        def broken(method, **params):
            raise bl.BingError("Bing GetLinkCounts HTTP 500")
        recs = bl.run_count(self.root, TODAY, call=broken)
        self.assertEqual([r["status"] for r in recs], ["error", "error"])
        for r in self.history()["records"]:
            self.assertNotIn("metrics", r)

    def test_unexpected_exception_is_recorded_per_source_and_does_not_abort(self):
        def garbled(method, **params):
            raise ValueError("Expecting value: line 1 column 1")
        recs = bl.run_count(self.root, TODAY, call=garbled)
        self.assertEqual([(r["source"], r["status"], r["note"]) for r in recs], [
            ("bing_webmaster_api", "error", "bing_webmaster_api failed: ValueError"),
            ("bing_crawl_stats", "error", "bing_crawl_stats failed: ValueError")])

    def test_ok_record_without_metrics_is_refused(self):
        with self.assertRaises(ValueError):
            bl.record(self.root, {"date": "2026-10-03", "source": "s", "site": "example.org", "status": "ok"})
        with self.assertRaises(ValueError):
            bl.record(self.root, {"date": "2026-10-03", "source": "s", "site": "example.org",
                                  "status": "error", "metrics": {"referring_domains": 0}})

    def test_same_day_rerun_replaces_and_other_days_append(self):
        for day, n in (("2026-10-03", 1), ("2026-10-03", 2), ("2026-10-10", 3)):
            bl.record(self.root, {"date": day, "source": "bing_webmaster_api", "site": "example.org",
                                  "status": "ok", "metrics": {"referring_domains": n}})
        recs = self.history()["records"]
        self.assertEqual([(r["date"], r["metrics"]["referring_domains"]) for r in recs],
                         [("2026-10-03", 2), ("2026-10-10", 3)])
        self.assertEqual(bl.latest_ok(recs, "bing_webmaster_api")["date"], "2026-10-10")

    def test_check_writes_ledger_and_a_ledger_record(self):
        d = self.root
        (d / "ledger.json").write_text(json.dumps({"entries": [
            entry(), {**entry(), "id": "y", "page_url": "https://other.org/"}]}), encoding="utf-8")
        fetch = lambda url: page(DOFOLLOW_PAGE if "example" in url else NO_LINK_PAGE)(url)
        counts = bl.run_check(self.root, TODAY, fetch)
        self.assertEqual((counts["live"], counts["promised"], counts["record_status"]), (1, 1, "ok"))
        rec = self.history()["records"][0]
        self.assertEqual((rec["source"], rec["metrics"]["referring_domains"]), ("backlink_ledger", 1))
        statuses = [e["status"] for e in json.loads((d / "ledger.json").read_text(encoding="utf-8"))["entries"]]
        self.assertEqual(statuses, ["live", "promised"])

    def test_ledger_record_is_an_error_when_no_page_could_be_fetched(self):
        d = self.root
        (d / "ledger.json").write_text(json.dumps({"site": "example.org", "entries": [entry(status="live")]}), encoding="utf-8")
        counts = bl.run_check(self.root, TODAY, failure())
        self.assertEqual(counts["record_status"], "error")
        rec = self.history()["records"][0]
        self.assertEqual(rec["status"], "error")
        self.assertNotIn("metrics", rec)
        statuses = [e["status"] for e in json.loads((d / "ledger.json").read_text(encoding="utf-8"))["entries"]]
        self.assertEqual(statuses, ["live"])

    def test_cli_exits_nonzero_when_the_ledger_check_failed(self):
        from unittest import mock
        d = self.root
        (d / "ledger.json").write_text(json.dumps({"site": "example.org", "entries": [entry(status="live")]}), encoding="utf-8")
        with mock.patch.object(bl, "fetch_page", failure()):
            self.assertEqual(bl.main(["check", "--dir", str(self.root), "--date", "2026-10-03"]), 1)
        with mock.patch.object(bl, "fetch_page", page(DOFOLLOW_PAGE)):
            self.assertEqual(bl.main(["check", "--dir", str(self.root), "--date", "2026-10-03"]), 0)

    def test_duplicate_ledger_ids_are_refused(self):
        d = self.root
        (d / "ledger.json").write_text(json.dumps({"entries": [entry(), entry()]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ids must be unique"):
            bl.run_check(self.root, TODAY, page(DOFOLLOW_PAGE))


class GscExport(unittest.TestCase):
    def test_top_linking_sites_export(self):
        text = "﻿Site,Linking pages,Target pages\ncode.example,4,1\nwww.directory.example,1,1\ndirectory.example,2,1\n"
        self.assertEqual(bl.parse_gsc_top_linking_sites(text),
                         {"referring_domains": 2, "linking_pages": 7})

    def test_empty_export_raises_rather_than_recording_zero(self):
        with self.assertRaises(ValueError):
            bl.parse_gsc_top_linking_sites("Site,Linking pages\n")
        with self.assertRaises(ValueError):
            bl.parse_gsc_top_linking_sites("Site,Linking pages\ncode.example,-3\n")

    def test_export_without_a_linking_pages_column_is_refused(self):
        with self.assertRaises(ValueError):
            bl.parse_gsc_top_linking_sites("Site,Target pages\ncode.example,4\n")

    def test_non_numeric_count_is_refused(self):
        with self.assertRaises(ValueError):
            bl.parse_gsc_top_linking_sites("Site,Linking pages\ncode.example,\n")

    def test_unrecognised_header_raises(self):
        with self.assertRaises(ValueError):
            bl.parse_gsc_top_linking_sites("Query,Clicks\nfoo,1\n")


class Summary(unittest.TestCase):
    def test_failed_latest_run_is_shown_as_failed_not_zero(self):
        history = {"records": [
            {"date": "2026-09-26", "source": "bing_webmaster_api", "site": "example.org", "status": "ok",
             "metrics": {"backlinks": 4, "referring_domains": 2, "target_pages": 1}},
            {"date": "2026-10-03", "source": "bing_webmaster_api", "site": "example.org", "status": "error",
             "note": "Bing GetLinkCounts HTTP 500"}]}
        text = bl.render_summary(history, {"entries": []}, TODAY)
        row = next(l for l in text.splitlines() if l.startswith("| Bing Webmaster Tools API"))
        self.assertIn("latest run failed: Bing GetLinkCounts HTTP 500; last good reading 2026-09-26", row)
        self.assertNotIn("| 0 |", row)

    def test_overdue_promise_is_flagged(self):
        text = bl.render_summary({"records": []}, {"entries": [entry(promised_on="2026-09-18")]}, TODAY)
        self.assertIn("overdue (15d)", text)


class Hardening(unittest.TestCase):
    def test_lookalike_hosts_inside_script_data_are_not_our_links(self):
        html = ('<script>var a = "https://notexample.org/x"; var b = "https://example.org.evil.example/y";'
                ' var c = "https:' + BS + '/' + BS + '/notexample.org' + BS + '/z";</script>')
        got = bl.parse_links(html, "https://example.com/p")
        self.assertEqual(got["links"], [])
        self.assertEqual(got["data_links"], [])

    def test_null_status_counts_as_promised_and_unknown_status_is_a_clean_error(self):
        text = bl.render_summary({"records": []}, {"entries": [entry(status=None)]}, TODAY)
        self.assertIn("1 entries: 0 live, 1 promised, 0 lost.", text)
        with self.assertRaisesRegex(ValueError, "unknown status 'pending'"):
            bl.render_summary({"records": []}, {"entries": [entry(status="pending")]}, TODAY)
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "ledger.json").write_text(json.dumps(
                {"site": "example.org", "entries": [entry(status="pending")]}), encoding="utf-8")
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", TODAY.isoformat()]), 1)
            self.assertFalse((Path(tmp) / "summary.md").exists())

    def test_pipe_in_a_found_href_or_label_cannot_split_the_summary_row(self):
        html = '<a href="https://example.org/a|b">x</a>'
        checked = bl.check_entry(entry(label="Partner | press"), TODAY, page(html))
        text = bl.render_summary({"records": []}, {"entries": [checked]}, TODAY)
        row = next(line for line in text.splitlines() if line.startswith("| live"))
        self.assertEqual(row.count("|"), 7)
        self.assertIn("`https://example.org/a%7Cb`", row)
        self.assertIn("[Partner %7C press]", row)

    def test_summary_file_uses_lf_on_every_platform(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "ledger.json").write_text(
                json.dumps({"site": "example.org", "entries": [entry()]}), encoding="utf-8")
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", TODAY.isoformat()]), 0)
            data = (Path(tmp) / "summary.md").read_bytes()
            self.assertIn(b"# Backlinks: example.org\n", data)
            self.assertNotIn(b"\r", data)

    def test_bad_gsc_export_is_a_clean_error_not_a_traceback(self):
        with TemporaryDirectory() as tmp:
            bad = Path(tmp) / "export.csv"
            bad.write_text("Site,Target pages\ncode.example,4\n", encoding="utf-8")
            base = ["import-gsc", "--dir", tmp, "--site", "example.org", "--date", "2026-01-20"]
            self.assertEqual(bl.main([*base[:1], str(bad), *base[1:]]), 1)
            self.assertEqual(bl.main([*base[:1], str(Path(tmp) / "absent.csv"), *base[1:]]), 1)
            self.assertFalse((Path(tmp) / "history.json").exists())


class MalformedInput(unittest.TestCase):
    def test_malformed_hrefs_and_base_on_a_page_are_skipped_not_fatal(self):
        html = ('<base href="http://[x"><a href="https://[oops">bad</a>'
                '<a href="https://example.org/ok">good</a>'
                '<script>var u = "https://example.org/data";</script>')
        got = bl.parse_links(html, "https://example.com/p")
        self.assertEqual([link["href"] for link in got["links"]], ["https://example.org/ok"])
        out = bl.check_entry(entry(), TODAY, page(html))
        self.assertEqual(out["status"], "live")

    def test_page_the_parser_cannot_read_is_a_recorded_failure_not_a_crash(self):
        from unittest import mock
        with mock.patch.object(bl, "parse_links", side_effect=AssertionError("unexpected '[' char")):
            for status in ("promised", "live"):
                out = bl.check_entry(entry(status=status), TODAY, page("<![1]>"))
                self.assertEqual(out["status"], status)
                self.assertEqual(out["last_check"]["error"], "page could not be parsed: AssertionError")
                self.assertIsNone(out["last_check"]["found"])
        # Whatever this Python's parser does with the markup, the entry is still checked.
        out = bl.check_entry(entry(), TODAY, page('<![1]><![foo[ x ]]><a href="https://example.org/">x</a>'))
        self.assertIn(out["status"], ("live", "promised"))

    def test_pipes_in_evidence_and_who_declined_cannot_split_the_row(self):
        e = entry(evidence="https://mail.example/t?a|b",
                  no_follow_up={"date": "2026-01-10", "by": "Sam | Jo", "reason": "x"})
        row = next(line for line in bl.render_summary({"records": []}, {"entries": [e]}, TODAY).splitlines()
                   if line.startswith("| promised"))
        self.assertEqual(row.count("|"), 7)

    def test_page_url_that_is_not_http_is_a_recorded_failure(self):
        for bad in ("partner.example/press", "ftp://partner.example/x", "http://[x"):
            with self.subTest(page_url=bad):
                got = bl.fetch_page(bad)
                self.assertEqual(got["error"], "page_url is not an http(s) URL")
                out = bl.check_entry(entry(status="live", page_url=bad), TODAY)
                self.assertEqual(out["status"], "live")
                self.assertEqual(out["last_check"]["error"], "page_url is not an http(s) URL")

    def test_one_bad_entry_does_not_block_the_others(self):
        with TemporaryDirectory() as tmp:
            entries = [entry(id="bad", page_url="partner.example/press"),
                       entry(id="good", page_url="https://example.com/good")]
            (Path(tmp) / "ledger.json").write_text(
                json.dumps({"site": "example.org", "entries": entries}), encoding="utf-8")
            from unittest import mock
            real = bl.fetch_page
            with mock.patch.object(bl, "fetch_page",
                                   lambda url: page(DOFOLLOW_PAGE)(url) if url.startswith("https") else real(url)):
                counts = bl.run_check(Path(tmp), TODAY)
            self.assertEqual((counts["live"], counts["promised"]), (1, 1))

    def test_malformed_ledgers_and_dates_exit_1_without_a_traceback(self):
        cases = ['{"site": "example.org", "entries": [{"id": "x"},]}',          # trailing comma
                 '{"site": "example.org", "entries": {"id": "x"}}',             # entries not a list
                 '{"site": "example.org", "entries": [{"label": "no id"}]}',
                 '{"site": "example.org", "entries": [{"id": "x", "page_url": 123}]}',
                 '{"site": "example.org", "entries": [{"id": "x"}, {"id": "x"}]}',
                 '{"site": "example.org", "entries": [{"id": "x", "promised_on": "20260105"}]}',
                 '{"site": "example.org", "entries": [{"id": "x", "expected_target": 123}]}',
                 '{"site": 123, "entries": []}',
                 '{"site": "not a host", "entries": []}',
                 '[{"id": "x"}]']
        for content in cases:
            for command in ("summary", "check"):
                with self.subTest(content=content, command=command), TemporaryDirectory() as tmp:
                    (Path(tmp) / "ledger.json").write_text(content, encoding="utf-8")
                    self.assertEqual(bl.main([command, "--dir", tmp, "--date", "2026-01-20"]), 1)
                    self.assertFalse((Path(tmp) / "summary.md").exists())
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "ledger.json").write_text('{"site": "example.org", "entries": []}', encoding="utf-8")
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", "2026-13-01"]), 1)
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", "20260120"]), 1)
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", "2026-01-20"]), 0)

    def test_ledger_without_entries_key_is_an_empty_ledger(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "ledger.json").write_text('{"site": "example.org"}', encoding="utf-8")
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", "2026-01-20"]), 0)
            self.assertIn("0 entries", (Path(tmp) / "summary.md").read_text(encoding="utf-8"))

    def test_http_errors_never_echo_the_key(self):
        from unittest import mock
        from urllib.error import HTTPError
        key = "SECRETKEY123"
        boom = HTTPError(f"https://ssl.bing.com/x?apikey={key}", 403, f"denied for {key}", None, None)
        with mock.patch.object(bl, "urlopen", side_effect=boom):
            with self.assertRaises(bl.BingError) as caught:
                bl.bing_caller(key)("GetLinkCounts", siteUrl="https://example.org/")
        self.assertEqual(str(caught.exception), "Bing GetLinkCounts HTTP 403")

    def test_bing_rows_that_are_not_objects_are_an_error_not_a_crash(self):
        call = lambda m, **p: {"Links": ["not-an-object"], "TotalPages": 1}
        with self.assertRaises(bl.BingError):
            bl.bing_link_metrics(call)


class PostRelease(unittest.TestCase):
    def tearDown(self):
        bl.set_site("example.org")

    def test_ledger_saved_with_a_byte_order_mark_loads(self):
        with TemporaryDirectory() as tmp:
            body = json.dumps({"site": "example.org", "entries": [entry()]})
            (Path(tmp) / "ledger.json").write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", TODAY.isoformat()]), 0)
            self.assertIn("1 entries", (Path(tmp) / "summary.md").read_text(encoding="utf-8"))

    def test_www_site_keeps_www_for_bing_and_folds_it_for_matching(self):
        self.assertEqual(bl.set_site("www.example.org"), "example.org")
        self.assertEqual(bl.bing_site(), "https://www.example.org/")
        got = bl.parse_links('<a href="https://example.org/x">x</a>', "https://example.com/p")
        self.assertEqual(len(got["links"]), 1)
        seen = []
        bl.bing_crawl_inlinks(lambda m, **p: seen.append(p["siteUrl"]) or
                              [{"Date": "/Date(1764460800000)/", "InLinks": 3}])
        self.assertEqual(seen, ["https://www.example.org/"])
        self.assertEqual(bl.set_site("https://Example.org/"), "example.org")
        self.assertEqual(bl.bing_site(), "https://example.org/")

    def test_empty_200_body_is_read_as_no_link(self):
        # Documented limit: only a failed fetch or a non-200 keeps the last state.
        out = bl.check_entry(entry(status="live"), TODAY, page(""))
        self.assertEqual(out["status"], "lost")


class Site(unittest.TestCase):
    def tearDown(self):
        bl.set_site("example.org")

    def test_set_site_accepts_a_host_or_a_url_and_folds_www(self):
        self.assertEqual(bl.set_site("https://www.Example.org/"), "example.org")
        self.assertEqual(bl.set_site("blog.example.org"), "blog.example.org")
        self.assertEqual(bl.bing_site(), "https://blog.example.org/")

    def test_set_site_rejects_values_that_are_not_a_host(self):
        for bad in ("", "   ", "localhost", "example.org/path", "two words.org"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bl.set_site(bad)

    def test_parser_follows_the_configured_site(self):
        bl.set_site("other.example")
        self.assertEqual(bl.parse_links(DOFOLLOW_PAGE, "https://example.com/p")["links"], [])
        got = bl.parse_links('<a href="https://other.example/x">x</a>', "https://example.com/p")
        self.assertEqual([link["href"] for link in got["links"]], ["https://other.example/x"])

    def test_no_site_is_an_error_not_a_default(self):
        bl.TARGET_HOST = None
        with self.assertRaises(RuntimeError):
            bl.parse_links(DOFOLLOW_PAGE, "https://example.com/p")
        with TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                bl.resolve_site(Path(tmp), None)
            self.assertEqual(bl.resolve_site(Path(tmp), "example.net"), "example.net")
            (Path(tmp) / "ledger.json").write_text(
                json.dumps({"site": "example.org", "entries": []}), encoding="utf-8")
            self.assertEqual(bl.resolve_site(Path(tmp), None), "example.org")
            self.assertEqual(bl.resolve_site(Path(tmp), "example.net"), "example.net")


class SingleEntryCheck(unittest.TestCase):
    def _ledger(self, tmp):
        entries = [entry(id="a", page_url="https://example.com/a"),
                   entry(id="b", page_url="https://example.com/b")]
        (Path(tmp) / "ledger.json").write_text(
            json.dumps({"site": "example.org", "entries": entries}), encoding="utf-8")

    def test_only_the_named_entry_is_fetched_and_no_history_is_written(self):
        with TemporaryDirectory() as tmp:
            self._ledger(tmp)
            fetched = []

            def fetcher(url):
                fetched.append(url)
                return page(DOFOLLOW_PAGE)(url)

            counts = bl.run_check(Path(tmp), TODAY, fetcher=fetcher, only_id="b")
            self.assertEqual(fetched, ["https://example.com/b"])
            self.assertEqual(counts["record_status"], "not recorded")
            self.assertFalse((Path(tmp) / "history.json").exists())
            by_id = {e["id"]: e for e in
                     json.loads((Path(tmp) / "ledger.json").read_text(encoding="utf-8"))["entries"]}
            self.assertEqual(by_id["b"]["status"], "live")
            self.assertEqual(by_id["a"]["status"], "promised")
            self.assertNotIn("last_check", by_id["a"])

    def test_unknown_id_stops_the_run(self):
        with TemporaryDirectory() as tmp:
            self._ledger(tmp)
            with self.assertRaises(SystemExit):
                bl.run_check(Path(tmp), TODAY, fetcher=page(DOFOLLOW_PAGE), only_id="missing")


class ExampleLedger(unittest.TestCase):
    """The shipped example is a valid ledger and renders without a network."""

    def test_example_ledger_is_well_formed_and_renders(self):
        ledger = json.loads((ROOT / "examples" / "ledger.json").read_text(encoding="utf-8"))
        self.assertEqual(bl.set_site(ledger["site"]), "example.org")
        ids = [e["id"] for e in ledger["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        for e in ledger["entries"]:
            bl._check_no_follow_up(e)
            self.assertNotIn("status", e, "the example ships unchecked; the first run sets status")
        text = bl.render_summary({"records": []}, ledger, date(2026, 1, 20))
        self.assertIn("# Backlinks: example.org", text)
        self.assertIn(f"{len(ids)} entries: 0 live, {len(ids)} promised, 0 lost.", text)
        self.assertIn("overdue (19d)", text)
        self.assertIn("(no follow-up: Sam, 2026-01-10)", text)


class Cli(unittest.TestCase):
    def tearDown(self):
        bl.set_site("example.org")

    def test_summary_command_writes_the_file_for_the_ledger_site(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "ledger.json").write_text(
                json.dumps({"site": "example.net", "entries": []}), encoding="utf-8")
            self.assertEqual(bl.main(["summary", "--dir", tmp, "--date", "2026-01-20"]), 0)
            text = (Path(tmp) / "summary.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# Backlinks: example.net\n"))

    def test_summary_ignores_history_for_another_site(self):
        history = {"records": [
            {"date": "2026-01-01", "source": "gsc_manual_export", "site": "elsewhere.example",
             "status": "ok", "metrics": {"referring_domains": 99, "linking_pages": 400}}]}
        text = bl.render_summary(history, {"entries": []}, TODAY)
        self.assertNotIn("99", text)
        self.assertIn("never recorded", text)


if __name__ == "__main__":
    unittest.main()
