import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchYear } from "../api/client";
import type { Realized, YearAccount, YearSummary } from "../api/types";
import { money, num, signed } from "../lib/format";
import { hashFor } from "../lib/route";
import { InfoTip } from "./InfoTip";
import { Segmented } from "./Segmented";
import { Skeleton } from "./Visuals";

interface Props {
  asOf?: string; // the Portfolio page's earlier date, as an ISO time; undefined for now
}

/**
 * A year of money per account (ADR 0028): what went in, what it earned, gains taken and gains
 * still open. A figure the data does not cover (transactions never synced, no Gains & Losses
 * import) shows as a dash with the reason, never as $0.
 */
export function YearCard({ asOf }: Props) {
  const [year, setYear] = useState<number | undefined>(undefined);
  const query = useQuery({
    queryKey: ["year", year, asOf],
    queryFn: () => fetchYear(year, asOf),
    placeholderData: keepPreviousData,
  });
  const data = query.data;

  return (
    <section className="card year-card" aria-labelledby="year-h">
      <div className="card-head">
        <h2 id="year-h">{data ? `Your ${data.year}` : "Your year"}</h2>
        <InfoTip label="About these numbers">
          {data ? data.notes.map((n) => <p key={n}>{n}</p>) : <p>Money in, income and gains by account.</p>}
        </InfoTip>
        {data && data.years.length > 1 && (
          <div className="card-head-end">
            <Segmented
              label="Year"
              value={String(data.year)}
              onChange={(y) => setYear(Number(y))}
              options={data.years.map((y) => [String(y), String(y), `Show ${y}`] as const)}
            />
          </div>
        )}
      </div>
      {query.isPending && <Skeleton lines={4} label="Loading your year" />}
      {query.isError && (
        <p className="error" role="alert">
          {query.error.message}
        </p>
      )}
      {data && <Year data={data} />}
    </section>
  );
}

function Year({ data }: { data: YearSummary }) {
  const t = data.totals;
  const noHistory = data.accounts.every((a) => a.history === "none" || a.history === "error");
  const income = num(t.dividends) + num(t.interest);
  // A total over only some accounts must not read as the whole: say how many it covers.
  const synced = data.accounts.length - t.history_missing.length;
  const coverage = !noHistory && t.history_missing.length > 0 ? ` (${synced} of ${data.accounts.length} accounts complete)` : "";
  const thisYear = data.year === new Date().getFullYear();
  return (
    <>
      <dl className="kpis year-kpis">
        <div className="kpi">
          <dt>Net money in</dt>
          <dd>{noHistory ? "—" : signed(t.net_money_in)}</dd>
          <p className="muted">
            {noHistory
              ? "no transactions synced yet"
              : `${money(t.money_in)} in, ${money(t.money_out)} out${coverage}`}
          </p>
          {t.contributions_for_year != null && (
            <p className="muted">
              IRA contributions for {data.year}: <b>{money(t.contributions_for_year)}</b>
            </p>
          )}
        </div>
        <div className="kpi">
          <dt>Realized gain</dt>
          <dd className={t.realized ? tone(num(t.realized.gain)) : ""}>{t.realized ? signed(t.realized.gain) : "—"}</dd>
          <p className="muted">
            {t.realized ? (
              termLine(t.realized)
            ) : (
              <a href={hashFor("settings", { section: "gains" })}>import E*TRADE's Gains & Losses</a>
            )}
          </p>
        </div>
        <div className="kpi">
          <dt>Unrealized gain{thisYear ? "" : " (today)"}</dt>
          <dd className={t.unrealized != null ? tone(num(t.unrealized)) : ""}>
            {t.unrealized != null ? signed(t.unrealized) : "—"}
          </dd>
          <p className="muted">
            {t.cost_basis != null && t.costed_value != null
              ? `since you bought: paid ${money(t.cost_basis)}, worth ${money(t.costed_value)} now`
              : "no cost on file"}
          </p>
        </div>
        <div className="kpi">
          <dt>Dividends and interest</dt>
          <dd>{noHistory ? "—" : money(income)}</dd>
          <p className="muted">{noHistory ? "no transactions synced yet" : `fees ${money(t.fees)}${coverage}`}</p>
        </div>
      </dl>

      <div className="table-scroll">
        <table className="holdings-table year-table">
          <thead>
            <tr>
              <th scope="col">Account</th>
              <th scope="col" className="num">
                Money in
              </th>
              <th scope="col" className="num col-wide">
                Taken out
              </th>
              <th scope="col" className="num col-wide">
                Dividends
              </th>
              <th scope="col" className="num">
                Realized
              </th>
              <th scope="col" className="num">
                Unrealized
              </th>
            </tr>
          </thead>
          <tbody>
            {data.accounts.map((a) => (
              <AccountRow key={a.account_id} account={a} year={data.year} />
            ))}
          </tbody>
        </table>
      </div>

      {(t.history_missing.length > 0 || t.realized_missing.length > 0 || t.other.length > 0) && (
        <ul className="plain year-gaps muted">
          {t.history_missing.length > 0 && (
            <li>
              Transactions missing for {t.history_missing.join(", ")}. Run{" "}
              <code>python -m stockpad.connectors.etrade</code> to sync them.
            </li>
          )}
          {t.realized_missing.length > 0 && (
            <li>
              No gains and losses for {data.year} from {t.realized_missing.join(", ")}.{" "}
              <a href={hashFor("settings", { section: "gains" })}>Import them</a> (an account with no
              sales has nothing to import).
            </li>
          )}
          {t.other.length > 0 && (
            <li>
              Not counted above:{" "}
              {t.other.map((o) => `${o.type} (${o.count}, ${money(o.amount)})`).join("; ")}.
            </li>
          )}
        </ul>
      )}
    </>
  );
}

function AccountRow({ account: a, year }: { account: YearAccount; year: number }) {
  const synced = a.history !== "none" && a.history !== "error";
  const cell = (value: string) => (synced ? money(value) : "—");
  return (
    <tr>
      <th scope="row">
        <b>{a.name}</b>
        {a.closed && <span className="muted"> · closed</span>}
        {/* "Not synced yet" is said once under the table; a refusal or a gap is this row's own. */}
        {(a.history === "error" || a.history === "partial") && a.history_note && (
          <div className="muted small">{a.history_note}</div>
        )}
      </th>
      <td className="num" title={a.retirement ? "Cash in by the date it arrived" : undefined}>
        {cell(a.money_in)}
        {a.contributions_for_year != null && (
          <div className="muted small">
            {money(a.contributions_for_year)} for {year}
          </div>
        )}
      </td>
      <td className="num col-wide">{cell(a.money_out)}</td>
      <td className="num col-wide">{synced ? money(num(a.dividends) + num(a.interest)) : "—"}</td>
      <td className={`num ${a.realized ? tone(num(a.realized.gain)) : ""}`}>
        {a.realized ? signed(a.realized.gain) : "—"}
      </td>
      <td className={`num ${a.unrealized != null ? tone(num(a.unrealized)) : ""}`}>
        {a.unrealized != null ? signed(a.unrealized) : "—"}
      </td>
    </tr>
  );
}

function termLine(r: Realized): string {
  const parts = [`short term ${signed(r.short_term)}`, `long term ${signed(r.long_term)}`];
  if (Math.round(num(r.unknown_term)) !== 0) parts.push(`${signed(r.unknown_term)} term not given`);
  return parts.join(", ");
}

function tone(value: number): string {
  return Math.round(value) > 0 ? "gain" : Math.round(value) < 0 ? "loss" : "";
}
