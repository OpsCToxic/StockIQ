import type { HoldingRow, SocialChip } from "../api/types";
import { money, num, percent, price, signed, signedPercent } from "../lib/format";
import { SINCE_LAST_CLOSE, attentionPill, lastCloseDetail, shortName, toneWord } from "../lib/labels";
import { hashFor } from "../lib/route";

interface Props {
  rows: HoldingRow[];
  cash: string;
  /** Reddit chips by holding id (ADR 0024): shown only for holdings with enough posts. */
  social?: Map<number, SocialChip>;
}

/**
 * What you own, one row each: the latest price and its change since the previous close, value at
 * that price, share of the portfolio, number of shares, what you paid per share and the gain
 * since. A row opens the holding on the Holdings page.
 */
export function HoldingsTable({ rows, cash, social }: Props) {
  const anyCost = rows.some((h) => h.cost_basis != null);
  return (
    <table className="holdings-table">
      <thead>
        <tr>
          <th scope="col">Holding</th>
          <th scope="col" className="num col-price">
            Price
            <span className="th-note">{SINCE_LAST_CLOSE}</span>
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
              Paid per share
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
        {rows.map((h) => {
          const gain = h.gain == null ? null : num(h.gain);
          const move = h.latest_return == null ? null : num(h.latest_return);
          return (
            <tr key={h.holding_id}>
              <th scope="row">
                <a className="row-link" href={hashFor("holdings", { open: String(h.holding_id) })}>
                  <b>{h.ticker}</b> <span className="h-name">{h.name}</span>
                </a>
                <RedditChip chip={social?.get(h.holding_id)} />
              </th>
              <td className="num col-price">
                {h.latest_price == null ? (
                  <span className="muted">—</span>
                ) : (
                  <>
                    {price(h.latest_price)}
                    {move != null && (
                      <span
                        className={`row-note ${tone(move)}`}
                        title={h.latest_since ? lastCloseDetail(h.latest_since, h.latest_since_provisional) : undefined}
                      >
                        {signedPercent(move, 2)}
                      </span>
                    )}
                  </>
                )}
              </td>
              <td className="num">
                {money(h.latest_value)}
                {gain != null && h.gain_share != null && (
                  <span className={`row-note phone-only ${tone(gain)}`}>
                    {signed(gain)} ({signedPercent(h.gain_share, 1)}) since you bought
                  </span>
                )}
              </td>
              <td className="num col-share">{percent(h.share, 0)}</td>
              <td className="num col-qty">{num(h.qty).toLocaleString("en-US", { maximumFractionDigits: 4 })}</td>
              {anyCost && (
                <td className="num col-paid">
                  {h.price_paid == null ? <span className="muted">—</span> : price(h.price_paid)}
                </td>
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
        })}
        {num(cash) > 0 && (
          <tr>
            <th scope="row">
              <b>Cash</b>
            </th>
            <td className="num muted col-price">—</td>
            <td className="num">{money(cash)}</td>
            <td className="num muted col-share">—</td>
            <td className="num muted col-qty">—</td>
            {anyCost && <td className="num muted col-paid">—</td>}
            {anyCost && <td className="num muted col-gain">—</td>}
          </tr>
        )}
      </tbody>
    </table>
  );
}

/** A pill under a holding: the company it reaches that Reddit discusses most (ADR 0024). */
function RedditChip({ chip }: { chip: SocialChip | undefined }) {
  if (!chip) return null;
  const attention = attentionPill(chip.ratio, chip.ratio == null ? 0 : 1);
  const toneText = chip.tone_shown && chip.tone ? toneWord({ label: chip.tone }) : null;
  const toneKind = chip.tone === "positive" ? "pill-gain" : chip.tone === "negative" ? "pill-loss" : "";
  return (
    <span
      className={`pill social-pill ${chip.tone_shown ? toneKind : ""}`}
      title={`${chip.company}: ${chip.posts} Reddit posts in the latest 24 hours of data${toneText ? `; tone ${toneText.toLowerCase()} (FinBERT, unverified, not a forecast)` : ""}`}
    >
      Reddit · {shortName(chip.company)} {attention.text}
      {toneText ? ` · ${toneText}` : ""}
    </span>
  );
}

function tone(value: number | null): string {
  if (value == null) return "";
  return value > 0 ? "gain" : value < 0 ? "loss" : "";
}
