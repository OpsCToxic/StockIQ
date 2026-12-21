import { useQuery } from "@tanstack/react-query";
import { fetchHoldings, fetchMarketTape } from "../api/client";
import { num, price, signedPercent } from "../lib/format";
import { useOpenCompany } from "../lib/openCompany";
import { AnimatedNumber, TokenAvatar } from "./Visuals";

/** One entry on the strip, from the market watchlist or your holdings. */
interface Quote {
  companyId: number;
  ticker: string;
  price: number;
  ret: number | null; // change since the last close
  mine: boolean; // you hold it
}

/**
 * A thin strip under the app bar scrolling like an exchange's ticker tape: the general market
 * first (the broad index funds and the largest US companies, `core/market.py`), then the rest of
 * your holdings after a "Yours" mark; a watchlist name you hold is marked in place. Each shows the
 * latest price and its change since the last close. It pauses on hover and focus and stands still
 * when reduced motion is asked for. Each item opens the company sheet. Prices update live: the
 * stream's `prices` event refetches both queries.
 */
export function TickerTape() {
  const holdings = useQuery({ queryKey: ["holdings"], queryFn: () => fetchHoldings(), retry: 0 });
  const market = useQuery({ queryKey: ["market", "tape"], queryFn: () => fetchMarketTape(), retry: 0 });
  const held = (holdings.data?.holdings ?? []).filter((h) => h.latest_price != null);
  const heldTickers = new Set(held.map((h) => h.ticker));
  const marketQuotes: Quote[] = (market.data?.items ?? []).map((m) => ({
    companyId: m.company_id,
    ticker: m.ticker,
    price: num(m.price),
    ret: m.change_return == null ? null : num(m.change_return),
    mine: heldTickers.has(m.ticker),
  }));
  const onTape = new Set(marketQuotes.map((q) => q.ticker));
  const yours: Quote[] = held
    .filter((h) => !onTape.has(h.ticker))
    .map((h) => ({
      companyId: h.holding_id,
      ticker: h.ticker,
      price: num(h.latest_price ?? 0),
      ret: h.latest_return == null ? null : num(h.latest_return),
      mine: true,
    }));
  const count = marketQuotes.length + yours.length;
  if (count === 0) return null;
  // Repeat the strip so it is always wider than the window, then twice for a seamless loop.
  const repeats = Math.max(1, Math.ceil(12 / count));
  return (
    <div className="tape" aria-label="Market and your holdings' latest prices">
      <div className="tape-track" style={{ animationDuration: `${count * repeats * 4}s` }}>
        {[0, 1].map((copy) => (
          <ul key={copy} className="tape-lap" aria-hidden={copy === 1 ? true : undefined}>
            {Array.from({ length: repeats }, (_, r) => {
              const focusable = copy === 0 && r === 0;
              return [
                ...marketQuotes.map((q) => <TapeItem key={`m-${q.ticker}-${r}`} q={q} focusable={focusable} />),
                yours.length > 0 && marketQuotes.length > 0 && (
                  <li key={`sep-${r}`} className="tape-sep" aria-hidden="true">
                    Yours
                  </li>
                ),
                ...yours.map((q) => <TapeItem key={`y-${q.ticker}-${r}`} q={q} focusable={focusable} />),
              ];
            })}
          </ul>
        ))}
      </div>
    </div>
  );
}

function TapeItem({ q, focusable }: { q: Quote; focusable: boolean }) {
  const openCompany = useOpenCompany();
  const dir = q.ret == null ? "" : q.ret > 0 ? "gain" : q.ret < 0 ? "loss" : "";
  return (
    <li>
      <button
        type="button"
        className={q.mine ? "tape-item mine" : "tape-item"}
        tabIndex={focusable ? 0 : -1}
        title={q.mine ? `${q.ticker}: you hold it` : undefined}
        onClick={() => openCompany(q.companyId)}
      >
        <TokenAvatar symbol={q.ticker} size={16} />
        <b>{q.ticker}</b>
        <AnimatedNumber value={q.price} format={price} />
        {q.ret != null && (
          <span className={dir}>
            {q.ret > 0 ? "▲" : q.ret < 0 ? "▼" : "–"} {signedPercent(q.ret, 2)}
          </span>
        )}
      </button>
    </li>
  );
}
