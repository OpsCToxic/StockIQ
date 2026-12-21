import { useQuery } from "@tanstack/react-query";
import { useState, type CSSProperties, type ReactNode } from "react";
import { fetchTrending } from "../api/client";
import type { PriceQuote, SocialPost, Trending, TrendingItem, TrendingWindow } from "../api/types";
import { percent, price, signedPercent } from "../lib/format";
import { attentionPill, dataThrough, shortName, toneWord } from "../lib/labels";
import { useOpenCompany } from "../lib/openCompany";
import { InfoTip } from "./InfoTip";
import { Segmented } from "./Segmented";
import { Skeleton, Sparkline, TokenAvatar, ToneBar } from "./Visuals";

const POLL_MS = 5 * 60_000; // the social worker's cadence; the live stream refetches sooner
const FIRST = 10; // rows shown before "Show all" (the Explore page shows more)
const HOT = 2; // from twice the usual, the attention badge glows
const WINDOWS: readonly { key: TrendingWindow; label: string; noun: string }[] = [
  { key: "day", label: "24h", noun: "day" },
  { key: "week", label: "7 days", noun: "week" },
];

type Show = "all" | "yours";
type Sort = "posts" | "rising";

/**
 * What's popping (ADR 0024): every company the investing subreddits talk about, held or not, as
 * one ranked list. Each row is a token badge and ticker, a 30-day spark line of posts a day, the
 * week's posts, a heat badge against its own usual, and a tone bar; the stocks you own yourself are
 * marked "Yours" (not those only inside a fund). A row opens to tiles, the latest close, the
 * subreddit mix and the top posts, and from there to the company sheet.
 * The list is capped server-side and folds after ten rows, so it stays one card however many
 * companies the subreddits or your portfolio reach.
 */
export function Popping({ first = FIRST }: { first?: number }) {
  const [period, setPeriod] = useState<TrendingWindow>("week");
  const [show, setShow] = useState<Show>("all");
  const [sort, setSort] = useState<Sort>("posts");
  const [expanded, setExpanded] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const trending = useQuery({
    queryKey: ["social", "trending", period],
    queryFn: () => fetchTrending(period),
    refetchInterval: POLL_MS,
    placeholderData: (previous) => previous, // keep the list while the other period loads
  });
  const data = trending.data;
  const noun = WINDOWS.find((w) => w.key === period)?.noun ?? "day";

  return (
    <>
      <div className="home-head">
        <h2 id="social-h">
          What's popping{" "}
          <InfoTip label="About What's popping">
            <p>What fifteen investing subreddits are talking about, whether you hold it or not, ranked by posts.</p>
            <p>"Yours" marks the stocks you own directly. Tone is a model's reading of each post, not checked by hand.</p>
          </InfoTip>
        </h2>
        {data?.data_through && (
          <span
            className="pill pill-muted"
            title="The Reddit archive runs behind Reddit: this is the latest data it has, not the last few hours."
          >
            {dataThrough(data.data_through).replace("data through", "Data:")}
          </span>
        )}
      </div>
      {trending.isPending && <Skeleton lines={6} label="Loading what's popping" />}
      {trending.isError && (
        <p className="error" role="alert">
          {trending.error.message}
        </p>
      )}
      {data && (
        <Body
          data={data}
          noun={noun}
          period={period}
          setPeriod={(p) => {
            setPeriod(p);
            setOpen(null);
          }}
          show={show}
          setShow={setShow}
          sort={sort}
          setSort={setSort}
          expanded={expanded}
          setExpanded={setExpanded}
          open={open}
          setOpen={setOpen}
          refetching={trending.isFetching && trending.isPlaceholderData}
          first={first}
        />
      )}
    </>
  );
}

function Body(props: {
  data: Trending;
  noun: string;
  period: TrendingWindow;
  setPeriod: (p: TrendingWindow) => void;
  show: Show;
  setShow: (s: Show) => void;
  sort: Sort;
  setSort: (s: Sort) => void;
  expanded: boolean;
  setExpanded: (e: boolean) => void;
  open: number | null;
  setOpen: (id: number | null) => void;
  refetching: boolean;
  first: number;
}) {
  const { data, noun, show, setShow, sort, setSort, expanded, setExpanded, open, setOpen } = props;
  if (data.data_through == null) return <p className="muted">No Reddit posts collected yet.</p>;
  const yours = data.items.filter((i) => i.direct);
  const listed = sortItems(show === "yours" ? yours : data.items, sort, data.few_posts);
  const visible = expanded ? listed : listed.slice(0, props.first);
  return (
    <>
      <div className="pop-toolbar">
        <Segmented
          label="Which companies"
          value={show}
          onChange={setShow}
          options={[
            ["all", `All ${data.items.length}`, "Every company the subreddits talk about"],
            ["yours", `Yours ${yours.length}`, "Only the stocks you own yourself, not those inside your funds"],
          ]}
        />
        <Segmented
          label="Order"
          value={sort}
          onChange={setSort}
          options={[
            ["posts", "Top", "Most posts first"],
            ["rising", "Rising", "Biggest jump against its own usual first; new ones lead"],
          ]}
        />
        <Segmented
          label="Period"
          value={props.period}
          onChange={props.setPeriod}
          options={WINDOWS.map((w) => [w.key, w.label, `Posts in the latest ${w.noun} of data`] as const)}
        />
      </div>
      <div className={`feed-scroll${props.refetching ? " refetching" : ""}`}>
        {listed.length === 0 ? (
          <p className="muted">
            {show === "yours"
              ? `None of the stocks you own has ${data.min_posts}+ posts in the latest ${noun} of data.`
              : `No company has ${data.min_posts}+ posts in the latest ${noun} of data.`}
          </p>
        ) : (
          <ol className="pop-list">
            {visible.map((item, i) => (
              <Row
                key={item.company_id}
                item={item}
                rank={i + 1}
                noun={noun}
                minTone={data.min_tone}
                fewPosts={data.few_posts}
                open={open === item.company_id}
                onToggle={() => setOpen(open === item.company_id ? null : item.company_id)}
              />
            ))}
          </ol>
        )}
        {listed.length > props.first && (
          <button type="button" className="link pop-more" onClick={() => setExpanded(!expanded)}>
            {expanded ? "Show fewer" : `Show all ${listed.length}`}
          </button>
        )}
      </div>
    </>
  );
}

function Row(props: {
  item: TrendingItem;
  rank: number;
  noun: string;
  minTone: number;
  fewPosts: number;
  open: boolean;
  onToggle: () => void;
}) {
  const { item, rank, noun, minTone, fewPosts, open, onToggle } = props;
  const thin = item.posts < fewPosts;
  const name = shortName(item.name);
  const symbol = item.ticker ?? name;
  const detailId = `pop-${item.company_id}`;
  return (
    <li
      className={`pop-row${item.direct ? " held" : ""}${thin ? " thin" : ""}${open ? " open" : ""}`}
      title={thin ? `Only ${item.posts} posts: too few to read much into` : undefined}
    >
      <button type="button" className="pop-main" aria-expanded={open} aria-controls={detailId} onClick={onToggle}>
        <span className="pop-rank">{rank}</span>
        <TokenAvatar symbol={symbol} size={26} />
        <span className="pop-id">
          <span className="pop-ticker">{symbol}</span>
          <span className="pop-name">{item.ticker ? name : ""}</span>
          {item.direct && <span className="pop-yours">Yours</span>}
        </span>
        <Sparkline values={item.series} width={64} height={22} tone="accent" label={`Posts a day over ${item.series.length} days`} />
        <span className="pop-stats">
          <span className="pop-posts">
            <b>{item.posts}</b> posts
          </span>
          <Heat item={item} thin={thin} />
          <ToneBar tone={item.tone} shown={item.tone_shown} width={40} minimum={minTone} />
        </span>
      </button>
      {open && (
        <div className="pop-detail" id={detailId}>
          <BuzzDetail item={item} noun={noun} minTone={minTone} thin={thin} />
        </div>
      )}
    </li>
  );
}

/** The attention badge: glowing from HOT times the usual. Too few posts show no ratio at all. */
function Heat({ item, thin }: { item: TrendingItem; thin: boolean }) {
  if (thin) {
    return (
      <span className="pop-att" title="Too few posts to compare with its usual">
        few
      </span>
    );
  }
  const attention = attentionPill(item.ratio, item.usual);
  const hot = attention.kind === "up" && (item.ratio ?? 0) >= HOT;
  return (
    <span className={`pop-att pop-att-${attention.kind}${hot ? " hot" : ""}`} title={attention.text}>
      {compact(attention.kind, item.ratio)}
    </span>
  );
}

/**
 * What a company's Reddit week looks like: four tiles, the latest close, the posts a day, the
 * subreddit mix and the top posts. Used in the opened row and in the company sheet's Buzz tab.
 */
export function BuzzDetail(props: { item: TrendingItem; noun: string; minTone: number; thin?: boolean; inSheet?: boolean }) {
  const { item, noun, minTone, thin = false, inSheet = false } = props;
  const openCompany = useOpenCompany();
  const attention = attentionPill(item.ratio, item.usual);
  const pos = item.tone.positive ?? 0;
  const neu = item.tone.neutral ?? 0;
  const neg = item.tone.negative ?? 0;
  return (
    <>
      <div className="tiles">
        <Tile label="Posts" value={String(item.posts)} note={thin ? "too few to read much into" : `latest ${noun}`} />
        <Tile label="People" value={String(item.authors)} note="posting" />
        <Tile
          label="vs usual"
          value={thin ? "—" : attention.kind === "new" ? "New" : `${(item.ratio ?? 0).toFixed(1)}×`}
          note={
            attention.kind === "new"
              ? `none in the ${item.baseline_days || "few"} days before`
              : `usually ${item.usual.toFixed(item.usual >= 10 ? 0 : 1)} a ${noun}`
          }
          tone={!thin && attention.kind === "up" ? "hot" : undefined}
        />
        <Tile
          label="Tone"
          value={
            item.tone_shown ? (
              <>
                <span className="gain">{pos}</span>/<span className="muted">{neu}</span>/<span className="loss">{neg}</span>
              </>
            ) : (
              "—"
            )
          }
          note={item.tone_shown ? "pos / neu / neg" : `from ${minTone} labelled`}
        />
      </div>
      {!inSheet && item.price && <PriceLine q={item.price} />}
      {item.series.length > 1 && (
        <div className="buzz-series">
          <span className="muted">Posts a day, last {item.series.length} days</span>
          <Sparkline values={item.series} width={inSheet ? 440 : 300} height={40} area tone="accent" label={`Posts a day: ${item.series.join(", ")}`} />
        </div>
      )}
      <SubredditMix subs={item.subreddits} />
      {!inSheet && item.share != null && (
        <p className="path-chips">
          <span className="muted">Your exposure</span>
          {item.via.map((v) => (
            <span key={v} className="chip path-chip">
              {v} → {item.ticker ?? shortName(item.name)}
            </span>
          ))}
          <b>{percent(item.share, 1)}</b>
        </p>
      )}
      {/* The sheet lists every post (CompanyPosts); a row here previews the top three. */}
      {!inSheet && item.top.length > 0 && (
        <ul className="post-cards">
          {item.top.map((p) => (
            <PostCard key={p.url} p={p} />
          ))}
        </ul>
      )}
      {!inSheet && (
        <button type="button" className="sheet-open" onClick={() => openCompany(item.company_id)}>
          Open {item.ticker ?? shortName(item.name)} ›
        </button>
      )}
    </>
  );
}

function Tile(props: { label: string; value: ReactNode; note: string; tone?: "hot" }) {
  return (
    <div className={`tile${props.tone ? ` tile-${props.tone}` : ""}`}>
      <span className="tile-label">{props.label}</span>
      <span className="tile-value">{props.value}</span>
      <span className="tile-note">{props.note}</span>
    </div>
  );
}

/** "RKLB $24.10 ▲ +2.1% on Dec 18" with the month's closes. */
export function PriceLine({ q }: { q: PriceQuote }) {
  const r = q.day_return;
  const dir = r == null ? "" : r > 0 ? "gain" : r < 0 ? "loss" : "";
  return (
    <p className="price-line">
      <b>{q.ticker}</b>
      <span className="price-now">{price(q.close)}</span>
      {r != null && (
        <span className={`chip move-chip ${dir}`}>
          {r > 0 ? "▲" : r < 0 ? "▼" : "–"} {signedPercent(r, 1)}
        </span>
      )}
      <span className="muted">close {SHORT_DAY.format(new Date(`${q.date}T12:00:00Z`))}</span>
      <Sparkline values={q.closes} width={90} height={22} label={`Daily closes since ${q.closes_from}`} />
    </p>
  );
}

/** One stacked bar of where the posts came from, with a legend. */
function SubredditMix({ subs }: { subs: Record<string, number> }) {
  const entries = Object.entries(subs);
  const total = entries.reduce((s, [, n]) => s + n, 0);
  if (total === 0) return null;
  return (
    <div className="sub-mix">
      <span className="stack" role="img" aria-label={entries.map(([s, n]) => `r/${s} ${n}`).join(", ")}>
        {entries.map(([sub, n]) => (
          <span key={sub} style={{ flexGrow: n, "--sub-hue": subHue(sub) } as CSSProperties} title={`r/${sub}: ${n}`} />
        ))}
      </span>
      <ul className="legend">
        {entries.map(([sub, n]) => (
          <li key={sub}>
            <span className="legend-dot" style={{ "--sub-hue": subHue(sub) } as CSSProperties} />
            r/{sub}&nbsp;<b>{n}</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One Reddit post as a card: subreddit, score as first fetched, tone, age and title. */
export function PostCard({ p }: { p: SocialPost }) {
  return (
    <li>
      <a href={p.url} target="_blank" rel="noopener noreferrer" className="post-card">
        <span className="post-meta">
          <span className="chip sub-chip" style={{ "--sub-hue": subHue(p.subreddit) } as CSSProperties}>
            r/{p.subreddit}
          </span>
          {p.score != null && <span className="post-score">▲ {p.score}</span>}
          {p.tone && <span className={`chip tone-chip tone-${p.tone}`}>{toneWord({ label: p.tone })}</span>}
          <span className="muted">{ago(p.created_at)}</span>
        </span>
        <span className="post-title">{p.title}</span>
      </a>
    </li>
  );
}

/** Each subreddit keeps one hue, spread round the wheel. */
function subHue(sub: string): number {
  let h = 7;
  for (const ch of sub.toLowerCase()) h = (h * 37 + ch.charCodeAt(0)) % 360;
  return h;
}

const SHORT_DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

/** "3h ago", "2d ago". */
export function ago(iso: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60_000));
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

/** The row's short attention mark; the sentence is in the opened row. */
function compact(kind: string, ratio: number | null): string {
  if (kind === "new") return "New";
  if (kind === "up" && ratio != null) return `▲ ${ratio.toFixed(1)}×`;
  if (kind === "down") return "▼ Quiet";
  return "≈ Usual";
}

/**
 * "Rising" puts the companies with no posts before first, then the biggest jump; rows with too
 * few posts to compare go last, so a single post against a tiny usual does not top the list.
 */
function sortItems(items: TrendingItem[], sort: Sort, fewPosts: number): TrendingItem[] {
  if (sort === "posts") return items; // the server's order: most posts, then most authors
  const thin = (i: TrendingItem) => Number(i.posts < fewPosts);
  return [...items].sort(
    (a, b) => thin(a) - thin(b) || (b.ratio ?? Infinity) - (a.ratio ?? Infinity) || b.posts - a.posts,
  );
}
