# News pipeline runbook

How news gets from Massive and Alpaca into the Home page feed and the attribution explanations,
how to run each step, how to check on it, and what went wrong the first time. Design: ADR 0015
(sources and matching), ADR 0018 (Alpaca, the worker and the tagging queue) and ADR 0009 (Home
page).

## What happens, in order

| Step | What it does | Code | Writes to |
|---|---|---|---|
| 1. Ingest | Massive: pages through its unfiltered feed every 5 minutes. Alpaca: its WebSocket pushes each article, and its REST endpoint is polled every 5 minutes for gaps. Each raw page or pushed batch is stored first, then one row per article (headline, short summary, publisher, link; never the body). An Alpaca article whose link Massive already stored is skipped. | `connectors/massive_news/`, `connectors/alpaca_news/` | MinIO, `document`, `news_meta` |
| 2. Tag | Finds company mentions in the headline and summary (names, cashtags, `NASDAQ: TSLA`), resolves each with our resolver as of the publication date. Massive's own tickers only raise or lower confidence. | `modules/news/mentions.py`, `tagging.py` | `document_entity`, `review_queue` |
| 3. Cluster | Joins an article to an earlier story if they share a company, are within 48 hours and have close headlines. | `modules/news/cluster.py` | `news_meta.cluster_id` |
| 4. Type | Keyword rules give an event type (results, M&A, regulatory...; law-firm mailings and "should you buy" pieces get their own low-weight types). | `modules/news/events.py` | `news_meta.event_type` |
| 5. Score | Ranks stories by exposure dollars x severity x novelty x credibility. A ranking, not dollars at risk. | `modules/news/scoring.py` | nothing (read at request time) |

Steps 2 to 4 run together, oldest article first, 2,000 articles per transaction. The news worker
runs steps 1 to 4 continuously: the articles not yet tagged are the queue, whichever source they
came from.

Who reads the result:
- The feed: `GET /feed` and the Home page, last 3 days by default.
- Explanations: `python -m stockpad.attribution --explain`, the Home page "What was going on". These use
  only accepted tags (confidence 0.9 or more) where the company is in the headline (relevance 0.5
  or more), and never solicitation or opinion pieces.

## Commands

Load `.env` first (`set -a; . ./.env; set +a`) and set `POSTGRES_HOST=127.0.0.1` when running
outside Docker.

| Task | Command | How long |
|---|---|---|
| Run everything continuously: Alpaca's stream, both polls, tagging | `python -m stockpad.orchestration.news_worker`, or in Docker `docker compose --profile workers up -d --build --no-deps news-worker` | Runs until stopped. `--no-stream` polls Alpaca every minute instead; `--once` does one round and exits; `--only alpaca_news` limits the sources. |
| Backfill Alpaca history (its own cursor, safe beside the worker) | `python -m stockpad.connectors.alpaca_news 2024-11-11 [END]` | Up to about 120 calls for a busy day at 180 a minute. Two years is a few hours, then tagging takes hours more. |
| Fetch news (first run backfills from the date; later runs resume) | `python -m stockpad.connectors.massive_news 2024-11-11` | Two-year backfill: about 135 calls, roughly an hour at 5 calls a minute. A daily catch-up: one or two calls. |
| Tag, cluster and type new articles, then print the feed | `python -m stockpad.news [DAYS] [TOP]` | About 25 minutes for 134,000 articles; seconds for a day's worth. |
| Explain the biggest unexplained days | `python -m stockpad.attribution --explain 5` | A few seconds per day; calls Claude only for days with documents and no cached answer. |
| Review uncertain matches | Review tab in the app, or `python -m stockpad.entities.review list` | Yours. |

## Checking on it

Is a job still running, and how far has it got?

```sql
-- articles stored, and the newest one
SELECT count(*), max(published_at)::date FROM document WHERE kind = 'news';

-- tagging progress: tagged so far, total, and the newest article tagged
SELECT count(*) FILTER (WHERE tagged_at IS NOT NULL), count(*),
       max(known_at) FILTER (WHERE tagged_at IS NOT NULL)::date
FROM news_meta;

-- where the fetch will resume
SELECT cursor FROM connector_cursor WHERE source = 'massive_news';

-- what the tagging produced
SELECT CASE WHEN confidence >= 0.9 THEN 'accepted' ELSE 'provisional' END, count(*)
FROM document_entity GROUP BY 1;
SELECT count(*) FROM review_queue WHERE source = 'news' AND status = 'pending';
```

A background job run from Claude Code writes its progress to a file under the session's `tasks`
folder; each line is one committed chunk ("fetched 20 pages; 99993 articles stored", "... 32000
articles processed").

## Re-running the tagging after a matching change

Needed when the resolver, the name normaliser, the stop-list (`entities/ambiguous_names.txt`) or the
tagging rules change. The articles themselves never need re-fetching.

1. Check nobody has decided a news review item since the last run. Decided items taught aliases;
   keep them.
   ```sql
   SELECT count(*) FROM review_queue WHERE source = 'news' AND status <> 'pending';
   ```
2. Clear the derived news state in one transaction:
   ```sql
   DELETE FROM review_queue WHERE source = 'news' AND status = 'pending';
   DELETE FROM document_entity de USING news_meta m WHERE m.doc_id = de.doc_id;
   UPDATE news_meta SET tagged_at = NULL, cluster_id = NULL, event_type = NULL, event_rule = NULL;
   ```
3. Run `python -m stockpad.news`.

**The feed is empty until the re-run reaches the recent articles**, because step 2 removes every
tag and the re-run goes oldest first. It has to go oldest first: an article joins the story of an
earlier one, so the earlier one must be done. To avoid the gap, a better re-run would keep the old
tags and replace each article's tags as it is processed (not built yet; see "Open").

If the name normaliser changed, regenerate the name aliases before step 3 (`ensure_name_aliases`,
which runs with every N-PORT load, or call it directly) and re-run the ETF evaluation
(`python -m stockpad.entities.eval --source etf_holdings`) to confirm fund matching did not get worse.

## Things that break it

- **Stop the worker before the database tests.** In Docker: `docker compose stop news-worker`.
  Locally: Ctrl+C. Restart it afterwards; it resumes from its cursors.
- **Alpaca keys refused.** The stream logs "refused for good" and stops; the REST poll keeps going
  every minute and logs the same error. Check `ALPACA_API_KEY` and `ALPACA_API_SECRET` (paper keys,
  prefix PK) and that the Compose service received them.
- **A source going quiet.** Massive dropped Benzinga on 2026-06-18 without notice. Until a health
  check exists (parking lot), compare articles per publisher per day now and then:
  `SELECT publisher, published_at::date, count(*) FROM document WHERE kind = 'news'
  AND published_at > now() - interval '7 days' GROUP BY 1, 2 ORDER BY 2, 1;`

- **Database tests while a job runs.** The integration tests truncate whole tables inside a
  transaction. Run while tagging or fetching is in progress, they deadlock with it and the job stops.
  Committed chunks are kept, so rerun the job to finish. With several Claude Code sessions open on
  this repo, any of them running `make test` can cause it.
- **Rebuilding the API container.** Use `docker compose up -d --build --no-deps api`. Without
  `--no-deps`, Compose recreated the database container on 2026-11-08 and killed every running job.
  The data survives (it is on a volume); the jobs need restarting.
- **Sharing the Massive rate limit.** The free plan allows 5 calls a minute in total. Each process
  paces itself separately, so the news fetch and a prices or ticker-events run slow each other down
  with retries. Run one at a time.

## What happened on 2026-11-08

1. **First build followed the wrong design.** The first version queried news ticker by ticker and
   trusted Massive's tags, which ADR 0015 (still proposed then) had ruled out. It was stopped before
   it stored anything and rebuilt as option C once Cameron accepted the ADR.
2. **Backfill.** 134,386 articles, 2024-11-11 to 2026-11-08, from seven publishers (GlobeNewswire
   54,646, The Motley Fool 40,921, Benzinga 18,415, Zacks 15,233, Investing.com 5,106, two small
   ones). A first sample day showed only two publishers, which was wrong.
3. **First tagging pass (60,000 articles) and a hand check found five problems:**

   | Problem | Effect | Fix |
   |---|---|---|
   | Massive's ticker for an older article resolves at 0.85 ("assumed history") and agreement required 0.9 | Correct matches left provisional | Agreement needs the vendor's ticker at 0.6 or more |
   | Exchange and index names match companies ("NASDAQ" -> Nasdaq Inc, "news" -> News Corp) | 2,510 review items for "nasdaq" alone | A stop-list, `entities/ambiguous_names.txt` |
   | One review item per article | 8,903 items, the same question asked thousands of times | One item per surface text |
   | A company mentioned only in passing in a summary counted | Recap and list articles tagged to every company | Summary-only relevance 0.4, below the 0.5 that consumers require |
   | Law-firm "investor alert" mailings typed as litigation | Spam ranked as news | A "solicitation" type with severity 0.05 |

4. **Second pass (all 134,386 articles):** 65% with an accepted company tag (was 21%), 62,062 with
   the company in the headline, 255 review items (was 8,903). A hand check of 30 random accepted tags
   found all 30 naming the right company (a spot check, not the precision gate).
5. **Second review found five more:**

   | Problem | Fix |
   |---|---|
   | "AMAZON COM INC" never matched "Amazon" (19 stories); "JPMORGAN CHASE & CO" became "jpmorgan chase and" | The name normaliser drops a trailing ".com" and a dangling "and" (version 5; 38 of 8,009 names change, no new collisions; ETF evaluation unchanged at 127 of 127). A scanner bug it exposed ("apple and") is fixed too. |
   | Review items showed the resolver's 95%, not the 85% actually given | The queue stores the capped confidence; a dropped bare word is not queued at all |
   | Event types followed the summary ("Earnings Release" typed as M&A) | The headline decides first; "should you buy" pieces are typed "opinion" and kept out of explanations |
   | Bars under a company's old ticker were never loaded (Block as SQ) | `python -m stockpad.connectors.massive reparse` re-runs prices and corporate actions from stored raw payloads; Block's history is now continuous |
   | Share classes not found (`BRK-B` in SEC files, `BRK.B` at Massive) | `ticker-events --retry-share-classes`; all 7 found |

6. **Third pass:** the full re-tag with all of the above, run after clearing the second pass. The
   feed was empty while it ran (see "Re-running the tagging"). Results: 89,412 articles (67%) with
   an accepted company tag, 63,067 with the company in the headline; Amazon 911 stories (was 19),
   JPMorgan 70, Eli Lilly 265; 240 review items, each showing the confidence actually given (at
   most 0.85); 12,184 solicitations and 8,827 opinion pieces typed apart. The feed showed 32
   stories for the last 3 days when it finished.

## Open

- A labelled news sample in `tests/gold/news/` and its precision gate. Until then, tagging precision
  is unmeasured: the 30-of-30 hand check is a spot check.
- A re-run that keeps old tags until each article is re-done, so the feed never goes blank.
- Event types are keyword rules; their accuracy is unmeasured.
- LLM disambiguation of ambiguous mentions, and embeddings for clustering (ADR 0015, not built).
