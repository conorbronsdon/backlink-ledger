#!/usr/bin/env python3
"""
backlink_ledger.py -- backlink counts for one site, plus a ledger that
verifies every link you were promised or told is live.

Two questions, kept apart on purpose:

1. HOW MANY sites link to us?  (`count`)
   Free sources only, one dated record per source in history.json. Sources
   are never summed or blended:
     - bing_webmaster_api : Bing Webmaster Tools GetLinkCounts + GetUrlLinks
                            (backlinks, referring domains, target pages)
     - bing_crawl_stats   : Bing GetCrawlStats "InLinks" (Bing's own crawl
                            figure; undocumented definition, likely includes
                            internal links -- NOT a backlink count)
     - gsc_manual_export  : Google Search Console "Top linking sites" CSV,
                            exported by hand (`import-gsc`). The Search
                            Console API has no Links endpoint.
     - backlink_ledger    : referring domains verified by this tool (below)
   A source that fails records status "error" with NO metrics -- a broken
   reader must never look like a real zero.

2. DID THE PROMISED LINK ACTUALLY GO UP?  (`check`)
   ledger.json lists every link someone promised or told you is live. The
   checker fetches each page and looks for an <a href> to your site,
   recording the exact URL linked, rel (dofollow vs nofollow/ugc/sponsored),
   HTTP status and date. States:
     promised -> live (verified) -> lost
   A page that cannot be fetched keeps its state (fetch failure is not "lost").
   A promise not live 14 days after `promised_on` is flagged overdue, unless
   the entry carries `no_follow_up`: those are never overdue.

`run` does both and regenerates summary.md (AUTO-GENERATED -- never
hand-edit; edit the human fields in ledger.json instead).

The Bing key is read in-process from BING_WEBMASTER_API_KEY, or from the file
named by BING_WEBMASTER_API_KEY_FILE, and is never printed, logged or written.

Usage:
  python backlink_ledger.py run              # count + check + summary
  python backlink_ledger.py count
  python backlink_ledger.py check [--id ENTRY_ID]
  python backlink_ledger.py import-gsc FILE.csv --date YYYY-MM-DD
  python backlink_ledger.py summary
Options: --dir DIR (default ./backlinks), --site HOST (default: the ledger's
"site" field). Standard library only. Python 3.10+.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import Request, urlopen

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

__version__ = "0.1.0"

DEFAULT_DIR = Path("backlinks")
# The site whose backlinks are tracked. Set once per run by set_site(), from
# the ledger's "site" field or --site. Functions that take target=None use it.
TARGET_HOST: str | None = None
# The host exactly as configured (www kept). Bing verifies www and non-www as
# separate properties, so its siteUrl must match what the owner registered.
SITE_AS_GIVEN: str | None = None
BING_API = "https://ssl.bing.com/webmaster/api.svc/json/"
OVERDUE_DAYS = 14
MAX_BING_PAGES = 50          # GetLinkCounts / GetUrlLinks pagination cap
MAX_PAGE_BYTES = 5_000_000
NOT_FOLLOWED_RELS = ("nofollow", "ugc", "sponsored")
STATES = ("promised", "live", "lost")
DATA_LINK_KIND = "in page data, rendered by JS (rel unknown)"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/129.0 Safari/537.36 backlink-ledger")


def set_site(site: str) -> str:
    """Set the tracked site from a host or URL ("example.org", "https://www.example.org/")."""
    global TARGET_HOST, SITE_AS_GIVEN
    text = (site or "").strip()
    host = registrable_host(text)
    if not host or "." not in host or any(c in host for c in "/ :?#@"):
        raise ValueError(f"not a site host: {site!r}")
    given = (urlsplit(text).hostname if "://" in text else text) or host
    given = given.lower().rstrip(".")
    TARGET_HOST = host
    SITE_AS_GIVEN = given if registrable_host(given) == host else host
    return host


def _target(target: str | None = None) -> str:
    target = target or TARGET_HOST
    if not target:
        raise RuntimeError("no site set: call set_site() or pass target")
    return target


def bing_site() -> str:
    _target()
    return f"https://{SITE_AS_GIVEN or TARGET_HOST}/"


def data_dir(root: Path) -> Path:
    return Path(root)


# --------------------------------------------------------------------------
# Link parsing
# --------------------------------------------------------------------------

def is_target_host(host: str, target: str | None = None) -> bool:
    target = _target(target)
    host = (host or "").lower().rstrip(".")
    return host == target or host.endswith("." + target)


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self.base_href: str | None = None
        self.robots: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script":
            self._in_script = True
            self.scripts.append("")
        if tag == "a" and "href" in a:
            self.anchors.append((a["href"].strip(), a.get("rel", "")))
        elif tag == "base" and a.get("href") and self.base_href is None:
            self.base_href = a["href"].strip()
        elif tag == "meta" and a.get("name", "").lower() in ("robots", "googlebot"):
            self.robots.append(a.get("content", "").lower())

    def handle_startendtag(self, tag, attrs):
        if tag != "script":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        # Script bodies only: hydration payloads. Comments go to
        # handle_comment (ignored) and attributes like <img src> never get here.
        if self._in_script:
            self.scripts[-1] += data


def parse_links(html: str, page_url: str, target: str | None = None) -> dict:
    """Return every <a href> on the page that points at the target host.

    Each link records the absolute href, its rel tokens and whether it passes
    as followed. A page-level <meta name="robots" content="nofollow"> makes
    every link on it unfollowed, so that is reported separately.
    """
    target = _target(target)
    parser = _AnchorParser()
    parser.feed(html)
    parser.close()
    base = page_url
    if parser.base_href:
        try:
            base = urljoin(page_url, parser.base_href)
        except ValueError:  # a malformed <base>; fall back to the page's own URL
            base = page_url
    page_nofollow = any("nofollow" in c or "none" in [t.strip() for t in c.split(",")]
                        for c in parser.robots)
    links, seen = [], set()
    for href, rel in parser.anchors:
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        try:
            absolute = urljoin(base, href)
            parts = urlsplit(absolute)
            hostname = parts.hostname or ""
        except ValueError:  # e.g. "https://[oops": not a link to anyone
            continue
        if parts.scheme not in ("http", "https") or not is_target_host(hostname, target):
            continue
        # Google reads rel as a space- or comma-separated list; splitting on spaces
        # alone would report rel="nofollow,ugc" as dofollow.
        rel_tokens = sorted({t for t in re.split(r"[\s,]+", rel.lower()) if t})
        key = (absolute, tuple(rel_tokens))
        if key in seen:
            continue
        seen.add(key)
        unfollowed = [t for t in rel_tokens if t in NOT_FOLLOWED_RELS]
        links.append({
            "href": absolute,
            "rel": rel_tokens,
            "follow": not unfollowed and not page_nofollow,
        })
    anchored = {link["href"] for link in links}
    data_links = sorted({u for script in parser.scripts for u in data_urls(script, target)
                         if u not in anchored})
    return {"links": links, "page_nofollow": page_nofollow, "data_links": data_links}


def data_urls(html: str, target: str | None = None) -> list[str]:
    """URLs to the target inside a <script> body (parse_links passes only those).

    JS-hydrated sites (many press and newsroom pages) ship the
    card list as a JSON payload and build the <a> in the browser, so the server
    HTML has the URL but no anchor. Those are reported as a separate, weaker
    kind of evidence: the URL is published, but its rel cannot be read.
    """
    target = _target(target)
    # Matches plain and JSON-escaped forms: "https://x", "https:\/\/x", and an
    # escaped ampersand (backslash + u0026) inside the query string.
    esc_slash, esc_amp = "\\/", "\\" + "u0026"
    pattern = re.compile(
        r"https?:(?:\\?/){2}(?:[a-z0-9-]+\.)*" + re.escape(target)
        + "(?:" + re.escape(esc_amp) + "|" + re.escape(esc_slash)
        + r"""|[^\s"'<>\)\]])*""", re.I)
    out = []
    for m in pattern.finditer(html):
        url = (m.group(0).replace(esc_slash, "/").replace(esc_amp, "&")
               .replace("&amp;", "&").rstrip(".,;" + chr(92)))
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            continue
        if is_target_host(host, target):
            out.append(url)
    return out


def link_kind(links: list[dict]) -> str | None:
    """Summarise a page's links to us: dofollow beats any unfollowed variant."""
    if not links:
        return None
    if any(link["follow"] for link in links):
        return "dofollow"
    rels = sorted({t for link in links for t in link["rel"] if t in NOT_FOLLOWED_RELS})
    return "/".join(rels) if rels else "nofollow (page meta robots)"


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def fetch_page(url: str, timeout: int = 30) -> dict:
    """GET a page. Never raises for HTTP/network failure; returns the outcome."""
    try:
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("not an http(s) URL")
        req = Request(url, headers={"User-Agent": USER_AGENT,
                                    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                                    "Accept-Language": "en-US,en;q=0.8"})
    except ValueError:
        return {"http_status": None, "final_url": url if isinstance(url, str) else None, "html": None,
                "truncated": False, "error": "page_url is not an http(s) URL"}
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_PAGE_BYTES + 1)
            charset = resp.headers.get_content_charset() or "utf-8"
            return {"http_status": resp.status, "final_url": resp.geturl(),
                    "html": raw[:MAX_PAGE_BYTES].decode(charset, errors="replace"),
                    "truncated": len(raw) > MAX_PAGE_BYTES, "error": None}
    except HTTPError as e:
        return {"http_status": e.code, "final_url": url, "html": None,
                "truncated": False, "error": f"HTTP {e.code}"}
    except (URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        return {"http_status": None, "final_url": url, "html": None,
                "truncated": False, "error": f"unreachable: {reason}"[:200]}
    except Exception as e:  # bad charset, truncated body, protocol errors
        return {"http_status": None, "final_url": url, "html": None,
                "truncated": False, "error": f"fetch failed: {type(e).__name__}"}


# --------------------------------------------------------------------------
# Ledger
# --------------------------------------------------------------------------

def load_json(path: Path, default):
    if not path.exists():
        return default
    # utf-8-sig: Windows editors and PowerShell 5.1 save JSON with a BOM.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, obj) -> None:
    # Atomic: a crash mid-write must leave the old file, never a truncated one
    # for the next run to fail on. UTF-8 with LF line endings on every platform.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _as_date(value) -> date | None:
    """A YYYY-MM-DD date (a trailing time is ignored). Other forms that newer
    Pythons accept, such as 20260105, are refused so every version agrees."""
    if not value:
        return None
    text = str(value)[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(f"not a YYYY-MM-DD date: {value!r}")
    return date.fromisoformat(text)


def validate_ledger(ledger) -> list[dict]:
    """Entries of a well-formed ledger, or a ValueError naming the problem."""
    if not isinstance(ledger, dict) or not isinstance(ledger.get("entries", []), list):
        raise ValueError('ledger.json must be an object with an "entries" list')
    entries = ledger.get("entries", [])
    ids = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            raise ValueError("every ledger entry needs a string id")
        ids.append(entry["id"])
        for field in ("page_url", "expected_target"):
            if entry.get(field) is not None and not isinstance(entry[field], str):
                raise ValueError(f"ledger entry {entry['id']!r}: {field} must be a string or null")
        entry_status(entry)
        _check_no_follow_up(entry)
        _as_date(entry.get("promised_on"))
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"ledger ids must be unique; repeated: {dupes}")
    return entries


def check_entry(entry: dict, today: date, fetcher=fetch_page) -> dict:
    """Check one ledger entry and return the updated entry (input untouched).

    State rules (the whole point of the ledger):
      - 200 with a link to us            -> live (first_verified_live kept)
      - 200 without one, was live        -> lost
      - 200 without one, never live      -> stays promised
      - fetch failed / non-200 / no URL  -> state unchanged; failure recorded
    """
    entry = json.loads(json.dumps(entry))  # deep copy
    prior = entry.get("status") or "promised"
    if prior not in STATES:
        raise ValueError(f"ledger entry {entry.get('id')!r} has unknown status {prior!r}")
    _check_no_follow_up(entry)
    result = {"date": today.isoformat(), "http_status": None, "final_url": None,
              "found": None, "link_kind": None, "links": [], "error": None}

    page_url = entry.get("page_url")
    if not page_url:
        result["error"] = "no page URL recorded yet; nothing to fetch"
    else:
        got = fetcher(page_url)
        result["http_status"] = got.get("http_status")
        result["final_url"] = got.get("final_url")
        if got.get("error") or got.get("http_status") != 200 or got.get("html") is None:
            result["error"] = got.get("error") or f"HTTP {got.get('http_status')}"
        else:
            try:
                parsed = parse_links(got["html"], got.get("final_url") or page_url)
            except Exception as e:  # html.parser asserts on some markup before Python 3.13
                parsed = None
                result["error"] = f"page could not be parsed: {type(e).__name__}"
            if parsed is None:
                pass
            elif parsed["links"]:
                result["links"] = parsed["links"]
                result["found"] = True
                result["evidence_type"] = "anchor"
                result["link_kind"] = link_kind(parsed["links"])
            elif parsed["data_links"]:
                result["links"] = [{"href": u, "rel": [], "follow": None}
                                   for u in parsed["data_links"]]
                result["found"] = True
                result["evidence_type"] = "page_data"
                result["link_kind"] = DATA_LINK_KIND
            else:
                result["found"] = False
            expected = (entry.get("expected_target") or "").split("?")[0]
            if expected and result["found"] is not None:
                result["expected_target_found"] = any(
                    link["href"].split("?")[0].startswith(expected) for link in result["links"])
            if got.get("truncated"):
                result["error"] = "page truncated at 5 MB; a missing link may be past the cut"

    new = prior
    if result["found"] is True:
        new = "live"
        entry.setdefault("first_verified_live", today.isoformat())
        entry["last_verified_live"] = today.isoformat()
        # Survives later failed checks, which overwrite last_check.
        entry["last_live_evidence"] = {k: result.get(k) for k in
                                       ("date", "link_kind", "evidence_type", "links")}
    elif result["found"] is False and not (result["error"] or "").startswith("page truncated"):
        new = "lost" if prior in ("live", "lost") else "promised"

    if new != prior:
        entry.setdefault("transitions", []).append(
            {"date": today.isoformat(), "from": prior, "to": new})
    entry["status"] = new
    entry["last_check"] = result
    return entry


def _check_no_follow_up(entry: dict) -> None:
    """`no_follow_up` is absent, `false`/`null` (not declined), `true` (hand-edit
    shorthand), or a dict with a date (YYYY-MM-DD), who declined (`by`) and why
    (`reason`). Anything else is a malformed hand edit and stops the run, like an
    unknown status does, rather than silently hiding an overdue follow-up."""
    nf = entry.get("no_follow_up")
    if nf is None or nf is True or nf is False:  # identity: 0 and 1 are malformed
        return
    bad = not isinstance(nf, dict) or not all(
        isinstance(nf.get(k), str) and nf[k].strip() for k in ("date", "by", "reason"))
    if not bad:
        try:  # fromisoformat alone also takes 20261125 and 2026-W48-3
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", nf["date"]):
                raise ValueError(nf["date"])
            date.fromisoformat(nf["date"])
        except ValueError:
            bad = True
    if bad:
        raise ValueError(f"ledger entry {entry.get('id')!r} has a malformed no_follow_up {nf!r}: "
                         "use true, or {\"date\": \"YYYY-MM-DD\", \"by\": ..., \"reason\": ...}")


def follow_up_declined(entry: dict) -> bool:
    """The owner decided not to chase this link (`no_follow_up` set). The entry is
    still checked, and still counts if the link goes up on its own, but it is
    never overdue, so nothing drafts a follow-up for it."""
    return bool(entry.get("no_follow_up"))


def is_overdue(entry: dict, today: date) -> bool:
    promised = _as_date(entry.get("promised_on"))
    return (entry_status(entry) == "promised" and promised is not None
            and not follow_up_declined(entry)
            and (today - promised).days > OVERDUE_DAYS)


def entry_status(entry: dict) -> str:
    """The entry's state; absent or null means promised, anything unknown stops the run."""
    status = entry.get("status") or "promised"
    if status not in STATES:
        raise ValueError(f"ledger entry {entry.get('id')!r} has unknown status {status!r}")
    return status


def ledger_counts(entries: list[dict], today: date) -> dict:
    counts = {s: 0 for s in STATES}
    for e in entries:
        counts[entry_status(e)] += 1
    # Only links seen on THIS check count toward the domain figures. A live
    # entry whose page could not be fetched keeps its state but is reported
    # as unverified rather than counted on old evidence.
    verified = [e for e in entries if e.get("status") == "live" and e.get("page_url")
                and (e.get("last_check") or {}).get("found") is True]
    live_domains = {registrable_host(e["page_url"]) for e in verified}
    dofollow_domains = {registrable_host(e["page_url"]) for e in verified
                        if e["last_check"].get("link_kind") == "dofollow"}
    return {**counts,
            "total": len(entries),
            "overdue": sum(is_overdue(e, today) for e in entries),
            "live_unverified_this_check": counts["live"] - len(verified),
            "live_referring_domains": len(live_domains),
            "live_dofollow_referring_domains": len(dofollow_domains)}


def run_check(root: Path, today: date, fetcher=None, only_id: str | None = None) -> dict:
    """Check every ledger entry, or just `only_id`.

    A single-entry check updates that entry and the summary but writes no
    history record: the referring-domain figure is only recorded when every
    entry was read on the same run.
    """
    path = data_dir(root) / "ledger.json"
    ledger = load_json(path, None)
    if ledger is None:
        raise SystemExit(f"missing {path}; nothing to check")
    ids = [e["id"] for e in validate_ledger(ledger)]
    if only_id is not None:
        if only_id not in ids:
            raise SystemExit(f"no ledger entry with id {only_id!r}")
        ledger["entries"] = [check_entry(e, today, fetcher or fetch_page) if e["id"] == only_id else e
                             for e in ledger["entries"]]
        write_json(path, ledger)
        return {**ledger_counts(ledger["entries"], today), "record_status": "not recorded"}
    ledger["entries"] = [check_entry(e, today, fetcher or fetch_page) for e in ledger["entries"]]
    write_json(path, ledger)
    counts = ledger_counts(ledger["entries"], today)
    fetchable = [e for e in ledger["entries"] if e.get("page_url")]
    reached = [e for e in fetchable if e["last_check"].get("http_status") == 200]
    rec = {"date": today.isoformat(), "source": "backlink_ledger", "site": _target()}
    if fetchable and not reached:
        # Nothing could be fetched (network down?): no figure, not a zero.
        rec.update(status="error", note=f"none of {len(fetchable)} ledger pages could be fetched")
    else:
        rec.update(status="ok", metrics={
            "referring_domains": counts["live_referring_domains"],
            "dofollow_referring_domains": counts["live_dofollow_referring_domains"],
            "promised": counts["promised"], "live": counts["live"],
            "live_unverified_this_check": counts["live_unverified_this_check"],
            "lost": counts["lost"], "overdue": counts["overdue"]})
    record(root, rec)
    return {**counts, "record_status": rec["status"]}


# --------------------------------------------------------------------------
# Counts history
# --------------------------------------------------------------------------

def registrable_host(url_or_host: str) -> str:
    """Host without a leading www. (no public-suffix list; good enough to
    collapse www/non-www, and stated as such in the docs)."""
    host = urlsplit(url_or_host).hostname if "://" in url_or_host else url_or_host
    host = (host or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def record(root: Path, rec: dict) -> None:
    """Upsert one (date, source, site) record. Same-day reruns replace."""
    if rec.get("status") == "ok" and not rec.get("metrics"):
        raise ValueError("an ok record must carry metrics")
    if rec.get("status") != "ok" and rec.get("metrics"):
        raise ValueError("a failed record must not carry metrics (no fake zeros)")
    path = data_dir(root) / "history.json"
    hist = load_json(path, {"schema": 1, "records": []})
    key = (rec["date"], rec["source"], rec["site"])
    hist["records"] = [r for r in hist["records"]
                       if (r["date"], r["source"], r["site"]) != key] + [rec]
    hist["records"].sort(key=lambda r: (r["date"], r["source"], r["site"]))
    write_json(path, hist)


def latest_ok(records: list[dict], source: str) -> dict | None:
    ok = [r for r in records if r["source"] == source and r.get("status") == "ok"]
    return max(ok, key=lambda r: r["date"]) if ok else None


def get_bing_key() -> str:
    """BING_WEBMASTER_API_KEY, or the file named by BING_WEBMASTER_API_KEY_FILE."""
    key = os.environ.get("BING_WEBMASTER_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("BING_WEBMASTER_API_KEY_FILE", "").strip()
    if not key_file:
        return ""
    try:
        return Path(key_file).expanduser().read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


class BingError(Exception):
    pass


def bing_caller(api_key: str):
    """Return call(method, **params) -> the response's "d" payload.

    Every error message is fixed text plus a status code or exception type
    name, never the exception's own text: transport errors can echo the
    request URL, and the URL carries the API key.
    """
    def call(method: str, **params):
        query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items())
        url = f"{BING_API}{method}?apikey={quote(api_key, safe='')}&{query}"
        try:
            with urlopen(Request(url, headers={"User-Agent": "backlink-ledger"}), timeout=60) as r:
                body = json.load(r)
        except HTTPError as e:
            raise BingError(f"Bing {method} HTTP {int(e.code)}") from None
        except Exception as e:  # URLError, timeouts, bad JSON: type name only
            raise BingError(f"Bing {method} failed: {type(e).__name__}") from None
        if not isinstance(body, dict) or "d" not in body:
            raise BingError(f"Bing {method} returned no 'd' payload")
        return body["d"]
    return call


def _int_field(row: dict, field: str, method: str) -> int:
    value = row.get(field) if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BingError(f"Bing {method} returned a non-integer {field}")
    return value


def _paged(call, method: str, key: str, **params) -> list:
    """Collect every page or raise. A capped, null or shapeless response is an
    error, never a short (lower but plausible) count."""
    rows, page, total = [], 0, None
    while total is None or page < total:
        d = call(method, page=page, **params)
        if not isinstance(d, dict) or not isinstance(d.get(key), list):
            raise BingError(f"Bing {method} returned an unexpected shape")
        page_total = _int_field(d, "TotalPages", method)
        if total is None:
            total = page_total
            if total > MAX_BING_PAGES:
                raise BingError(f"Bing {method} has {total} pages, over the {MAX_BING_PAGES}-page cap")
        elif page_total != total:
            raise BingError(f"Bing {method} changed TotalPages mid-collection ({total} -> {page_total})")
        rows.extend(d[key])
        page += 1
        if total == 0:
            break
    if total == 0 and rows:
        raise BingError(f"Bing {method} returned rows with TotalPages 0")
    return rows


def bing_link_metrics(call, site: str | None = None) -> dict:
    """Backlinks, referring domains and linked target pages from Bing.

    GetLinkCounts lists OUR pages with an inbound-link count each; GetUrlLinks
    lists the linking source URLs for one of our pages. Referring domains are
    the distinct source hosts across every target page.
    """
    site = site or bing_site()
    targets = _paged(call, "GetLinkCounts", "Links", siteUrl=site)
    backlinks = 0
    sources = set()
    for t in targets:
        backlinks += _int_field(t, "Count", "GetLinkCounts")
        if not isinstance(t, dict) or not isinstance(t.get("Url"), str) or not t["Url"]:
            raise BingError("Bing GetLinkCounts row has no Url")
        for d in _paged(call, "GetUrlLinks", "Details", siteUrl=site, link=t["Url"]):
            src = d.get("Url") if isinstance(d, dict) else None
            if not isinstance(src, str) or not src:
                raise BingError("Bing GetUrlLinks row has no Url")
            host = registrable_host(src)
            if host and not is_target_host(host):
                sources.add(host)
    return {"backlinks": backlinks, "referring_domains": len(sources),
            "target_pages": len(targets)}


def _bing_date(value: str) -> str | None:
    m = re.search(r"/Date\((\d+)", value if isinstance(value, str) else "")
    if not m:
        return None
    return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date().isoformat()


def bing_crawl_inlinks(call, site: str | None = None) -> dict:
    site = site or bing_site()
    rows = call("GetCrawlStats", siteUrl=site)
    if not isinstance(rows, list):
        raise BingError("Bing GetCrawlStats returned an unexpected shape")
    dated = [(r, _bing_date(r.get("Date"))) for r in rows
             if isinstance(r, dict) and "InLinks" in r]
    dated = [x for x in dated if x[1]]
    if not dated:
        raise BingError("Bing GetCrawlStats returned no dated InLinks rows")
    row, as_of = max(dated, key=lambda x: x[1])
    return {"inlinks": _int_field(row, "InLinks", "GetCrawlStats"), "as_of": as_of}


def run_count(root: Path, today: date, call=None) -> list[dict]:
    out = []
    if call is None:
        key = get_bing_key()
        call = bing_caller(key) if key else None
    for source, fn in (("bing_webmaster_api", bing_link_metrics),
                       ("bing_crawl_stats", bing_crawl_inlinks)):
        rec = {"date": today.isoformat(), "source": source, "site": _target()}
        if call is None:
            rec.update(status="error", note="no Bing key (BING_WEBMASTER_API_KEY or BING_WEBMASTER_API_KEY_FILE)")
        else:
            try:
                metrics = fn(call)
                as_of = metrics.pop("as_of", None)
                rec.update(status="ok", metrics=metrics)
                if as_of:
                    rec["as_of"] = as_of
            except BingError as e:
                rec.update(status="error", note=str(e))
            except Exception as e:  # never let one source abort the run; no message (could echo a URL)
                rec.update(status="error", note=f"{source} failed: {type(e).__name__}")
        record(root, rec)
        out.append(rec)
    return out


# --------------------------------------------------------------------------
# Google Search Console manual export
# --------------------------------------------------------------------------

def parse_gsc_top_linking_sites(text: str) -> dict:
    """Parse GSC Links > Top linking sites > Export (CSV).

    Requires a header containing "site" and one containing "linking pages";
    every row must carry a whole-number count. Anything else raises rather
    than recording a wrong or zero figure.
    """
    rows = list(csv.reader(io.StringIO(text.lstrip(chr(0xFEFF)))))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("GSC export has no data rows")
    header = [h.strip().lower() for h in rows[0]]
    site_col = next((i for i, h in enumerate(header) if "site" in h), None)
    count_col = next((i for i, h in enumerate(header) if "linking pages" in h), None)
    if site_col is None or count_col is None:
        raise ValueError(f"GSC export header not recognised (need site + linking pages): {rows[0]}")
    domains, links = set(), 0
    for n, r in enumerate(rows[1:], start=2):
        site = r[site_col].strip() if site_col < len(r) else ""
        raw = r[count_col].strip().replace(",", "") if count_col < len(r) else ""
        if not site or not raw.isdigit():
            raise ValueError(f"GSC export row {n} lacks a site or a whole-number linking-pages count")
        domains.add(registrable_host(site))
        links += int(raw)
    return {"referring_domains": len(domains), "linking_pages": links}


def run_import_gsc(root: Path, csv_path: Path, export_date: date) -> dict:
    metrics = parse_gsc_top_linking_sites(csv_path.read_text(encoding="utf-8-sig"))
    rec = {"date": export_date.isoformat(), "source": "gsc_manual_export",
           "site": _target(), "status": "ok", "metrics": metrics,
           "note": f"Top linking sites export: {csv_path.name}"}
    record(root, rec)
    return rec


# --------------------------------------------------------------------------
# Summary (AUTO-GENERATED)
# --------------------------------------------------------------------------

SOURCE_LABELS = {
    "bing_webmaster_api": "Bing Webmaster Tools API (GetLinkCounts + GetUrlLinks)",
    "bing_crawl_stats": "Bing crawl stats InLinks (not a backlink count)",
    "gsc_manual_export": "Google Search Console, Top linking sites (manual monthly export)",
    "backlink_ledger": "Backlink ledger, verified by fetching each page",
}


def _cell(text) -> str:
    """Text for one Markdown table cell: a pipe or newline must not split the row."""
    return str(text).replace("|", "%7C").replace("\r", " ").replace("\n", " ")


def render_summary(history: dict, ledger: dict, today: date) -> str:
    # Every command ends here, so a malformed hand edit stops `summary`,
    # `count` and `import-gsc` too, not only `check`.
    validate_ledger(ledger)
    site = _target()
    recs = [r for r in history.get("records", []) if r.get("site") == site]
    L = [f"# Backlinks: {site}",
         "",
         "<!-- AUTO-GENERATED by backlink_ledger.py. Do not hand-edit: edit the human fields in",
         "     ledger.json, then run `python backlink_ledger.py summary`. -->",
         "",
         f"Generated {today.isoformat()}. Each source is its own number; they are never added together.",
         "",
         "## Latest count per source",
         "",
         "| Source | Date | Referring domains | Backlinks | Note |",
         "|---|---|---:|---:|---|"]
    for source, label in SOURCE_LABELS.items():
        mine = [r for r in recs if r["source"] == source]
        if not mine:
            L.append(f"| {label} | — | — | — | never recorded |")
            continue
        last = max(mine, key=lambda r: r["date"])
        ok = latest_ok(recs, source)
        if last.get("status") != "ok":
            note = f"latest run failed: {last.get('note', 'error')}"
            if ok:
                note += f"; last good reading {ok['date']}"
            L.append(f"| {label} | {last['date']} | — | — | {note} |")
            continue
        m = last["metrics"]
        if source == "bing_crawl_stats":
            L.append(f"| {label} | {last['date']} | — | — | InLinks {m['inlinks']:,} as of {last.get('as_of', '?')} |")
        elif source == "backlink_ledger":
            unverified = m.get("live_unverified_this_check", 0)
            extra = f" ({unverified} live entries not reachable this check, not counted)" if unverified else ""
            L.append(f"| {label} | {last['date']} | {m['referring_domains']} | — | "
                     f"{m['dofollow_referring_domains']} dofollow{extra}; {m['live']} live, "
                     f"{m['promised']} promised, {m['lost']} lost, {m['overdue']} overdue |")
        elif source == "gsc_manual_export":
            L.append(f"| {label} | {last['date']} | {m['referring_domains']:,} | {m['linking_pages']:,} (linking pages) | {_cell(last.get('note', ''))} |")
        else:
            L.append(f"| {label} | {last['date']} | {m['referring_domains']:,} | {m['backlinks']:,} | {m['target_pages']} of our pages linked |")

    entries = ledger.get("entries", [])
    counts = ledger_counts(entries, today)
    L += ["", "## Ledger",
          "",
          f"{counts['total']} entries: {counts['live']} live, {counts['promised']} promised, "
          f"{counts['lost']} lost. {counts['overdue']} overdue: promised more than {OVERDUE_DAYS} days ago, still not live, "
          "and not marked no-follow-up.",
          "",
          "| Status | Page | Promised | Link we found | Last check | Evidence |",
          "|---|---|---|---|---|---|"]
    order = {"lost": 0, "promised": 1, "live": 2}
    for e in sorted(entries, key=lambda e: (order[entry_status(e)], e.get("promised_on") or "", e["id"])):
        chk = e.get("last_check") or {}
        status = entry_status(e)
        if is_overdue(e, today):
            status += f" ⚠ overdue ({(today - _as_date(e['promised_on'])).days}d)"
        elif follow_up_declined(e):
            nf = e["no_follow_up"] if isinstance(e["no_follow_up"], dict) else {}
            status += f" (no follow-up: {_cell(nf.get('by', 'owner'))}, {nf.get('date', '?')})"
        label = _cell(e.get("label") or e["id"])
        page = f"[{label}]({_cell(e['page_url'])})" if e.get("page_url") else label + " (no page yet)"
        if chk.get("found"):
            hrefs = ", ".join(f"`{_cell(link['href'])}`" for link in chk["links"][:3])
            more = f" +{len(chk['links']) - 3}" if len(chk["links"]) > 3 else ""
            found = f"{chk['link_kind']}: {hrefs}{more}"
            if chk.get("expected_target_found") is False:
                found += " (not the URL we asked for)"
        elif chk.get("found") is False:
            found = f"no link to {site}"
        else:
            found = "—"
        if chk:
            when = chk["date"] + (f" HTTP {chk['http_status']}" if chk.get("http_status") else "")
            if chk.get("error"):
                when += f" ({chk['error']})"
        else:
            when = "never"
        evidence = f"[source]({_cell(e['evidence'])})" if e.get("evidence") else "—"
        L.append(f"| {status} | {page} | {e.get('promised_on') or '—'} | {found} | {when} | {evidence} |")
    L.append("")
    return "\n".join(L)


def write_summary(root: Path, today: date) -> Path:
    d = data_dir(root)
    text = render_summary(load_json(d / "history.json", {"records": []}),
                          load_json(d / "ledger.json", {"entries": []}), today)
    out = d / "summary.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(text.encode("utf-8"))  # LF on every platform, like the JSON files
    return out


# --------------------------------------------------------------------------

def resolve_site(root: Path, arg_site: str | None) -> str:
    """--site wins; otherwise the ledger's "site" field. No guess, no default."""
    ledger = load_json(data_dir(root) / "ledger.json", None)
    if ledger is None:
        ledger = {}
    if not isinstance(ledger, dict):
        raise ValueError('ledger.json must be an object with an "entries" list')
    site = arg_site or ledger.get("site")
    if site is not None and not isinstance(site, str):
        raise ValueError('"site" in ledger.json must be a string such as "example.org"')
    if not site:
        raise SystemExit('no site: add "site": "example.org" to ledger.json or pass --site')
    return set_site(site)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version=f"backlink-ledger {__version__}")
    ap.add_argument("command", choices=["run", "count", "check", "import-gsc", "summary"])
    ap.add_argument("csv", nargs="?", help="GSC export CSV (import-gsc)")
    ap.add_argument("--date", help="record date (default today; import-gsc: export date)")
    ap.add_argument("--dir", default=str(DEFAULT_DIR),
                    help="directory holding ledger.json, history.json and summary.md (default: backlinks)")
    ap.add_argument("--site", help='site to track; overrides the "site" field in ledger.json')
    ap.add_argument("--id", help="check: verify only this ledger entry (writes no history record)")
    args = ap.parse_args(argv)
    if args.id and args.command != "check":
        ap.error("--id only applies to check")
    root = Path(args.dir)
    try:
        today = _as_date(args.date) if args.date else date.today()
        resolve_site(root, args.site)
        return _run_command(ap, args, root, today)
    except json.JSONDecodeError as e:
        print(f"backlink-ledger: a JSON file in {root} is not valid JSON (line {e.lineno})", file=sys.stderr)
        return 1
    except ValueError as e:  # a malformed ledger, date or export: say what, no traceback
        print(f"backlink-ledger: {e}", file=sys.stderr)
        return 1


def _run_command(ap, args, root: Path, today: date) -> int:
    failed = False

    if args.command == "import-gsc":
        if not args.csv:
            ap.error("import-gsc needs the exported CSV path")
        try:
            rec = run_import_gsc(root, Path(args.csv), today)
        except OSError as e:
            raise ValueError(f"cannot read the export: {type(e).__name__}") from None
        print(f"gsc_manual_export {rec['date']}: {rec['metrics']}")
    if args.command in ("run", "count"):
        for rec in run_count(root, today):
            if rec["status"] == "ok":
                print(f"{rec['source']} {rec['date']}: {rec['metrics']}")
            else:
                failed = True
                print(f"{rec['source']} {rec['date']}: FAILED -- {rec.get('note')}", file=sys.stderr)
    if args.command in ("run", "check"):
        counts = run_check(root, today, only_id=args.id)
        if counts.pop("record_status") == "error":
            failed = True
            print(f"ledger {today}: FAILED -- no ledger page could be fetched; state unchanged",
                  file=sys.stderr)
        print(f"ledger {today}: {counts}")
    write_summary(root, today)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
