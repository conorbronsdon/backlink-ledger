# backlink-ledger: agent instructions

One file, `backlink_ledger.py`, standard library only. Tests live in `tests/test_backlink_ledger.py`.

## Rules, and what checks them

- **No third-party imports.** Checked by nothing automatic. Read the import block before adding one.
- **No network in tests.** Pages and Bing responses are fixtures. Unenforced; a test that calls `fetch_page` or `bing_caller` without a fake breaks this.
- **A failed source never records a zero.** `record()` raises if an error record carries metrics or an ok record carries none. Covered by the `History` tests.
- **A failed fetch never changes an entry's state, and a truncated page never marks a link lost.** Covered by the `CheckEntry` tests for live, promised and lost entries.
- **The Bing key never reaches output.** `bing_caller` builds every error from fixed text plus a status code or exception type name. Covered by `test_transport_errors_never_echo_the_key` and `test_http_errors_never_echo_the_key`.
- **Other people's markup never stops a run.** A malformed link or `<base>` on a ledger page is skipped, and a `page_url` that is not an http(s) URL is recorded as a failed fetch, as is a page the HTML parser cannot read. Covered by the `MalformedInput` tests.
- **`summary.md` is generated.** Regenerate it with `python backlink_ledger.py summary`; never edit it by hand.

## Before you finish

Run `python -m unittest discover -s tests`. When you change a state rule, change one line back and confirm a test fails.

## Data in this repo

`examples/ledger.json` and the tests use reserved example domains. Do not add real sites, people or email links to examples or tests.
