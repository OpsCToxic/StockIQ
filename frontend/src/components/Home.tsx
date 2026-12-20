import { useQuery } from "@tanstack/react-query";
import { fetchFeed, fetchFilings, fetchHoldings, fetchSocial, isNotFound } from "../api/client";
import type { HoldingsResponse, SocialChip } from "../api/types";
import { money, num, percent } from "../lib/format";
import { SINCE_LAST_CLOSE, lastCloseDetail, moveWord, priceAsOf } from "../lib/labels";
import { useLiveNews } from "../lib/liveNews";
import { hashFor, parseHash } from "../lib/route";
import { EmptyState } from "./EmptyState";
import { FeedList } from "./FeedList";
import { FilingList } from "./Filings";
import { HoldingsTable } from "./HoldingsTable";
import { LiveStatus } from "./LiveStatus";
import { SocialAsOf, SocialCard } from "./SocialCard";

const FEED_POLL_MS = 5 * 60_000; // the news source's own cadence (ADR 0009, F)
const FEED_LIMIT = 500; // the API's cap: all of today (about 200 stories on a weekday)
const FILINGS_LIMIT = 200; // the filings API's cap; a busy day brings a few dozen
const CLOCK = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });

/** Local midnight as an ISO instant: Home's news and filings are only today's. Re-read on every poll. */
function startOfToday(): string {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  return d.toISOString();
}

/**
 * Home, portfolio first (ADR 0016, A): what you own and how it did since the last close, today's
 * SEC filings from the companies that matter to it, and today's news. Each updates live. The hard
 * numbers live on their own pages.
 */
export function Home() {
  // The news filter lives in the URL (`#home?holding=VOO`), like the News page, so it survives a
  // reload and can be linked. The app re-renders on every hash change, so this is always current.
  const newsHolding = parseHash(window.location.hash).params.get("holding") ?? undefined;
  const chooseHolding = (h: string | undefined) => {
    window.location.hash = hashFor("home", { holding: h });
  };
  const holdings = useQuery({ queryKey: ["holdings"], queryFn: () => fetchHoldings() });
  const live = useLiveNews(); // new stories are fetched as soon as the server has them
  const feed = useQuery({
    queryKey: ["feed", "today", newsHolding ?? "all"],
    queryFn: () => fetchFeed(startOfToday(), newsHolding, "newest", FEED_LIMIT),
    refetchInterval: FEED_POLL_MS,
    placeholderData: (previous) => previous, // keep the list on screen while a filter loads
  });
  const feedHoldings = feed.data?.holdings ?? [];
  // Today's 10-K, 10-Q and 8-K filings from the companies at least 1% of your money, newest first.
  const filings = useQuery({
    queryKey: ["filings", "today"],
    queryFn: () => fetchFilings({ since: startOfToday(), limit: FILINGS_LIMIT }),
    refetchInterval: FEED_POLL_MS,
  });
  const filingCount = filings.data?.total ?? 0;
  // Reddit attention and tone (ADR 0024); refetched when the social worker stores posts.
  const social = useQuery({ queryKey: ["social"], queryFn: fetchSocial, refetchInterval: FEED_POLL_MS });
  const chips = new Map<number, SocialChip>((social.data?.chips ?? []).map((c) => [c.holding_id, c]));

  if (holdings.isError && isNotFound(holdings.error)) {
    return (
      <div className="page home">
        <EmptyState
          title="Nothing here yet"
          body="Import your holdings to start: an E*TRADE positions export, or a plain list of tickers and quantities from any broker."
          action={{ href: hashFor("settings", { section: "import" }), label: "Import your holdings" }}
        />
      </div>
    );
  }

  return (
    <div className="page home dashboard">
      <section className="card home-portfolio" aria-labelledby="portfolio-h">
        <h2 id="portfolio-h">Your portfolio</h2>
        {holdings.isPending && <p className="muted">Loading… (the first load takes a few seconds)</p>}
        {holdings.isError && (
          <p className="error" role="alert">
            {holdings.error.message}
          </p>
        )}
        {holdings.data && <Portfolio data={holdings.data} social={chips} />}
      </section>

      <section className="card home-social" aria-labelledby="social-h">
        <div className="home-head">
          <h2 id="social-h">On Reddit</h2>
          {social.data && <SocialAsOf data={social.data} />}
        </div>
        {social.isPending && <p className="muted">Loading…</p>}
        {social.isError && (
          <p className="error" role="alert">
            {social.error.message}
          </p>
        )}
        {social.data && (
          <div className="feed-scroll">
            <SocialCard data={social.data} />
          </div>
        )}
      </section>

      <section className="card home-filings" aria-labelledby="filings-h">
        <div className="home-head">
          <h2 id="filings-h">Filings Today{filingCount > 0 ? ` (${filingCount})` : ""}</h2>
          <a href={hashFor("filings")}>All filings ›</a>
        </div>
        {filings.isPending && <p className="muted">Loading…</p>}
        {filings.isError && (
          <p className="error" role="alert">
            {filings.error.message}
          </p>
        )}
        {filings.data && (
          <div className="feed-scroll">
            <FilingList
              items={filings.data.items}
              time={CLOCK}
              empty="No filings yet today from the companies that are at least 1% of your money."
            />
          </div>
        )}
      </section>

      <section className="card home-news" aria-labelledby="news-h">
        <div className="home-head">
          <h2 id="news-h">
            News Today{feed.data && feed.data.items.length > 0 ? ` (${feed.data.items.length})` : ""}
          </h2>
          <a href={hashFor("news", { holding: newsHolding })}>All news ›</a>
        </div>
        <LiveStatus live={live} />
        {feedHoldings.length > 1 && (
          <div className="day-chips" role="group" aria-label="Filter today's news by holding">
            <span className="muted">Holding:</span>
            {[undefined, ...feedHoldings].map((h) => (
              <button
                key={h ?? "all"}
                type="button"
                className={h === newsHolding ? "chip-button selected" : "chip-button"}
                aria-pressed={h === newsHolding}
                onClick={() => chooseHolding(h)}
              >
                {h ?? "All holdings"}
              </button>
            ))}
          </div>
        )}
        {feed.isPending && <p className="muted">Loading…</p>}
        {feed.isError && (
          <p className="error" role="alert">
            {feed.error.message}
          </p>
        )}
        {feed.data && feed.data.items.length === 0 && (
          <p className="muted">
            {newsHolding
              ? `No news yet today for the companies you reach through ${newsHolding}.`
              : "No news yet today for the companies that matter to your portfolio."}
          </p>
        )}
        {feed.data && feed.data.items.length > 0 && (
          <div className="feed-scroll">
            <FeedList key={newsHolding ?? "all"} items={feed.data.items} />
          </div>
        )}
      </section>
    </div>
  );
}

/** An arrow, the dollar amount and the percentage, coloured by direction. */
function Delta({ amount, share, digits = 2, label, note, title }: {
  amount: number;
  share: number;
  digits?: number;
  label: string;
  note?: string;
  title?: string; // hover text, e.g. which close the change is from
}) {
  const flat = Math.round(amount) === 0;
  const tone = flat ? "" : amount > 0 ? "gain" : "loss";
  return (
    <p className={`delta ${tone}`} title={title}>
      <span className="delta-arrow" aria-hidden="true">
        {flat ? "–" : amount > 0 ? "▲" : "▼"}
      </span>
      <b>{money(Math.abs(amount))}</b>
      <b>({percent(Math.abs(share), digits)})</b>
      <span className="delta-label">{moveWord(flat ? 0 : amount)} {label}</span>
      {note && <span className="muted"> · {note}</span>}
    </p>
  );
}

function Portfolio({ data, social }: { data: HoldingsResponse; social: Map<number, SocialChip> }) {
  const change = data.latest_change == null ? null : num(data.latest_change);
  const newest = data.holdings.find((h) => h.latest_at === data.latest_at);
  const unpriced = data.holdings.filter((h) => h.latest_change == null).map((h) => h.ticker);
  const asOf = data.latest_at
    ? priceAsOf(data.latest_at, newest?.latest_delayed ?? false, data.latest_delayed_minutes)
    : null;
  return (
    <>
      <div className="hero-row">
        <p className="hero-value" title={asOf ? `At the latest prices, ${asOf}` : undefined}>
          {money(data.latest_value)}
        </p>
        <div className="hero-deltas">
          {change == null || data.latest_change_share == null ? (
            <p className="muted">No price change yet: prices have not been loaded.</p>
          ) : (
            <Delta
              amount={change}
              share={num(data.latest_change_share)}
              label={SINCE_LAST_CLOSE}
              title={data.latest_since ? lastCloseDetail(data.latest_since, newest?.latest_since_provisional) : undefined}
              note={unpriced.length > 0 ? `not counting ${unpriced.join(", ")} (no earlier close)` : undefined}
            />
          )}
          {data.cost_basis != null && data.gain != null && data.gain_share != null && (
            <Delta
              amount={num(data.gain)}
              share={num(data.gain_share)}
              digits={1}
              label="total"
              note={data.uncosted.length > 0 ? `not counting ${data.uncosted.join(", ")}` : undefined}
            />
          )}
        </div>
      </div>
      <HoldingsTable rows={data.holdings} cash={data.cash} social={social} />
      <details className="notes">
        <summary>About these numbers</summary>
        <ul>
          <li>
            Value is your shares times the latest price{asOf ? ` (${asOf})` : ""}: during the day
            (and after hours) the last minute's price, {data.latest_delayed_minutes} minutes
            delayed; otherwise the latest daily close. The change is since the last close before that price (hover it to see which
            day); on a weekday evening, until the official close comes out overnight, that day's
            last minute of trading stands in. Quantities are from your latest import. A holding without any price counts at what your
            broker reported.
          </li>
          <li>
            "Paid" is the broker's total cost over the shares held; "since you bought" compares the
            value at the latest price with it. Dividends received are not included.
          </li>
          {Object.entries(data.fund_report_dates).map(([fund, d]) => (
            <li key={fund}>
              {fund}: what it holds is from its filing as of {d}. Fund filings are quarterly, about
              two months late.
            </li>
          ))}
          <li>
            {percent(data.covered_fraction, 0)} of your money is traced to named companies; the
            rest is cash, collateral and derivatives inside funds.
          </li>
          <li>These describe what you hold at the dates shown. They are not predictions.</li>
        </ul>
      </details>
    </>
  );
}
