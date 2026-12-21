import { useQuery } from "@tanstack/react-query";
import { fetchMovers } from "../api/client";
import type { Mover, MoverWindow, Movers as MoversData } from "../api/types";
import { num, price, signedPercent } from "../lib/format";
import { shortName } from "../lib/labels";
import { useOpenCompany } from "../lib/openCompany";
import { exploreHash } from "../lib/route";
import { InfoTip } from "./InfoTip";
import { Segmented } from "./Segmented";
import { TokenAvatar } from "./Visuals";

const POLL_MS = 30 * 60_000; // daily closes change once a night; the `prices` event refetches too
const DAY = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
const SHORT = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const day = (iso: string, format = SHORT) => format.format(new Date(`${iso}T00:00:00Z`));

const WINDOWS: readonly (readonly [MoverWindow, string, string])[] = [
  ["day", "Day", "The last close against the one before"],
  ["week", "Week", "The last close against five trading days earlier"],
  ["month", "Month", "The last close against 21 trading days earlier"],
];
const SPAN: Record<MoverWindow, string> = { day: "last two daily closes", week: "last close and the one five trading days earlier", month: "last close and the one 21 trading days earlier" };

/**
 * Explore's top winners and losers (Cameron 2026-12-21): the biggest moves over the last day,
 * week or month of daily closes (`#explore?mwindow=week`; one choice for both cards), across
 * every US company, not only yours. Daily closes, so the cards say which
 * session they are; funds, penny stocks and thinly traded stocks are left out by the API. A row
 * opens the company sheet; the line under it is the newest story about the company, when there is
 * one. What moved, not what will.
 */
export function Movers({ params }: { params: URLSearchParams }) {
  const span = WINDOWS.find(([key]) => key === params.get("mwindow"))?.[0] ?? "day";
  const movers = useQuery({
    queryKey: ["market", "movers", span],
    queryFn: () => fetchMovers(span),
    refetchInterval: POLL_MS,
    placeholderData: (previous) => previous, // keep the lists while another period loads
  });
  const choose = (w: MoverWindow) => {
    window.location.hash = exploreHash(params, { mwindow: w === "day" ? undefined : w });
  };
  // While another period loads, the lists on screen are still the previous one's.
  const stale = movers.isPlaceholderData;
  return (
    <>
      <MoverCard side="winners" title="Top winners" query={movers} span={span} onSpan={choose} stale={stale} />
      <MoverCard side="losers" title="Top losers" query={movers} span={span} onSpan={choose} stale={stale} />
    </>
  );
}

function MoverCard(props: {
  side: "winners" | "losers";
  title: string;
  query: { data?: MoversData; isPending: boolean; isError: boolean; error: Error | null };
  span: MoverWindow;
  onSpan: (w: MoverWindow) => void;
  stale: boolean;
}) {
  const { side, title, query, span, onSpan, stale } = props;
  const data = query.data;
  const rows = data?.[side] ?? [];
  const id = `movers-${side}-h`;
  return (
    <section className={`card movers movers-${side}`} aria-labelledby={id}>
      <div className="card-head">
        <h2 id={id}>{title}</h2>
        <Segmented label={`${title}: period`} value={span} onChange={onSpan} options={WINDOWS} />
        {data?.session && (
          <span className="pill pill-muted" title="Daily closes: the latest finished session, not right now">
            {span === "day" || !data.prev_session
              ? `Close ${day(data.session, DAY)}`
              : `${day(data.prev_session)} to ${day(data.session)}`}
          </span>
        )}
        <InfoTip label={`About ${title.toLowerCase()}`}>
          <p>
            The biggest {side === "winners" ? "gains" : "losses"} between the {SPAN[span]}, across every US
            company with prices here, held or not. Daily closes arrive overnight, so this is the latest finished
            session, not right now.
          </p>
          {data && (
            <p>
              Left out: funds and other exchange-traded products, stocks that closed under {price(data.min_price)} at
              the start, stocks that traded under ${Math.round(num(data.min_dollar_volume) / 1e6)} million on the last
              day, and companies listed part-way through. {data.considered.toLocaleString("en-US")} companies were ranked.
            </p>
          )}
          <p>The line under a company is the newest story about it in that time. It may not be why it moved. A big move is not a reason to buy or sell.</p>
        </InfoTip>
      </div>
      {query.isPending && <p className="muted">Loading…</p>}
      {query.isError && (
        <p className="error" role="alert">
          {query.error?.message}
        </p>
      )}
      {data && rows.length === 0 && (
        <p className="muted">
          {!data.session
            ? "No daily prices loaded yet."
            : !data.prev_session
              ? `Not enough daily prices stored yet for a ${span}.`
              : `No ${side} passed the filters.`}
        </p>
      )}
      {rows.length > 0 && (
        <ol className={stale ? "mover-list refetching" : "mover-list"}>
          {rows.map((m, i) => (
            <MoverRow key={m.company_id} m={m} rank={i + 1} />
          ))}
        </ol>
      )}
    </section>
  );
}

function MoverRow({ m, rank }: { m: Mover; rank: number }) {
  const openCompany = useOpenCompany();
  const change = num(m.change_return);
  return (
    <li className="mover">
      <button type="button" className="mover-main" onClick={() => openCompany(m.company_id)} title={`Open ${m.ticker}`}>
        <span className="mover-rank">{rank}</span>
        <TokenAvatar symbol={m.ticker} size={22} />
        <span className="mover-id">
          <b>{m.ticker}</b>
          <span className="mover-name">{shortName(m.name)}</span>
        </span>
        <span className="mover-price">{price(m.close)}</span>
        <span className={`mover-change ${change > 0 ? "gain" : "loss"}`}>
          {change > 0 ? "▲" : "▼"} {signedPercent(change, 1)}
        </span>
      </button>
      {m.headline && m.headline_url && (
        <a className="mover-story" href={m.headline_url} target="_blank" rel="noopener noreferrer">
          {m.headline}
        </a>
      )}
    </li>
  );
}
