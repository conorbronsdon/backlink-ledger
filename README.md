<h1 align="center">backlink-ledger</h1>

<p align="center"><strong>Track the links you were promised, and check whether they went up.</strong></p>

<p align="center">
  <a href="https://github.com/conorbronsdon/backlink-ledger/stargazers"><img src="https://img.shields.io/github/stars/conorbronsdon/backlink-ledger?style=social" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="License: MIT"></a>
  <a href="https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=backlink-ledger"><img src="https://img.shields.io/badge/Podcast-Chain_of_Thought-purple?style=flat-square" alt="Podcast: Chain of Thought"></a>
  <a href="https://x.com/ConorBronsdon"><img src="https://img.shields.io/badge/X-@ConorBronsdon-black?style=flat-square" alt="X: @ConorBronsdon"></a>
</p>

<p align="center">
  <img src="docs/demo.gif" width="820"
       alt="Terminal demo: backlink-ledger checks a partner's press page and records the promised link as live and dofollow. After the page is redesigned without the link, the next check records the same entry as lost." />
</p>

A single-file Python CLI for a small publisher: a podcast, a newsletter, a blog, an open source project. It keeps a ledger of every link to your site that someone promised or said was live, fetches each page, and records what it found. It also keeps a dated count of referring domains from the free sources. Standard library only, no account, no crawler.

## The problem

Someone replies "sure, we'll link the episode from our press page." Three weeks later you have no idea whether they did. Paid backlink tools answer a different question (who links to you across the whole web) and cost more than a small site should spend. Their numbers also disagree with each other, and it is tempting to add them up.

`backlink-ledger` answers two questions and keeps them apart:

1. **Did the promised link go up?** Each ledger entry names a page. The checker fetches it and looks for an `<a href>` to your site.
2. **How many sites link to us?** One dated number per source, never blended.

## Quickstart

Python 3.10 or newer. Nothing to install.

```bash
git clone https://github.com/conorbronsdon/backlink-ledger
cd backlink-ledger
mkdir backlinks
cp examples/ledger.json backlinks/ledger.json   # then edit: your site, your entries
python backlink_ledger.py check                  # fetch every page, update statuses
```

On macOS and Linux the command may be `python3`. The example entries point at reserved example domains, so an unedited run reports that no page could be fetched and exits 1.

`check` rewrites `backlinks/ledger.json` with what it found, records the day's figure in `backlinks/history.json` and regenerates `backlinks/summary.md`. Commit all three. Run it weekly from cron or Task Scheduler.

## The ledger

`ledger.json` holds a `site` and a list of entries. You write these fields:

| Field | Meaning |
|---|---|
| `id` | Unique, stable slug |
| `label` | Short name shown in the summary |
| `kind` | Free text for your own grouping, such as `guest-site`, `listicle`, `directory`, `newsletter` |
| `page_url` | The page that should carry the link. `null` while no page has been named; the entry stays promised and nothing is fetched |
| `expected_target` | The URL on your site that you asked for. The check reports whether any link found starts with it, ignoring query strings. It is a plain prefix match, so end it with `/` to keep `/episodes/1` from matching `/episodes/12-partner/` |
| `promised_on` | Date of the promise, or of the "it's live" message, as `YYYY-MM-DD` |
| `source`, `evidence`, `note` | Where the promise came from and anything a reader needs |
| `no_follow_up` | Set when you decide not to chase a link: `{"date": "YYYY-MM-DD", "by": "...", "reason": "..."}`, or `true` as shorthand |

The checker writes `status`, `last_check`, `transitions`, `first_verified_live`, `last_verified_live` and `last_live_evidence`. Don't edit those by hand.

### States

| What the check sees | Result |
|---|---|
| Page returns 200 and links to your site | **live** |
| Page returns 200 with no link, and was never live | stays **promised** |
| Page returns 200 with no link, and was live before | **lost** |
| Fetch fails, returns non-200, or there is no `page_url` | state unchanged; the failure is recorded |

A failed fetch or a non-200 response is never reported as a lost link. A page that returns 200 with an empty body or a bot-challenge page is read as having no link, so a live entry behind one will show as lost until the real page is served again.

A promised entry more than 14 days past `promised_on` is flagged **overdue** in the summary. That is your follow-up list. An entry with `no_follow_up` is never overdue, is still checked, and still counts if the link appears.

### Dofollow, nofollow and JS-rendered pages

A link whose `rel` contains `nofollow`, `ugc` or `sponsored`, in a space- or comma-separated list, is recorded as not followed. So is every link on a page with `<meta name="robots" content="nofollow">`.

Some sites ship their links inside a JSON payload and build the `<a>` in the browser. The checker reads server HTML only and does not run a browser. When your URL appears inside a `<script>` body with no anchor, the entry counts as live with `evidence_type: "page_data"`. It is not counted as dofollow, because its `rel` cannot be read. A URL in an HTML comment, an `<img src>` or plain text is not a link.

## Counts

`count` records one number per source in `history.json`:

| Source | What it measures | Needs |
|---|---|---|
| `bing_webmaster_api` | Backlinks, referring domains and linked pages, from Bing Webmaster Tools | A Bing Webmaster API key for a verified site |
| `bing_crawl_stats` | Bing's `InLinks` crawl figure. Bing does not define it and it likely includes internal links, so it is kept for trend only | Same key |
| `gsc_manual_export` | Referring domains and linking pages from Google Search Console | A CSV you export by hand |
| `backlink_ledger` | Referring domains this tool verified itself, and how many are dofollow | Nothing |

A source that fails writes a record with `status: "error"` and no metrics, so a broken reader never looks like a real zero. Without a Bing key, the two Bing sources record an error, `run` and `count` exit 1, and the ledger check and summary still complete. Use `check` on its own if you never want the Bing sources.

Bing treats `www.example.org` and `example.org` as separate properties. Write `site` the way the property is verified in Bing Webmaster Tools; link matching folds `www.` either way.

Set the key with `BING_WEBMASTER_API_KEY`, or point `BING_WEBMASTER_API_KEY_FILE` at a file that holds it. The key is never printed, logged or written.

The Search Console API has no Links endpoint. To record Google's figure, open Search Console, go to **Links**, then **Top linking sites**, export the CSV, and run:

```bash
python backlink_ledger.py import-gsc top-linking-sites.csv --date 2026-01-20
```

The importer needs a column whose header contains "site" and one containing "linking pages". It refuses an empty or unrecognised file.

Referring domains fold a leading `www.` and nothing else. There is no public-suffix list, so `blog.example.com` and `example.com` count as two.

## Commands

```
python backlink_ledger.py run                  # count + check + summary
python backlink_ledger.py count                # count sources only
python backlink_ledger.py check                # ledger only
python backlink_ledger.py check --id SOME_ID   # one entry; writes no history record
python backlink_ledger.py import-gsc FILE.csv --date YYYY-MM-DD
python backlink_ledger.py summary              # regenerate summary.md
```

`--dir DIR` picks the data directory (default `backlinks`). `--site HOST` overrides the ledger's `site` field. The exit code is 1 when a count source failed, when a full `check` could not fetch any ledger page, or when the ledger or an export is malformed. `check --id` exits 0 even if that one page could not be fetched; the failure is recorded on the entry.

## What it does not do

- It does not discover links you weren't told about. Use the Bing and Search Console counts for that.
- It does not run JavaScript, log in, or get past bot protection. A page it cannot fetch keeps its last state.
- It does not send follow-up emails. It tells you which promises are overdue.
- It does not tell your own pages from other people's. A `page_url` on your own domain or a subdomain of it, or one that redirects there, counts its navigation links as live backlinks. List other sites only.

## Development

```bash
python -m unittest discover -s tests
```

The demo GIF is recorded from `demo.tape` with [vhs](https://github.com/charmbracelet/vhs). `demo/setup.sh` builds the local page and ledger it uses.

The tests use fixture pages and fake Bing responses. They make no network calls.

---

## Disclaimer

*This is an independent personal project, not affiliated with, sponsored by, or endorsed by any company. All views expressed are my own.*

## More from me

- [avoid-ai-writing](https://github.com/conorbronsdon/avoid-ai-writing): a skill that audits and rewrites text to remove AI writing patterns.
- [What I'm building](https://conorbronsdon.com/builds/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=backlink-ledger): agent skills, MCP servers and creator tools.
- [Chain of Thought](https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=backlink-ledger): conversations with the people shipping AI systems.

## License

MIT. See [LICENSE](LICENSE).

## About

Built by [Conor Bronsdon](https://conorbronsdon.com/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=backlink-ledger), host of [Chain of Thought](https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=backlink-ledger). More projects on [GitHub](https://github.com/conorbronsdon). Find me on [X](https://x.com/ConorBronsdon) and [LinkedIn](https://www.linkedin.com/in/conorbronsdon/).
