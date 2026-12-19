import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { FeedItem } from "../api/types";
import { TONE_NOTE, toneDetail, toneWord } from "../lib/labels";

interface Props {
  items: FeedItem[];
}

const NEW_FOR_MS = 60_000; // how long an arrival keeps its "New" mark

/**
 * When each story first appeared in this list. What is there on the first render is not new; a
 * story that turns up later (pushed by the live stream) is, for a minute. A parent that changes
 * filters remounts the list (a `key`), so switching filters never marks a whole page as new.
 */
function useArrivals(items: FeedItem[]): Map<number, number> {
  const arrivals = useRef<Map<number, number> | null>(null);
  if (arrivals.current === null) {
    arrivals.current = new Map(items.map((i) => [i.id, 0]));
  }
  const now = Date.now();
  for (const i of items) {
    if (!arrivals.current.has(i.id)) arrivals.current.set(i.id, now);
  }
  return arrivals.current;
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
export function FeedList({ items }: Props) {
  const arrivals = useArrivals(items);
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
            <b>{item.company}</b>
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
          <p className="muted feed-why">
            {item.why}
          </p>
        </li>
      ))}
    </ol>
    {items.some((item) => item.tone) && <p className="muted feed-note">{TONE_NOTE}</p>}
    </>
  );
}

/** A stable hue per publisher, so each source keeps its colour everywhere it appears. */
function hueFor(name: string): number {
  let h = 0;
  for (const ch of name.toLowerCase()) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return h;
}

function shorten(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, max - 1).trimEnd()}…`;
}
