import { useQuery } from "@tanstack/react-query";
import { fetchFeed } from "../api/client";
import { WINDOWS, headingFor, parseWindow, sinceFor, type NewsWindow } from "../lib/newsWindow";
import { hashFor, parseHash } from "../lib/route";
import { useLiveNews } from "../lib/liveNews";
import { FeedList } from "./FeedList";
import { LiveStatus } from "./LiveStatus";

const FEED_POLL_MS = 5 * 60_000; // the news source's own cadence (ADR 0009, F)
const PAGE_SIZE = 500; // the API's cap: a whole day (about 200 stories) fits

interface Filters {
  holding?: string;
  window: NewsWindow;
}

/**
 * The second-order feed on its own page, newest first. Filters, kept in the URL so a view is
 * linkable (`#news?holding=VOO&window=7d`):
 * - holding: only the companies that holding reaches;
 * - window: today (the default), or the last 3, 7 or 30 days.
 */
export function News() {
  // The app re-renders on every hash change, so reading the URL here is always current.
  const params = parseHash(window.location.hash).params;
  const filters: Filters = {
    holding: params.get("holding") ?? undefined,
    window: parseWindow(params.get("window")),
  };
  const choose = (change: Partial<Filters>) => {
    const next = { ...filters, ...change };
    window.location.hash = hashFor("news", {
      holding: next.holding,
      window: next.window === "today" ? undefined : next.window, // the default stays out of the URL
    });
  };
  // Live: the server pushes when news arrives and the feed is fetched at once. The 5-minute poll
  // stays as the fallback while the stream is down (TanStack Query pauses it in a background tab).
  // The window's start is worked out when the request is made, so it moves forward each time.
  const live = useLiveNews();
  const feed = useQuery({
    queryKey: ["feed", filters.holding ?? "all", filters.window],
    queryFn: () => fetchFeed(sinceFor(filters.window), filters.holding, "newest", PAGE_SIZE),
    refetchInterval: FEED_POLL_MS,
    placeholderData: (previous) => previous, // keep the list on screen while a filter loads
  });
  const holdings = feed.data?.holdings ?? [];
  return (
    <div className="page">
      <section className="card" aria-labelledby="feed-h">
        <h2 id="feed-h">{headingFor(filters.window)}</h2>
        <p className="muted">
          Newest first. Companies you reach only through a fund are included.
        </p>
        <LiveStatus live={live} />

        <div className="day-chips" role="group" aria-label="Time window">
          <span className="muted">When:</span>
          {WINDOWS.map((w) => (
            <button
              key={w.key}
              type="button"
              className={w.key === filters.window ? "chip-button selected" : "chip-button"}
              aria-pressed={w.key === filters.window}
              onClick={() => choose({ window: w.key })}
            >
              {w.label}
            </button>
          ))}
        </div>

        {holdings.length > 1 && (
          <div className="day-chips" role="group" aria-label="Filter the news by holding">
            <span className="muted">Holding:</span>
            {[undefined, ...holdings].map((h) => (
              <button
                key={h ?? "all"}
                type="button"
                className={h === filters.holding ? "chip-button selected" : "chip-button"}
                aria-pressed={h === filters.holding}
                onClick={() => choose({ holding: h })}
              >
                {h ?? "All holdings"}
              </button>
            ))}
          </div>
        )}
        {filters.holding && (
          <p className="muted">
            Only companies you reach through {filters.holding}.
          </p>
        )}

        {feed.isPending && <p className="muted">Loading…</p>}
        {feed.isError && (
          <p className="error" role="alert">
            {feed.error.message}
          </p>
        )}
        {feed.data && (
          <FeedList key={`${filters.holding ?? "all"}-${filters.window}`} items={feed.data.items} />
        )}
        {feed.data && feed.data.items.length === PAGE_SIZE && (
          <p className="muted">
            Showing the newest {PAGE_SIZE}. Narrow the window or pick a holding to see older ones.
          </p>
        )}
      </section>
    </div>
  );
}
