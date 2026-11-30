# Changelog

All notable changes to backlink-ledger are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and the project uses
[semantic versioning](https://semver.org/).

## Unreleased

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
