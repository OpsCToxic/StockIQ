import type { ExposureResponse } from "../api/types";
import { dateLabel, money, num, percent } from "../lib/format";
import { flagSentence, spreadSentence } from "../lib/labels";

/** The hero figure and the handful of numbers that frame the drill-down, in plain words. */
export function Summary({ data }: { data: ExposureResponse }) {
  const economic = data.herfindahl.find((h) => h.basis === "economic");
  const funded = data.herfindahl.find((h) => h.basis === "funded");
  const largest = data.exposure[0];
  const snapshots = Object.values(data.snapshot_as_of).map(dateLabel);
  const spread = economic ?? funded;

  return (
    <section className="summary">
      <div className="hero">
        <p className="hero-value">{money(data.total_value)}</p>
        <p className="muted">
          Portfolio value from your broker{snapshots.length ? `, snapshot ${snapshots.join(", ")}` : ""}.{" "}
          {data.reconciles ? "The parts add up to this total." : "Warning: the parts do not add up to this total."}
        </p>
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
            <dt>Spread across</dt>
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
      {spread && <p className="muted spread-note">{spreadSentence(spread.effective_n, spread.basis === "economic")}.</p>}
    </section>
  );
}
