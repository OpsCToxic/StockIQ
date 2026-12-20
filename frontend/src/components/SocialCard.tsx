import type { Social, SocialCompany } from "../api/types";
import { percent } from "../lib/format";
import { attentionWord, dataThrough, leaningWord, toneWord } from "../lib/labels";

const SUBREDDITS = "r/wallstreetbets, r/stocks, r/investing, r/StockMarket, r/options and r/pennystocks";

/**
 * The most-discussed of your companies on Reddit in the latest 24 hours of data (ADR 0024): how
 * that compares with each one's own 30 days, FinBERT's tone when there are enough posts, and the
 * top posts. Counts are always shown; nothing is listed under the API's minimum.
 */
export function SocialCard({ data }: { data: Social }) {
  if (data.data_through == null) {
    return <p className="muted">No Reddit posts collected yet.</p>;
  }
  return (
    <>
      <p className="muted social-asof">
        {capitalise(dataThrough(data.data_through))}. The archive runs behind Reddit, so this is the
        latest 24 hours it has, not the last 24 hours.
      </p>
      {data.companies.length === 0 ? (
        <p className="muted">
          None of your companies had {data.min_posts} or more posts in those 24 hours.
        </p>
      ) : (
        <ol className="feed social-list">
          {data.companies.map((c) => (
            <Company key={c.company_id} c={c} minTone={data.min_tone} />
          ))}
        </ol>
      )}
      <details className="notes">
        <summary>About these numbers</summary>
        <ul>
          <li>
            Posts from {SUBREDDITS}, counted when they name the company (a cashtag, its name, or its
            ticker next to words about trading). Removed and deleted posts are not counted.
          </li>
          <li>
            "Usual" is the company's own average over the {data.baseline_days} days before, or as
            many of them as have been collected.
          </li>
          <li>
            Tone is a model's reading (FinBERT) of each post's title and opening: not checked by
            hand, shown only from {data.min_tone} labelled posts, and not a forecast.
          </li>
        </ul>
      </details>
    </>
  );
}

function Company({ c, minTone }: { c: SocialCompany; minTone: number }) {
  const count = (k: string) => c.tone[k] ?? 0;
  const labelled = count("positive") + count("negative") + count("neutral");
  const leaning = c.tone_shown ? leaningWord(dominant(c.tone)) : null;
  return (
    <li className="feed-item">
      <div className="feed-head">
        <b>{c.name}</b>
        <span className="chip">{attentionWord(c.ratio, c.usual)}</span>
        <span className="muted">
          {c.posts} posts by {c.authors} people · usually {c.usual.toFixed(1)} a day ·{" "}
          {percent(c.share, 1)} of your money{c.via.length ? `, through ${c.via.join(", ")}` : ""}
        </span>
      </div>
      <p className="feed-summary">
        {leaning ? (
          <span title={`${count("positive")} positive, ${count("negative")} negative, ${count("neutral")} neutral (FinBERT, unverified)`}>
            Tone: {leaning}
          </span>
        ) : (
          <span className="muted">
            Tone: too few labelled posts ({labelled} of the {minTone} needed)
          </span>
        )}
      </p>
      <ul className="social-posts">
        {c.top.map((p) => (
          <li key={p.url}>
            <a href={p.url} target="_blank" rel="noopener noreferrer">
              {p.title}
            </a>{" "}
            <span className="muted">
              r/{p.subreddit}
              {p.score != null ? ` · ${p.score} point${p.score === 1 ? "" : "s"}` : ""}
              {p.tone ? ` · ${toneWord({ label: p.tone }).toLowerCase()}` : ""}
            </span>
          </li>
        ))}
      </ul>
    </li>
  );
}

function capitalise(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function dominant(tone: Record<string, number>): string {
  return Object.entries(tone).sort((a, b) => b[1] - a[1])[0]?.[0] ?? "neutral";
}
