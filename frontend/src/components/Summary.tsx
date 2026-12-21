import type { ExposureResponse } from "../api/types";
import { dateLabel, money, num, percent } from "../lib/format";
import { flagSentence, spreadSentence } from "../lib/labels";
import { InfoTip } from "./InfoTip";

interface Props {
  data: ExposureResponse;
  asOfDate: string; // "" for now, or a YYYY-MM-DD to see the portfolio as it was then
  onAsOfDate: (date: string) => void;
}

/**
 * The hero figure and the handful of numbers that frame the drill-down, in plain words. The value
 * is at the latest prices, the same as Home's (Cameron 2026-12-21), and each fact is said once.
 */
export function Summary({ data, asOfDate, onAsOfDate }: Props) {
  const economic = data.herfindahl.find((h) => h.basis === "economic");
  const funded = data.herfindahl.find((h) => h.basis === "funded");
  const largest = data.exposure[0];
  const snapshots = [...new Set(Object.values(data.snapshot_as_of).map(dateLabel))];
  const spread = economic ?? funded;
  const latest = data.prices === "latest";

  return (
    <section className="summary">
      <div className="summary-top">
        <div className="hero">
          <p className="hero-value">{money(data.total_value)}</p>
          <p className="muted">
            {latest ? "At the latest prices, as on Home" : "At your broker's values"}
            {snapshots.length ? `; holdings as of ${snapshots.join(" and ")}` : ""}.
            {!data.reconciles && " Warning: the parts do not add up to this total."}
          </p>
        </div>
        <div className="asof">
          <label>
            <span>{asOfDate ? "Viewing" : "Earlier date"}</span>
            <input type="date" value={asOfDate} onChange={(e) => onAsOfDate(e.target.value)} />
          </label>
          {asOfDate && (
            <button type="button" className="chip-button" onClick={() => onAsOfDate("")}>
              Back to now
            </button>
          )}
          <InfoTip label="About earlier dates">
            <p>See the portfolio as it stood at the end of a past day.</p>
            <p>A past date uses only what was publicly known by then: the holdings snapshot, fund filings and prices.</p>
          </InfoTip>
        </div>
      </div>
      <dl className="kpis">
        <div className="kpi">
          <dt>Opened up to companies</dt>
          <dd>{percent(data.covered_fraction, 0)}</dd>
          <p className="muted">the rest is cash, collateral and derivatives inside funds</p>
        </div>
        {largest && (
          <div className="kpi">
            <dt>Biggest single company</dt>
            <dd>{percent(largest.total_share, 0)}</dd>
            <p className="muted">
              {largest.name}
              {num(largest.swap_share) > 0 ? ", counting swaps" : ""}
            </p>
          </div>
        )}
        {spread && (
          <div className="kpi">
            <dt>
              Spread across{" "}
              <InfoTip label="What this means">
                <p>{spreadSentence(spread.effective_n, spread.basis === "economic")}.</p>
                <p>One over the Herfindahl index of your company shares: a portfolio split evenly across N companies scores N.</p>
              </InfoTip>
            </dt>
            <dd>about {num(spread.effective_n) < 10 ? num(spread.effective_n).toFixed(1) : Math.round(num(spread.effective_n))} companies</dd>
            <p className="muted">
              {spread.basis === "economic" ? "counting swaps" : "by money held"}
              {economic && funded && `; ${num(funded.effective_n).toFixed(1)} by money held`}
            </p>
          </div>
        )}
      </dl>
      {data.flags.length > 0 && (
        <ul className="flags" aria-label="What stands out">
          {data.flags.map((f) => (
            <li key={`${f.kind}-${f.basis}-${f.name}`}>
              <span className="flag-mark" aria-hidden="true">
                ⚑
              </span>
              {flagSentence(f)}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
