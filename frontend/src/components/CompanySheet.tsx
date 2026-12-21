import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { fetchCompany } from "../api/client";
import type { Company } from "../api/types";
import { percent, price, signedPercent } from "../lib/format";
import { lastCloseDetail, priceAsOf, shortName, toneWord } from "../lib/labels";
import { OpenCompany } from "../lib/openCompany";
import { hashFor } from "../lib/route";
import { BuzzDetail, ago } from "./Popping";
import { CompanyPosts } from "./CompanyPosts";
import { Segmented } from "./Segmented";
import { AnimatedNumber, Skeleton, Sparkline, TokenAvatar, hueFor } from "./Visuals";

/**
 * The company sheet: one panel that slides in from the right when any ticker is clicked (What's
 * popping, the news, the calendar, the holdings table, the ticker tape). A light version of ADR
 * 0012's Entity page, built early at Cameron's request (2026-12-20), backed by `GET /companies/{id}`.
 */

/** Holds which company is open and renders the sheet over the page. */
export function CompanySheetProvider({ children }: { children: ReactNode }) {
  const [companyId, setCompanyId] = useState<number | null>(null);
  // Going to another page (e.g. "What it's made of") closes the sheet.
  useEffect(() => {
    const close = () => setCompanyId(null);
    window.addEventListener("hashchange", close);
    return () => window.removeEventListener("hashchange", close);
  }, []);
  return (
    <OpenCompany.Provider value={setCompanyId}>
      {children}
      {companyId != null && <CompanySheet companyId={companyId} onClose={() => setCompanyId(null)} />}
    </OpenCompany.Provider>
  );
}

type Tab = "buzz" | "news" | "filings" | "upcoming";

const KIND_WORDS: Record<string, string> = { direct: "you own it", fund: "inside the fund", swap: "through swaps" };

function CompanySheet({ companyId, onClose }: { companyId: number; onClose: () => void }) {
  const company = useQuery({ queryKey: ["company", companyId], queryFn: () => fetchCompany(companyId) });
  const [tab, setTab] = useState<Tab>("buzz");
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  // A company with no Reddit buzz opens on its news instead of an empty tab. Keyed on whether
  // there is buzz, not on the data, so a live refetch (prices, every minute) leaves the tab alone.
  const data = company.data;
  const hasBuzz = data ? data.buzz != null : null;
  useEffect(() => {
    if (hasBuzz === false) setTab("news");
  }, [hasBuzz]);

  return (
    <>
      <div className="backdrop" onClick={onClose} aria-hidden="true" />
      <aside className="drawer sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-h">
        <div className="drawer-head">
          <span className="muted sheet-kicker">{data?.kind === "fund" ? "Fund" : "Company"}</span>
          <button type="button" ref={closeButton} onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        {company.isPending && <Skeleton lines={8} label="Loading the company" />}
        {company.isError && (
          <p className="error" role="alert">
            {company.error.message}
          </p>
        )}
        {data && (
          <>
            <Header data={data} />
            <div className="sheet-tabs">
              <Segmented
                label="Section"
                value={tab}
                onChange={setTab}
                options={[
                  ["buzz", `Buzz${data.buzz ? ` ${data.buzz.posts}` : ""}`, "Reddit over the latest week of data"],
                  ["news", `News ${data.news.length}`, "News of the last 14 days"],
                  ["filings", "Filings", "Latest SEC filings"],
                  ["upcoming", `Upcoming${data.earnings.length ? ` ${data.earnings.length}` : ""}`, "Expected earnings"],
                ]}
              />
            </div>
            <div className="sheet-body" key={tab}>
              {tab === "buzz" && <BuzzTab data={data} />}
              {tab === "news" && <NewsTab data={data} />}
              {tab === "filings" && <FilingsTab data={data} />}
              {tab === "upcoming" && <UpcomingTab data={data} />}
            </div>
          </>
        )}
      </aside>
    </>
  );
}

function Header({ data }: { data: Company }) {
  const symbol = data.ticker ?? shortName(data.name);
  const q = data.price;
  // A minute bar newer than the newest close: the price Home and the ticker tape show (ADR 0022).
  const live = data.latest;
  const shown = live?.price ?? q?.close ?? null;
  const r = live ? live.change_return : (q?.day_return ?? null);
  const dir = r == null ? "" : r > 0 ? "gain" : r < 0 ? "loss" : "";
  // The daily closes, ending at the latest price when there is one.
  const series = q ? (live ? [...q.closes, live.price] : q.closes) : [];
  const first = series[0];
  const last = series[series.length - 1];
  const month = series.length > 1 && first && last != null ? last / first - 1 : null;
  return (
    <header className="sheet-head" style={{ "--tok-hue": hueFor(symbol) } as CSSProperties}>
      <div className="sheet-id">
        <TokenAvatar symbol={symbol} size={44} />
        <div>
          <h2 id="sheet-h">{symbol}</h2>
          <p className="muted">{shortName(data.name)}</p>
        </div>
      </div>
      {shown != null ? (
        <div className="sheet-price">
          <AnimatedNumber key={data.company_id} value={shown} format={price} className="sheet-close" />
          {r != null && (
            <span
              className={`chip move-chip ${dir}`}
              title={live?.since ? lastCloseDetail(live.since, live.provisional) : undefined}
            >
              {r > 0 ? "▲" : r < 0 ? "▼" : "–"} {signedPercent(r, 2)}
            </span>
          )}
          <span className="muted">
            {live
              ? priceAsOf(live.at, true, live.delayed_minutes)
              : q && `close ${new Date(`${q.date}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })}`}
            {q &&
              month != null &&
              ` · ${signedPercent(month, 1)} since ${new Date(`${q.closes_from}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })} (price only, no dividends)`}
          </span>
        </div>
      ) : (
        <p className="muted">No price stored for it.</p>
      )}
      {q && series.length > 1 && (
        <Sparkline
          values={series}
          width={470}
          height={64}
          area
          label={`Daily closes since ${q.closes_from}${live ? ", then the latest price" : ""}`}
        />
      )}
      {data.exposure ? (
        <p className="path-chips">
          <span className="muted">Your exposure</span>
          {data.exposure.paths.map((p) => (
            <span key={`${p.holding}-${p.kind}`} className={`chip path-chip path-${p.kind}`} title={KIND_WORDS[p.kind] ?? p.kind}>
              {p.kind === "direct" ? p.holding : `${p.holding} → ${symbol}`}
              {p.kind === "swap" ? " (swaps)" : ""} <b>{percent(p.share, p.share >= 0.1 ? 0 : 1)}</b>
            </span>
          ))}
          <b className="path-total">{percent(data.exposure.share, 1)} of you</b>
          {data.exposure.direct && (
            <a className="sheet-link" href={hashFor("portfolio", { open: String(data.company_id) })}>
              What it's made of ›
            </a>
          )}
        </p>
      ) : (
        <p className="muted path-chips">Not in your portfolio, directly or through a fund.</p>
      )}
    </header>
  );
}

function BuzzTab({ data }: { data: Company }) {
  if (!data.buzz) return <p className="muted">Not mentioned on Reddit in the latest week of data.</p>;
  return (
    <>
      <BuzzDetail item={data.buzz} noun="week" minTone={8} inSheet />
      <CompanyPosts companyId={data.buzz.company_id} />
    </>
  );
}

const TIME = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

function NewsTab({ data }: { data: Company }) {
  if (data.news.length === 0) return <p className="muted">No news about it in the last 14 days.</p>;
  return (
    <ul className="sheet-list">
      {data.news.map((n) => (
        <li key={n.id}>
          <span className="post-meta">
            {n.publisher && <span className="chip">{n.publisher}</span>}
            {n.tone && <span className={`chip tone-chip tone-${n.tone}`}>{toneWord({ label: n.tone })}</span>}
            {n.event_type && <span className="chip">{n.event_type.replace(/_/g, " ")}</span>}
            <span className="muted" title={TIME.format(new Date(n.known_at))}>
              {ago(n.known_at)}
            </span>
          </span>
          <a href={n.url} target="_blank" rel="noopener noreferrer">
            {n.headline}
          </a>
        </li>
      ))}
    </ul>
  );
}

function FilingsTab({ data }: { data: Company }) {
  if (data.filings.length === 0)
    return <p className="muted">No filings stored for it. Filing lists are kept for the companies you hold, directly or through a fund.</p>;
  return (
    <ul className="sheet-list">
      {data.filings.map((f) => (
        <li key={f.url}>
          <span className="post-meta">
            <span className="chip form-chip">{f.form}</span>
            <span className="muted">{TIME.format(new Date(f.known_at))}</span>
          </span>
          <a href={f.url} target="_blank" rel="noopener noreferrer">
            {f.form_label}
            {f.item_labels.length > 0 && <span className="muted"> · {f.item_labels.join(", ")}</span>}
          </a>
        </li>
      ))}
    </ul>
  );
}

function UpcomingTab({ data }: { data: Company }) {
  if (data.earnings.length === 0)
    return <p className="muted">No expected earnings report in the next 120 days (dates come from Alpha Vantage).</p>;
  return (
    <ul className="sheet-list">
      {data.earnings.map((e) => (
        <li key={e.date}>
          <span className="post-meta">
            <span className="chip up-kind up-kind-high">Earnings</span>
            {e.time && <span className="chip">{e.time === "pre-market" ? "Before open" : e.time === "post-market" ? "After close" : e.time}</span>}
          </span>
          <span>
            {new Date(`${e.date}T12:00:00Z`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" })}
            {e.eps_estimate != null && <span className="muted"> · EPS estimate {e.eps_estimate}</span>}
          </span>
          <span className="muted">Expected by Alpha Vantage, not announced by the company.</span>
        </li>
      ))}
    </ul>
  );
}
