import type { Social, SocialCompany } from "../api/types";
import { attentionPill, dataThrough, shortName, toneWord } from "../lib/labels";

const SUBREDDITS = "r/wallstreetbets, r/stocks, r/investing, r/StockMarket, r/options and r/pennystocks";

/** When the data ends, as a chip for the card's header; the archive's lag is in its hover. */
export function SocialAsOf({ data }: { data: Social }) {
  if (data.data_through == null) return null;
  return (
    <span
      className="pill pill-muted"
      title="The Reddit archive runs behind Reddit: this is the latest 24 hours it has, not the last 24 hours."
    >
      {dataThrough(data.data_through).replace("data through", "Data:")}
    </span>
  );
}

/**
 * The most-discussed of your companies on Reddit (ADR 0024), one row of chips each: posts,
 * attention against its own 30 days, and FinBERT's tone once there are enough labelled posts.
 * The explanations live in the chips' hover text and the notes; the posts fold away.
 */
export function SocialCard({ data }: { data: Social }) {
  if (data.data_through == null) {
    return <p className="muted">No Reddit posts collected yet.</p>;
  }
  return (
    <>
      {data.companies.length === 0 ? (
        <p className="muted">None of your companies has {data.min_posts}+ posts right now.</p>
      ) : (
        <ul className="social-rows">
          {data.companies.map((c) => (
            <Company key={c.company_id} c={c} minTone={data.min_tone} />
          ))}
        </ul>
      )}
      <details className="notes">
        <summary>About these numbers</summary>
        <ul>
          <li>
            Posts in the latest 24 hours of data from {SUBREDDITS} that name the company (a cashtag,
            its name, or its ticker next to words about trading). Removed and deleted posts are not
            counted; companies need {data.min_posts}+ posts to appear.
          </li>
          <li>
            "Usual" is the company's own average over the {data.baseline_days} days before, or as
            many as have been collected.
          </li>
          <li>
            Tone is a model's reading (FinBERT), not checked by hand and not a forecast, shown from{" "}
            {data.min_tone} labelled posts.
          </li>
        </ul>
      </details>
    </>
  );
}

function Company({ c, minTone }: { c: SocialCompany; minTone: number }) {
  const count = (k: string) => c.tone[k] ?? 0;
  const labelled = count("positive") + count("negative") + count("neutral");
  const attention = attentionPill(c.ratio, c.usual);
  const leaning = c.tone_shown ? dominant(c.tone) : null;
  return (
    <li className="social-row">
      <div className="social-line">
        <b
          className="social-name"
          title={`${c.name} · ${(c.share * 100).toFixed(1)}% of your money, through ${c.via.join(", ")}`}
        >
          {shortName(c.name)}
        </b>
        <span className="pill" title={`${c.posts} posts by ${c.authors} people in the latest 24 hours of data`}>
          {c.posts} posts
        </span>
        <span
          className={`pill pill-${attention.kind}`}
          title={`Usually ${c.usual.toFixed(1)} posts a day over the last ${c.baseline_days} days`}
        >
          {attention.text}
        </span>
        {leaning ? (
          <span
            className={`pill ${leaning === "positive" ? "pill-gain" : leaning === "negative" ? "pill-loss" : ""}`}
            title={`${count("positive")} positive, ${count("negative")} negative, ${count("neutral")} neutral · FinBERT, unverified, not a forecast`}
          >
            {toneWord({ label: leaning })}
          </span>
        ) : (
          <span className="pill pill-empty" title={`Tone needs ${minTone} labelled posts; ${labelled} so far`}>
            Tone —
          </span>
        )}
      </div>
      {c.top.length > 0 && (
        <details className="social-more">
          <summary>
            {c.top.length} top post{c.top.length === 1 ? "" : "s"}
          </summary>
          <ul className="social-posts">
            {c.top.map((p) => (
              <li key={p.url}>
                <a href={p.url} target="_blank" rel="noopener noreferrer">
                  {p.title}
                </a>{" "}
                <span className="muted">r/{p.subreddit}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

function dominant(tone: Record<string, number>): string {
  return Object.entries(tone).sort((a, b) => b[1] - a[1])[0]?.[0] ?? "neutral";
}
