import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { HoldingAccount, HoldingRow } from "../api/types";
import { money, num, percent, price, signed, signedPercent } from "../lib/format";
import { SINCE_LAST_CLOSE, lastCloseDetail } from "../lib/labels";
import { useOpenCompany } from "../lib/openCompany";
import { AnimatedNumber, TokenAvatar } from "./Visuals";

interface Props {
  rows: HoldingRow[];
  cash: string;
  /** The same holdings split by account; with two or more that hold something, tabs pick one. */
  accounts?: HoldingAccount[];
  /** Shown on the left of the top line, with the account tabs on its right (Home's total). */
  header?: ReactNode;
}

/** The one-screen Home layout, where the portfolio card has a fixed height (see refresh.css). */
const ONE_SCREEN = "(min-width: 1400px) and (min-height: 760px)";
const PAGE_SIZE = 10; // rows a page when the card grows with its content
const MIN_ROWS = 1;

type View = "all" | number;

/**
 * What you own, one line per holding (Cameron, 2026-12-20: see every holding without scrolling).
 * Each line has the latest price and its change since the previous close, the value at that price,
 * the share of the portfolio with a small bar, the shares, what you paid per share and the gain
 * since. Clicking anywhere on a line opens the company sheet (Cameron, 2026-12-20); the sheet links
 * to the holding on the Holdings page.
 *
 * With more than one account holding something, tabs choose all accounts (one line per security,
 * added up across accounts) or one account (its own shares, value, cost and gain). Accounts
 * holding nothing are left out. Cash is in the footer, not a row. When the card has a fixed height
 * the table shows as many lines as fit and pages through the rest; otherwise PAGE_SIZE a page.
 */
export function HoldingsTable({ rows, cash, accounts = [], header }: Props) {
  const [view, setView] = useState<View>("all");
  const [page, setPage] = useState(0);
  const body = useRef<HTMLDivElement>(null);
  const fixed = useMediaQuery(ONE_SCREEN);
  const fit = useFitRows(body, fixed);

  const anyCost = rows.some((h) => h.cost_basis != null);
  const byId = new Map(rows.map((h) => [h.holding_id, h]));
  const held = accounts.filter((a) => a.holdings.length > 0 || num(a.cash) > 0);
  const account = view === "all" ? undefined : held.find((a) => a.account_id === view);
  const shown: HoldingRow[] = account
    ? account.holdings.flatMap((ah) => {
        const h = byId.get(ah.holding_id);
        return h ? [{ ...h, ...ah }] : [];
      })
    : rows;
  const sorted = [...shown].sort((a, b) => num(b.latest_value) - num(a.latest_value));
  const shownCash = account ? account.cash : cash;
  const allValue = rows.reduce((s, h) => s + num(h.latest_value), 0) + num(cash);

  const size = fixed && fit != null ? fit : PAGE_SIZE;
  const pages = Math.max(1, Math.ceil(sorted.length / size));
  const current = Math.min(page, pages - 1);
  const visible = sorted.slice(current * size, current * size + size);
  const choose = (v: View) => {
    setView(v);
    setPage(0);
  };

  return (
    <div className="holdings-scroll">
      <div className="holdings-top">
        {header}
        {held.length > 1 && (
        <div className="acct-tabs" role="tablist" aria-label="Which account">
          <AccountTab selected={view === "all"} onClick={() => choose("all")} name="All accounts" value={allValue} />
          {held.map((a) => (
            <AccountTab
              key={a.account_id}
              selected={view === a.account_id}
              onClick={() => choose(a.account_id)}
              name={a.name}
              value={num(a.latest_value)}
              change={a.latest_change == null ? null : num(a.latest_change)}
            />
          ))}
        </div>
        )}
      </div>
      <div className="holdings-body" ref={body}>
        <table className="holdings-table compact">
          <thead>
            <tr>
              <th scope="col">Holding</th>
              <th scope="col" className="num col-price" title={`The change is ${SINCE_LAST_CLOSE}`}>
                Price
              </th>
              <th scope="col" className="num">
                Value
              </th>
              <th scope="col" className="num col-share">
                Of your money
              </th>
              <th scope="col" className="num col-qty">
                Shares
              </th>
              {anyCost && (
                <th scope="col" className="num col-paid">
                  Paid / share
                </th>
              )}
              {anyCost && (
                <th scope="col" className="num col-gain">
                  Since you bought
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {visible.map((h) => (
              <Row key={h.holding_id} h={h} anyCost={anyCost} />
            ))}
          </tbody>
        </table>
      </div>
      <div className="holdings-foot">
        <span className="muted">
          {num(shownCash) > 0 && (
            <>
              Cash <b className="foot-cash">{money(shownCash)}</b>
              {" · "}
            </>
          )}
          {sorted.length} holding{sorted.length === 1 ? "" : "s"}
          {pages > 1 && ` · ${current * size + 1}–${Math.min(sorted.length, (current + 1) * size)} shown`}
        </span>
        {pages > 1 && (
          <nav className="pager" aria-label="Holdings pages">
            <button type="button" onClick={() => setPage(current - 1)} disabled={current === 0} aria-label="Previous page">
              ‹
            </button>
            {Array.from({ length: pages }, (_, i) => (
              <button
                key={i}
                type="button"
                className={i === current ? "selected" : ""}
                aria-current={i === current ? "page" : undefined}
                onClick={() => setPage(i)}
              >
                {i + 1}
              </button>
            ))}
            <button type="button" onClick={() => setPage(current + 1)} disabled={current === pages - 1} aria-label="Next page">
              ›
            </button>
          </nav>
        )}
      </div>
    </div>
  );
}

function AccountTab(props: { selected: boolean; onClick: () => void; name: string; value: number; change?: number | null }) {
  const { selected, onClick, name, value, change } = props;
  return (
    <button type="button" role="tab" aria-selected={selected} className={`acct-tab${selected ? " selected" : ""}`} onClick={onClick}>
      <span className="acct-tab-name">{name}</span>
      <span className="acct-tab-value">
        {money(value)}
        {change != null && Math.round(change) !== 0 && <span className={tone(change)}> {signed(change)}</span>}
      </span>
    </button>
  );
}

function Row({ h, anyCost }: { h: HoldingRow; anyCost: boolean }) {
  const openCompany = useOpenCompany();
  const gain = h.gain == null ? null : num(h.gain);
  const move = h.latest_return == null ? null : num(h.latest_return);
  const share = num(h.share);
  return (
    <tr className="holding-row" onClick={() => openCompany(h.holding_id)}>
      <th scope="row">
        <span className="holding-id">
          {/* The button is for the keyboard; a click anywhere on the line does the same. */}
          <button type="button" className="ticker-button" title={`Open ${h.ticker}`}>
            <TokenAvatar symbol={h.ticker} size={22} />
            <b>{h.ticker}</b>
          </button>
          <span className="h-name">{h.name}</span>
        </span>
      </th>
      <td className="num col-price">
        {h.latest_price == null ? (
          <span className="muted">—</span>
        ) : (
          <span className="price-cell">
            <AnimatedNumber value={num(h.latest_price)} format={price} />
            {move != null && (
              <span
                className={`row-move ${tone(move)}`}
                title={h.latest_since ? lastCloseDetail(h.latest_since, h.latest_since_provisional) : SINCE_LAST_CLOSE}
              >
                {signedPercent(move, 2)}
              </span>
            )}
          </span>
        )}
      </td>
      <td className="num">
        <AnimatedNumber value={num(h.latest_value)} format={money} />
      </td>
      <td className="num col-share">
        <span className="share-cell">
          <span className="share-bar" aria-hidden="true">
            <span style={{ width: `${Math.min(100, share * 100)}%` }} />
          </span>
          {percent(share, 0)}
        </span>
      </td>
      <td className="num col-qty">{num(h.qty).toLocaleString("en-US", { maximumFractionDigits: 4 })}</td>
      {anyCost && (
        <td className="num col-paid">{h.price_paid == null ? <span className="muted">—</span> : price(h.price_paid)}</td>
      )}
      {anyCost && (
        <td className={`num col-gain ${tone(gain)}`}>
          {gain == null || h.gain_share == null ? (
            <span className="muted">no cost given</span>
          ) : (
            <>
              {signed(gain)} <span className="muted">{signedPercent(h.gain_share, 1)}</span>
            </>
          )}
        </td>
      )}
    </tr>
  );
}

/** Whether a media query matches, kept current as the window changes. */
function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setMatches(m.matches);
    on();
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, [query]);
  return matches;
}

/**
 * How many rows fit in the element's height under its table head, re-measured when it resizes.
 * Only meaningful when the element's height is set by its container, not by its rows.
 */
function useFitRows(ref: RefObject<HTMLDivElement | null>, enabled: boolean): number | null {
  const [rows, setRows] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!enabled || !el) {
      setRows(null);
      return;
    }
    const measure = () => {
      const head = el.querySelector("thead")?.getBoundingClientRect().height ?? 30;
      const row = el.querySelector("tbody tr")?.getBoundingClientRect().height || 38;
      setRows(Math.max(MIN_ROWS, Math.floor((el.clientHeight - head) / row)));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, enabled]);
  return rows;
}

function tone(value: number | null): string {
  if (value == null) return "";
  return value > 0 ? "gain" : value < 0 ? "loss" : "";
}
