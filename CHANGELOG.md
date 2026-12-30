# Changelog

All notable changes to backlink-ledger are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and the project uses
[semantic versioning](https://semver.org/).

## Unreleased

### Fixed

- A comma-separated `rel` such as `nofollow,ugc` is recorded as not followed. It
  was reported as dofollow and counted in the dofollow referring domains.
- `ledger.json` and `history.json` saved with a UTF-8 byte-order mark now load.
- A site configured as `www.example.org` keeps the `www.` in the Bing `siteUrl`,
  so the Bing sources work for properties verified that way.
- README: a 200 response with an empty body or a bot-challenge page is read as
  "no link"; only a failed fetch or a non-200 response keeps the last state.

## [0.1.0] - 2026-11-30

### Added

- `check`: fetch each ledger page and record whether it links to the site, the
  exact URL, its `rel`, and the promised / live / lost state. `--id` checks one
  entry.
- `count`: one dated record per source (Bing Webmaster API, Bing crawl stats)
  in `history.json`. A failed source records an error and no metrics.
- `import-gsc`: record referring domains from a Google Search Console
  "Top linking sites" CSV export.
- `summary`: generate `summary.md` from the ledger and the history.
- Overdue flag for promises older than 14 days, and `no_follow_up` to opt an
  entry out of it.
