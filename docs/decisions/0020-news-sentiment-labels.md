# 0020 — Sentiment labels on news: FinBERT for every article, Massive's labels beside it

- **Status:** Accepted (Cameron, 2026-11-11; out of phase at his request: sentiment is Phase 7)
- **Date:** 2026-11-11

## Context
Cameron wants each news article marked positive, negative or neutral for the companies it is about,
now, for both news sources. Massive's news payloads already carry `insights`: a label and a
one-paragraph reason per ticker, written by Massive's own model. Alpaca's (Benzinga, fiscal.ai) carry
nothing. On 2026-11-11 there were 135,815 Massive articles and 539,662 Alpaca articles (404,027 of
them headline only), with 534,943 company tags between them, and Alpaca adds up to about 6,000
articles a day.

Architecture: the news pipeline (`docs/architecture.md`, "News pipeline and second-order feed") and
the social-sentiment module's plan for a FinBERT-style classifier. Invariant 8: high-volume
classification uses the small classifier, not the LLM.

## Options
| Option | Pros | Cons | Cost |
|---|---|---|---|
| A. Massive's labels for Massive, FinBERT for Alpaca | Least compute | Two labellers that call things differently: a company's sentiment moves when its source mix moves. No way to measure FinBERT before trusting it | Free |
| B. FinBERT for every article, Massive's labels stored beside it | One labeller across sources; Massive's labels measure FinBERT for free | Two labels to choose between when showing one | Free; about 2 minutes of GPU for the backlog |
| C. Claude for every article, per company | Best at context and per-company tone | Breaks invariant 8 at this volume; a recurring bill | Paid per article |

## Decision
**B.** FinBERT (`ProsusAI/finbert`, trained on Financial PhraseBank; its model card's licence is
CC BY-NC-SA 4.0, non-commercial, which fits the personal-use constraint) labels every company tag on
every news article. Massive's labels are read from the raw pages already stored (no re-fetch) and
kept as a second labeller.

- **Per company, not per article.** FinBERT scores the headline plus the summary sentences that
  name the company (by the surface text the tagger matched). When the company is named only in the
  summary, the headline is left out, because it may be about another company.
- **One row per article, company and labeller** in `document_sentiment`: label, a score from −1 to
  +1 (FinBERT: P(positive) − P(negative); Massive: +1, 0 or −1), the version that wrote it, and the
  text scored. A row is deleted with its company tag. `document_entity.sentiment`, never filled,
  is dropped.
- **Hindsight.** Massive's reasons quote the share price's move after the news ("the stock fell
  after the announcement"), so a label on an article we did not receive live may have been written
  with hindsight. Rows carry `hindsight`; it is true for Massive labels on backfilled articles.
  Backtests, lead/lag tests and anything that runs as of a past date must exclude those rows.
  FinBERT reads only the headline and summary, so its rows are never hindsight.
- **Shown, marked unverified; not scored.** `python -m stockpad.news_sentiment --check` compares
  FinBERT with Massive on the same tags (60% agreement, 5.9% opposite calls on 2026-11-11). Cameron
  chose (2026-11-11) to show FinBERT's label on the feed before a hand-labelled sample exists: a
  tone chip per story on Home and News, with the score, Massive's opinion and a note that it is a
  model's reading of the wording, unchecked and not a forecast. Impact scoring does not use the
  labels until a hand-labelled sample in `tests/gold/news/` says how far to trust them.
- **Where it runs.** The news worker labels new articles after each tagging sweep (Cameron,
  2026-11-11: labels for new articles are automatic). Its image is built with the `nlp` extra
  (PyPI's torch with CUDA 13; image about 13 GB against the API's 1.5 GB) and given the NVIDIA GPU
  through Docker Desktop and WSL2 (Cameron, 2026-11-11): about 2,900 tags a second against 81 on
  the container's CPU. It needed WSL 3.0.5 (kernel 6.18) and Docker 29.9.3; on WSL 2.3.24 CUDA
  failed with "Error 500: named symbol not found" under driver 610.88. Without a GPU, FinBERT falls
  back to the CPU, which is enough for new articles (a few thousand tags a day). The model is cached
  in the `hf-cache` volume. `python -m stockpad.news_sentiment` labels whatever is unlabelled from a local run (GPU when
  present), for backfills and version changes. Without the extra the worker skips with one log line.

## Consequences
- New dependency (the `nlp` extra: torch, transformers) for anyone who runs the labeller.
- The model choice is a setting (`FINBERT_MODEL`); each row records the version, so a better model
  can be compared against FinBERT without losing its labels.
- Tone is not direction: a positive headline that was expected moves nothing. Any signal built on
  these labels goes through the lead/lag test, and reports "no measurable edge" where true.
- Revisit if the agreement check or the gold sample shows FinBERT is poor on fiscal.ai summaries or
  law-firm solicitations, or if StockPad stops being personal use (the model licence is non-commercial).
