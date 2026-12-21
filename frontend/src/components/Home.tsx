import { useQuery } from "@tanstack/react-query";
import { fetchHoldings, isNotFound } from "../api/client";
import type { HoldingsResponse } from "../api/types";
import { money, num, percent } from "../lib/format";
import { SINCE_LAST_CLOSE, lastCloseDetail, moveWord, priceAsOf } from "../lib/labels";
import { useFeedPages } from "../lib/feedPages";
import { useLiveNews } from "../lib/liveNews";
import { hashFor, parseHash } from "../lib/route";
import { EmptyState } from "./EmptyState";
import { FeedList, FeedMore } from "./FeedList";
import { HoldingsTable } from "./HoldingsTable";
import { LiveStatus } from "./LiveStatus";
import { Segmented } from "./Segmented";
import { UpcomingCard } from "./UpcomingCard";
import { AnimatedNumber, Skeleton } from "./Visuals";

/** Local midnight as an ISO instant: Home's news is only today's. Re-read on every poll. */
function startOfToday(): string {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  return d.toISOString();
}

/**
 * Home, portfolio first (ADR 0016, A), and personal (Cameron 2026-12-20): what you own and how it
 * did since the last close, what's coming (your companies' earnings and the market's dates, ADR
 * 0025), and today's news about your companies. Each updates live. What Reddit is talking about
 * moved to the Explore page; the hard numbers live on their own pages.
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
  const feed = useFeedPages(["today", newsHolding ?? "all"], startOfToday, newsHolding);
  const feedHoldings = feed.first?.holdings ?? [];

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
        {holdings.isPending && <Skeleton lines={7} label="Loading your portfolio (the first load takes a few seconds)" />}
        {holdings.isError && (
          <p className="error" role="alert">
            {holdings.error.message}
          </p>
        )}
        {holdings.data && <Portfolio data={holdings.data} />}
      </section>

      <section className="card home-upcoming" aria-labelledby="upcoming-h">
        <UpcomingCard />
      </section>

      <section className={`card home-news${live ? " card-live" : ""}`} aria-labelledby="news-h">
        <div className="home-head">
          <h2 id="news-h">
            My News Today{feed.first && feed.first.total > 0 ? ` (${feed.first.total})` : ""}
          </h2>
          <a href={hashFor("explore", { tab: "mine", holding: newsHolding })}>All my news ›</a>
        </div>
        <LiveStatus live={live} />
        {feedHoldings.length > 1 && (
          <div className="toolbar">
            <Segmented
              label="Filter today's news by holding"
              value={newsHolding ?? ""}
              onChange={(h) => chooseHolding(h || undefined)}
              options={[
                ["", "All holdings", "Every company behind your money"],
                ...feedHoldings.map((h) => [h, h, `Only the companies you reach through ${h}`] as const),
              ]}
            />
          </div>
        )}
        {feed.isPending && <Skeleton lines={8} label="Loading today's news" />}
        {feed.error && (
          <p className="error" role="alert">
            {feed.error.message}
          </p>
        )}
        {feed.first && feed.items.length === 0 && (
          <p className="muted">
            {newsHolding
              ? `No news yet today for the companies you reach through ${newsHolding}.`
              : "No news yet today for the companies that matter to your portfolio."}
          </p>
        )}
        {feed.first && feed.items.length > 0 && (
          <div className="feed-scroll">
            <FeedList key={newsHolding ?? "all"} items={feed.items} liveCount={feed.liveCount} />
            <FeedMore
              shown={feed.items.length}
              total={feed.first.total}
              hasMore={feed.hasMore}
              loading={feed.loadingMore}
              onMore={feed.loadMore}
            />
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

function Portfolio({ data }: { data: HoldingsResponse }) {
  const change = data.latest_change == null ? null : num(data.latest_change);
  const newest = data.holdings.find((h) => h.latest_at === data.latest_at);
  const unpriced = data.holdings.filter((h) => h.latest_change == null).map((h) => h.ticker);
  const asOf = data.latest_at
    ? priceAsOf(data.latest_at, newest?.latest_delayed ?? false, data.latest_delayed_minutes)
    : null;
  return (
    <>
      <HoldingsTable
        rows={data.holdings}
        cash={data.cash}
        accounts={data.accounts}
        header={
          <div className="hero-row">
            <p className="hero-value" title={asOf ? `At the latest prices, ${asOf}` : undefined}>
              <AnimatedNumber value={num(data.latest_value)} format={money} countUp />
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
        }
      />
    </>
  );
}
