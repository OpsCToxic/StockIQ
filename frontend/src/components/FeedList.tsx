import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { FeedItem } from "../api/types";
import { TONE_NOTE, toneDetail, toneWord } from "../lib/labels";
import { useOpenCompany } from "../lib/openCompany";
import { hueFor } from "./Visuals";

/** What a row needs: the personal feed's items, or Explore's breaking news with its own line. */
export type FeedRow = Pick<
  FeedItem,
  "id" | "headline" | "summary" | "publisher" | "url" | "known_at" | "company_id" | "company" | "event_type" | "tone"
> & { why?: string | null };

interface Props {
  items: FeedRow[];
  liveCount?: number; // only the first this many can be new arrivals (the first page); default all
}

const NEW_FOR_MS = 60_000; // how long an arrival keeps its "New" mark

/**
 * When each story first appeared in this list. What is there on the first render is not new; a
 * story that turns up later at the top (pushed by the live stream) is, for a minute. Older pages
 * loaded on request are history, never new. A parent that changes filters remounts the list (a
 * `key`), so switching filters never marks a whole page as new.
 */
function useArrivals(items: FeedRow[], liveCount: number): Map<number, number> {
  const arrivals = useRef<Map<number, number> | null>(null);
  if (arrivals.current === null) {
    arrivals.current = new Map(items.map((i) => [i.id, 0]));
  }
  const now = Date.now();
  items.forEach((i, index) => {
    if (!arrivals.current!.has(i.id)) arrivals.current!.set(i.id, index < liveCount ? now : 0);
  });
  return arrivals.current;
}

/** "Show more" under a paged feed: how many are left, and a button that loads the next page. */
export function FeedMore({ shown, total, hasMore, loading, onMore }: {
  shown: number;
  total: number;
  hasMore: boolean;
  loading: boolean;
  onMore: () => void;
}) {
  if (!hasMore) return null;
  return (
    <div className="feed-more">
      <span className="muted">
        Showing {shown} of {total}
      </span>
      <button type="button" className="chip-button" onClick={onMore} disabled={loading}>
        {loading ? "Loading…" : "Show older stories"}
      </button>
    </div>
  );
}

const TIME = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

/**
 * The second-order feed: news ranked by how much it could matter to your money, including
 * companies you hold only through a fund or a swap. Headline, summary and link only.
 */
export function FeedList({ items, liveCount = items.length }: Props) {
  const openCompany = useOpenCompany();
  const arrivals = useArrivals(items, liveCount);
  const now = Date.now();
  const isNew = (id: number) => now - (arrivals.get(id) ?? 0) < NEW_FOR_MS;
  // Re-render once the newest "New" mark has expired, so it does not linger until the next update.
  const [, expire] = useState(0);
  const newest = Math.max(0, ...items.map((i) => arrivals.get(i.id) ?? 0));
  useEffect(() => {
    const left = newest + NEW_FOR_MS - Date.now();
    if (!newest || left <= 0) return;
    const timer = window.setTimeout(() => expire((n) => n + 1), left);
    return () => window.clearTimeout(timer);
  }, [newest]);
  if (items.length === 0) {
    return <p className="muted">No news in this window for the companies that matter to your portfolio.</p>;
  }
  return (
    <>
    <ol className="feed" aria-live="polite">
      {items.map((item) => (
        <li key={item.id} className={isNew(item.id) ? "feed-item feed-new" : "feed-item"}>
          <div className="feed-head">
            {isNew(item.id) && <span className="chip new-chip">New</span>}
            {item.publisher && (
              <span
                className="chip source-chip"
                style={{ "--src-hue": hueFor(item.publisher) } as CSSProperties}
                title={`Source: ${item.publisher}`}
              >
                {item.publisher}
              </span>
            )}
            <button type="button" className="company-link" onClick={() => openCompany(item.company_id)}>
              {item.company}
            </button>
            {item.tone && (
              <span className={`chip tone-chip tone-${item.tone.label}`} title={toneDetail(item.tone)}>
                {toneWord(item.tone)}
              </span>
            )}
            {item.event_type && <span className="chip">{item.event_type.replace(/_/g, " ")}</span>}
            <span className="muted">{TIME.format(new Date(item.known_at))}</span>
          </div>
          <a href={item.url} target="_blank" rel="noopener noreferrer" className="feed-headline">
            {item.headline}
          </a>
          {item.summary && <p className="feed-summary">{shorten(item.summary, 220)}</p>}
          {item.why && <p className="muted feed-why">{item.why}</p>}
        </li>
      ))}
    </ol>
    {items.some((item) => item.tone) && <p className="muted feed-note">{TONE_NOTE}</p>}
    </>
  );
}

function shorten(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1).trimEnd()}…`;
}
