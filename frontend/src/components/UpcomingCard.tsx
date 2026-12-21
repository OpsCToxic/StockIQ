import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { fetchUpcoming } from "../api/client";
import type { UpcomingEvent } from "../api/types";
import { shortName } from "../lib/labels";
import { useOpenCompany } from "../lib/openCompany";
import { Segmented } from "./Segmented";
import { Skeleton, TokenAvatar } from "./Visuals";

const DAYS = 45; // far enough to reach the next Fed meeting and earnings season
const POLL_MS = 30 * 60_000; // dates change a few times a day at most; the stream says when
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const CLOSED = new Set(["market_holiday"]);

const KIND: Record<string, string> = {
  earnings: "Earnings",
  dividend: "Dividend",
  filing: "Filing",
  fomc: "Fed",
  cpi: "CPI",
  jobs: "Jobs",
  ppi: "PPI",
  jolts: "JOLTS",
  eci: "ECI",
  gdp: "GDP",
  pce: "PCE",
  retail_sales: "Retail",
  durable_goods: "Durables",
  opex: "Options",
  quad_witching: "Quad witching",
  market_holiday: "Closed",
  early_close: "Early close",
  jobless_claims: "Claims",
  ism_manufacturing: "ISM",
  ism_services: "ISM",
};

/** The tag inside a calendar cell: shorter still. */
const TAG: Record<string, string> = { ...KIND, quad_witching: "Quad", early_close: "Half day", durable_goods: "Durable", retail_sales: "Retail" };

const DAY = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
const SHORT_DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

type Filter = "all" | "mine" | "economy" | "market";
type View = "month" | "list";

/** Today's New York date, YYYY-MM-DD. */
function nyToday(): string {
  return new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
}

function utcDate(day: string): Date {
  return new Date(`${day}T12:00:00Z`);
}

function iso(d: Date): string {
  return d.toISOString().slice(0, 10);
}

function daysBetween(a: string, b: string): number {
  return Math.round((utcDate(b).getTime() - utcDate(a).getTime()) / 86_400_000);
}

/**
 * What's coming (ADR 0025): the next 45 days. The calendar view fills the card (weekends dimmed,
 * closures hatched, today outlined) and a clicked day opens a small card over it; the list view is
 * every day in order. The filter (Cameron 2026-12-20) shows all, yours (your companies' earnings
 * and expected filings, your dividends), the economy (the Fed and the releases) or the market's
 * own dates (closures, options expiry). An event about a company opens its sheet.
 */
export function UpcomingCard() {
  const [filter, setFilter] = useState<Filter>("all");
  const [view, setView] = useState<View>("month");
  const upcoming = useQuery({ queryKey: ["upcoming", DAYS], queryFn: () => fetchUpcoming(DAYS), refetchInterval: POLL_MS });
  const all = useMemo(() => upcoming.data?.events ?? [], [upcoming.data]);
  const byDay = useMemo(() => {
    const m = new Map<string, UpcomingEvent[]>();
    for (const e of all) {
      if (shows(e, filter)) m.set(e.date, [...(m.get(e.date) ?? []), e]);
    }
    return m;
  }, [all, filter]);
  return (
    <>
      <div className="home-head">
        <h2 id="upcoming-h">What's coming</h2>
        <div className="up-switches">
          <Segmented
            label="View"
            value={view}
            onChange={setView}
            options={[
              ["month", "Calendar", "The next 45 days as a calendar"],
              ["list", "List", "Every day in order"],
            ]}
          />
          <Segmented
            label="Which dates to show"
            value={filter}
            onChange={setFilter}
            options={[
              ["all", "All", "Every date: yours, the economy's and the market's"],
              ["mine", "Mine", "Your companies' earnings and expected filings, and your dividends' ex-dates"],
              ["economy", "Economy", "The Fed, inflation, jobs, GDP, spending and other releases"],
              ["market", "Market", "Closures, half days and options expiry"],
            ]}
          />
        </div>
      </div>
      {upcoming.isPending && <Skeleton lines={6} label="Loading what's coming" />}
      {upcoming.isError && (
        <p className="error" role="alert">
          {upcoming.error.message}
        </p>
      )}
      {upcoming.data && !upcoming.data.earnings_source && (
        <p className="muted up-note">Your companies' report dates need a free Alpha Vantage key (ALPHA_VANTAGE_API_KEY in .env).</p>
      )}
      {upcoming.data && view === "month" && <Month key={filter} byDay={byDay} />}
      {upcoming.data && view === "list" && (
        <div className="feed-scroll">
          {byDay.size === 0 ? (
            <p className="muted">Nothing scheduled in the next {DAYS} days.</p>
          ) : (
            <ol className="up-days">
              {[...byDay.entries()].map(([day, list]) => (
                <li key={day} className="up-day">
                  <span className="up-date">{dayLabel(day)}</span>
                  <EventList list={list} />
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </>
  );
}

/**
 * A rolling calendar: from the week of today to the week the 45 days end, so no row is spent on
 * days already past. The first of a month carries its name.
 */
function Month({ byDay }: { byDay: Map<string, UpcomingEvent[]> }) {
  const today = nyToday();
  const last = iso(new Date(utcDate(today).getTime() + DAYS * 86_400_000));
  // The day whose events are open over the calendar, and where to put that card.
  const [open, setOpen] = useState<{ day: string; top: number; above: boolean } | null>(null);
  const begin = utcDate(today);
  const gridStart = new Date(begin.getTime() - begin.getUTCDay() * 86_400_000);
  const end = utcDate(last);
  const gridEnd = new Date(end.getTime() + (6 - end.getUTCDay()) * 86_400_000);
  const count = Math.round((gridEnd.getTime() - gridStart.getTime()) / 86_400_000) + 1;
  const cells = Array.from({ length: count }, (_, i) => iso(new Date(gridStart.getTime() + i * 86_400_000)));
  const span = `${SHORT_DAY.format(begin)} – ${SHORT_DAY.format(end)}`;
  const chosen = open ? (byDay.get(open.day) ?? []) : [];

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  const pick = (day: string, cell: HTMLElement) => {
    if (open?.day === day) return setOpen(null);
    const grid = cell.offsetParent as HTMLElement | null;
    const height = grid?.clientHeight ?? 0;
    const above = cell.offsetTop + cell.offsetHeight / 2 > height / 2;
    setOpen({ day, top: above ? height - cell.offsetTop + 4 : cell.offsetTop + cell.offsetHeight + 4, above });
  };

  return (
    <div className="cal">
      <div className="cal-grid" role="grid" aria-label={`The next ${DAYS} days, ${span}`} style={{ gridTemplateRows: `auto repeat(${count / 7}, minmax(0, 1fr))` }}>
        {WEEKDAYS.map((w) => (
          <span key={w} className="cal-wd" role="columnheader">
            {w.slice(0, 2)}
          </span>
        ))}
        {cells.map((day) => {
          // Tags go to the most important dates; on a tie, the market-wide one first.
          const list = [...(byDay.get(day) ?? [])].sort(
            (a, b) =>
              (RANK[a.importance] ?? 3) - (RANK[b.importance] ?? 3) ||
              Number(a.kind === "earnings") - Number(b.kind === "earnings"),
          );
          const weekday = utcDate(day).getUTCDay();
          const outside = day < today || day > last;
          const closed = list.some((e) => CLOSED.has(e.kind));
          const half = list.some((e) => e.kind === "early_close");
          const firstOfMonth = day.endsWith("-01");
          const cls = [
            "cal-day",
            weekday === 0 || weekday === 6 ? "weekend" : "",
            outside ? "outside" : "",
            closed ? "closed" : half ? "half" : "",
            day === today ? "today" : "",
            day === open?.day ? "selected" : "",
          ]
            .filter(Boolean)
            .join(" ");
          const label = `${DAY.format(utcDate(day))}${list.length ? `: ${list.map((e) => displayTitle(e)).join(", ")}` : ""}`;
          return (
            <button
              key={day}
              type="button"
              role="gridcell"
              className={cls}
              onClick={(e) => pick(day, e.currentTarget)}
              disabled={outside}
              aria-label={label}
              aria-expanded={day === open?.day}
              title={label}
            >
              <span className="cal-num">{firstOfMonth ? SHORT_DAY.format(utcDate(day)) : Number(day.slice(8))}</span>
              {/* One event: its own tag. Several: one chip with how many, coloured by the most
                  important; the day card lists them. */}
              {list.length === 1 && list[0] && (
                <span className={`cal-tag cal-tag-${list[0].importance}`}>
                  {tagText(list[0])}
                </span>
              )}
              {list.length > 1 && list[0] && (
                <span className={`cal-tag cal-tag-${list[0].importance} cal-tag-many`}>
                  <b>{list.length}</b>
                  <span className="many-word"> events</span>
                </span>
              )}
            </button>
          );
        })}
        {open && (
          <div
            className={`cal-pop${open.above ? " above" : ""}`}
            style={open.above ? { bottom: open.top } : { top: open.top }}
            role="dialog"
            aria-label={dayLabel(open.day)}
          >
            <div className="cal-pop-head">
              <span className="up-date">{dayLabel(open.day)}</span>
              <button type="button" className="cal-pop-close" onClick={() => setOpen(null)} aria-label="Close">
                ✕
              </button>
            </div>
            {chosen.length === 0 ? <p className="muted">Nothing scheduled.</p> : <EventList list={chosen} />}
          </div>
        )}
      </div>
    </div>
  );
}

/** When in the day an event comes, for ordering: before the open, then by clock, after the close, then untimed. */
function timeOrder(t: string | null | undefined): string {
  if (t === "pre-market") return "07:00";
  if (t === "post-market") return "16:30";
  return t ?? "99:99";
}

/** A day's events in time order, the most important first at the same time. */
function EventList({ list }: { list: UpcomingEvent[] }) {
  const sorted = [...list].sort(
    (a, b) => timeOrder(a.time).localeCompare(timeOrder(b.time)) || (RANK[a.importance] ?? 3) - (RANK[b.importance] ?? 3),
  );
  return (
    <ul className="up-events">
      {sorted.map((e, i) => (
        <Event key={`${e.kind}-${e.ticker ?? ""}-${i}`} e={e} />
      ))}
    </ul>
  );
}

/** The words beside the chip: short, and never a repeat of the chip itself. */
const SHORT: Record<string, string> = {
  cpi: "Consumer prices",
  jobs: "Jobs report",
  ppi: "Producer prices",
  jolts: "Job openings",
  eci: "Employment costs",
  gdp: "GDP estimate",
  pce: "PCE inflation",
  retail_sales: "Retail sales",
  durable_goods: "Durable goods orders",
  opex: "Monthly options expiry",
  quad_witching: "Quarterly expiry, index rebalance",
  jobless_claims: "Weekly jobless claims",
  ism_manufacturing: "Factory survey",
  ism_services: "Services survey",
};

/** A calendar cell's tag: the ticker for your companies' dates, else the short kind. */
function tagText(e: UpcomingEvent): string {
  if (e.kind === "earnings" && e.ticker) return e.ticker;
  if (e.kind === "dividend" && e.ticker) return `${e.ticker} div`;
  if (e.kind === "filing" && e.ticker) return `${e.ticker} ${e.form ?? ""}`.trim();
  return TAG[e.kind] ?? e.kind;
}

/** Whether an event belongs under a filter. */
function shows(e: UpcomingEvent, filter: Filter): boolean {
  if (filter === "all") return true;
  if (filter === "mine") return e.mine; // earnings, expected filings and dividends
  return e.category === filter;
}

function displayTitle(e: UpcomingEvent): string {
  if (e.kind === "earnings") return shortName(e.company ?? e.ticker ?? e.title);
  if (e.kind === "dividend") return `${shortName(e.company ?? e.ticker ?? "")} ex-dividend`;
  if (e.kind === "filing") return `${shortName(e.company ?? e.ticker ?? "")} ${e.form ?? "filing"}`;
  if (e.kind === "fomc") return e.title.includes("projections") ? "Rate decision + projections" : "Rate decision";
  if (e.kind === "market_holiday") return e.title.replace(/^Market closed:\s*/, "");
  if (e.kind === "early_close") return e.title.replace(/^Early close \([^)]*\):\s*/, "");
  return SHORT[e.kind] ?? e.title;
}

const PAY_DAY = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });

function Event({ e }: { e: UpcomingEvent }) {
  const openCompany = useOpenCompany();
  const earnings = e.kind === "earnings";
  const dividend = e.kind === "dividend";
  const filing = e.kind === "filing";
  const title = displayTitle(e);
  const hint = earnings
    ? `Expected by Alpha Vantage, not announced by the company${e.eps_estimate != null ? `; EPS estimate ${e.eps_estimate}` : ""}${e.via.length ? `. You reach it through ${e.via.join(", ")}` : ""}`
    : dividend
      ? "Declared by the fund or company (Massive). You get it if you hold the shares before the ex-dividend date."
      : filing
        ? "Estimated: SEC publishes no future filing dates. Based on the same filing a year earlier, moved onto the expected earnings date when close."
        : e.by_rule
          ? "Worked out from the usual rules; check the exchange or agency for exceptions"
          : "On the agency's published schedule";
  const details = [
    earnings && e.eps_estimate != null ? `EPS est. ${e.eps_estimate < 0 ? "−" : ""}$${Math.abs(e.eps_estimate).toFixed(2)}` : null,
    earnings && e.company_share != null
      ? `${(e.company_share * 100).toFixed(e.company_share >= 0.1 ? 0 : 1)}% of you${e.via.length ? ` via ${e.via.join(", ")}` : ""}`
      : null,
    dividend && e.per_share != null ? `$${e.per_share.toFixed(4).replace(/0{1,2}$/, "")}/share` : null,
    dividend && e.your_amount != null ? `≈ $${e.your_amount.toFixed(2)} for you` : null,
    dividend && e.pay_date ? `paid ${PAY_DAY.format(utcDate(e.pay_date))}` : null,
    filing ? (e.with_earnings ? "estimated, with its earnings" : "estimated from last year") : null,
    filing && e.last_year ? `last year ${SHORT_DAY.format(utcDate(e.last_year))}` : null,
  ].filter(Boolean);
  const opens = e.company_id != null && (earnings || dividend || filing);
  // Every event is the same three columns: what kind, what it is (with any details under it), when.
  return (
    <li className={`up-event up-${e.importance}`} title={hint}>
      <span className={`pill up-kind up-kind-${e.importance}`}>{KIND[e.kind] ?? e.kind}</span>
      <span className="up-body">
        {opens ? (
          <button type="button" className="up-title up-company" onClick={() => openCompany(e.company_id as number)}>
            {e.ticker && <TokenAvatar symbol={e.ticker} size={16} />}
            {title}
          </button>
        ) : (
          <span className="up-title">{title}</span>
        )}
        {details.length > 0 && <span className="up-details">{details.join(" · ")}</span>}
      </span>
      <span className={`up-time${e.time ? "" : " up-tba"}`}>
        {e.time ? timeLabel(e.time) : earnings ? "Time TBA" : dividend ? "Ex-date" : filing ? "Estimate" : "All day"}
      </span>
    </li>
  );
}

/** "Mon, Dec 21", or Today / Tomorrow. The date is a New York date (YYYY-MM-DD). */
function dayLabel(day: string): string {
  const today = nyToday();
  const n = daysBetween(today, day);
  if (n === 0) return "Today";
  if (n === 1) return "Tomorrow";
  return DAY.format(utcDate(day));
}

/** "08:30 ET" -> "8:30 AM ET"; pre-market / post-market -> before the open / after the close. */
function timeLabel(t: string): string {
  if (t === "pre-market") return "Before open";
  if (t === "post-market") return "After close";
  const match = /^(\d{2}):(\d{2}) ET$/.exec(t);
  if (!match) return t;
  const h = Number(match[1]);
  return `${h % 12 || 12}:${match[2]} ${h < 12 ? "AM" : "PM"} ET`;
}
