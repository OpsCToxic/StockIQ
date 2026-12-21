import { useBreakingPages, useFeedPages } from "../lib/feedPages";
import { num, percent } from "../lib/format";
import {
  WINDOWS,
  headingFor,
  parseWindow,
  sinceFor,
  sortFor,
  TOP_PER_COMPANY,
  type NewsWindow,
} from "../lib/newsWindow";
import { exploreHash } from "../lib/route";
import { FeedList, FeedMore } from "./FeedList";
import { FilingsPanel } from "./Filings";
import { InfoTip } from "./InfoTip";
import { LiveStatus } from "./LiveStatus";
import { Segmented } from "./Segmented";

type BreakingWindow = "24h" | "3d";
const BREAKING_WINDOWS: readonly (readonly [BreakingWindow, string, string])[] = [
  ["24h", "24 hours", "Stories from the last 24 hours"],
  ["3d", "3 days", "Stories from the last 3 days"],
];
const BREAKING_HOURS: Record<BreakingWindow, number> = { "24h": 24, "3d": 72 };

// Before the first page arrives with the API's sector list, the filter shows Tech and All.
const DEFAULT_SECTOR = "tech";
const FIRST_SECTORS = [{ key: "tech", label: "Tech" }];

/**
 * Breaking news (ADR 0027): the newest stories about any sizeable company, held or not, one per
 * event, in one sector (Tech by default, `#explore?sector=`) or all, over `bwindow`. Companies you reach carry your
 * share. Live, like the personal feed.
 */
export function BreakingCard({ live, params }: { live: boolean; params: URLSearchParams }) {
  const span: BreakingWindow = params.get("bwindow") === "3d" ? "3d" : "24h";
  const sectorParam = params.get("sector") ?? DEFAULT_SECTOR;
  const sector = sectorParam === "all" ? undefined : sectorParam;
  const feed = useBreakingPages(
    span,
    () => new Date(Date.now() - BREAKING_HOURS[span] * 60 * 60 * 1000).toISOString(),
    sector,
  );
  const sectors = feed.first?.sectors ?? FIRST_SECTORS;
  const label = sectors.find((s) => s.key === sector)?.label;
  const choose = (change: { window?: BreakingWindow; sector?: string }) => {
    const next = { window: span, sector: sectorParam, ...change };
    window.location.hash = exploreHash(params, {
      bwindow: next.window === "24h" ? undefined : next.window, // the defaults stay out of the URL
      sector: next.sector === DEFAULT_SECTOR ? undefined : next.sector,
    });
  };
  const rows = feed.items.map((i) => ({
    ...i,
    why: `${i.ticker ? `${i.ticker} · ` : ""}${i.industry}${
      i.your_share != null
        ? ` · ${num(i.your_share) < 0.001 ? "under 0.1%" : percent(i.your_share, 1)} of your portfolio${
            i.your_via.length ? `, through ${i.your_via.join(", ")}` : ""
          }`
        : ""
    }`,
  }));
  return (
    <section className={`card${live ? " card-live" : ""}`} aria-labelledby="breaking-h">
      <div className="card-head">
        <h2 id="breaking-h">{label ? `Breaking ${label.toLowerCase()} news` : "Breaking news"}</h2>
        <InfoTip label="About breaking news">
          <p>The newest stories about any company trading at least $50 million a day, whether you hold it or not. One story per event, as it first broke.</p>
          <p>Sectors come from each company's SEC industry code, grouped by hand. The codes are coarse: Tech is computers, communications equipment, semiconductors and software; Tesla and Amazon count as Consumer, Netflix as Communication &amp; media.</p>
          <p>Opinion pieces and law-firm mailings are left out.</p>
        </InfoTip>
      </div>
      <LiveStatus live={live} />
      <div className="toolbar">
        <Segmented label="Time window" value={span} onChange={(w) => choose({ window: w })} options={BREAKING_WINDOWS} />
        <Segmented
          label="Sector"
          value={sectorParam}
          onChange={(s) => choose({ sector: s })}
          options={[
            ...sectors.map((s) => [s.key, s.label, `Only ${s.label.toLowerCase()} companies`] as const),
            ["all", "All", "Every sector"] as const,
          ]}
        />
      </div>
      {feed.isPending && <p className="muted">Loading…</p>}
      {feed.error && (
        <p className="error" role="alert">
          {feed.error.message}
        </p>
      )}
      {feed.first && rows.length === 0 && (
        <p className="muted">No {label ? `${label.toLowerCase()} ` : ""}stories in this window yet.</p>
      )}
      {feed.first && rows.length > 0 && (
        <>
          <FeedList key={`${span}-${sectorParam}`} items={rows} liveCount={feed.liveCount} />
          <FeedMore
            shown={rows.length}
            total={feed.first.total}
            hasMore={feed.hasMore}
            loading={feed.loadingMore}
            onMore={feed.loadMore}
          />
        </>
      )}
    </section>
  );
}

/**
 * Your news (Explore's "My news" card; Home's "My News Today" scrolls to it): stories about the companies
 * that are at least 1% of your money, or everything inside one holding from 0.1%.
 */
export function MyNewsCard({ live, params }: { live: boolean; params: URLSearchParams }) {
  const holding = params.get("holding") ?? undefined;
  const newsWindow = parseWindow(params.get("window"));
  const choose = (change: { holding?: string; window?: NewsWindow }) => {
    const next = { holding, window: newsWindow, ...change };
    window.location.hash = exploreHash(params, {
      holding: next.holding,
      window: next.window === "today" ? undefined : next.window, // the default stays out of the URL
    });
  };
  // Live: the server pushes when news arrives and the feed is fetched at once. The 5-minute poll
  // stays as the fallback while the stream is down (TanStack Query pauses it in a background tab).
  // The window's start is worked out when the request is made, so it moves forward each time.
  const sort = sortFor(newsWindow);
  const feed = useFeedPages(
    [holding ?? "all", newsWindow],
    () => sinceFor(newsWindow),
    holding,
    sort,
    sort === "impact" ? TOP_PER_COMPANY : undefined,
  );
  const holdings = feed.first?.holdings ?? [];
  return (
    <section className={`card${live ? " card-live" : ""}`} aria-labelledby="mine-h">
      <div className="card-head">
        <h2 id="mine-h">{headingFor(newsWindow).replace(/^News/, "My news").replace(/^Top/, "My top")}</h2>
        <InfoTip label="About your news">
          <p>Stories about the companies that are at least 1% of your money, including those you reach only through a fund. Pick a holding to see every company inside it from 0.1%.</p>
          <p>The short windows are newest first. "Top this month" ranks the last 30 days by how much each story could matter to your money, at most {TOP_PER_COMPANY} per company.</p>
        </InfoTip>
      </div>
      <LiveStatus live={live} />
      <div className="toolbar">
        <Segmented
          label="Time window"
          value={newsWindow}
          onChange={(w) => choose({ window: w })}
          options={WINDOWS.map((w) => [w.key, w.label, w.heading] as const)}
        />
        {holdings.length > 1 && (
          <Segmented
            label="Filter the news by holding"
            value={holding ?? ""}
            onChange={(h) => choose({ holding: h || undefined })}
            options={[
              ["", "All holdings", "Every company that is at least 1% of your money"],
              ...holdings.map((h) => [h, h, `Every company inside ${h}, from 0.1% of your money`] as const),
            ]}
          />
        )}
      </div>
      {feed.isPending && <p className="muted">Loading…</p>}
      {feed.error && (
        <p className="error" role="alert">
          {feed.error.message}
        </p>
      )}
      {feed.first && (
        <>
          <FeedList key={`${holding ?? "all"}-${newsWindow}`} items={feed.items} liveCount={feed.liveCount} />
          <FeedMore
            shown={feed.items.length}
            total={feed.first.total}
            hasMore={feed.hasMore}
            loading={feed.loadingMore}
            onMore={feed.loadMore}
          />
        </>
      )}
    </section>
  );
}

/** The SEC filings of your companies (Explore's "Filings" card). */
export function FilingsCard() {
  return (
    <section className="card" aria-labelledby="filings-h">
      <div className="card-head">
        <h2 id="filings-h">SEC filings</h2>
        <InfoTip label="About SEC filings">
          <p>Newest first, by when each filing became public. Links open the filing on the SEC's EDGAR site.</p>
          <p>8-Ks are filed when something happens (results, a deal, a change of officers); 10-Qs and 10-Ks are the quarterly and annual reports.</p>
          <p>Without a holding: the companies that are at least 1% of your money. With one: every company it reaches at 0.1% or more.</p>
        </InfoTip>
      </div>
      <FilingsPanel />
    </section>
  );
}
