import { useEffect } from "react";
import { ImportGains } from "./ImportGains";
import { ImportHoldings } from "./ImportHoldings";
import { ReviewQueue } from "./ReviewQueue";

interface Props {
  section: string | undefined;
}

/**
 * The tools a reader does not need every day (ADR 0016, F): importing holdings and realized gains
 * (ADR 0028), checking the company matches the resolver was unsure about, and how the app is wired.
 */
export function Settings({ section }: Props) {
  useEffect(() => {
    if (!section) return;
    document.getElementById(`section-${section}`)?.scrollIntoView({ block: "start" });
  }, [section]);
  return (
    <div className="page settings">
      <div id="section-import">
        <ImportHoldings />
      </div>
      <div id="section-gains">
        <ImportGains />
      </div>
      <div id="section-review">
        <ReviewQueue />
      </div>
      <section className="card" aria-labelledby="about-h" id="section-about">
        <h2 id="about-h">About this app</h2>
        <ul className="plain">
          <li>
            Everything here reads from your own copy of the data: holdings you imported, fund
            filings from the SEC, daily prices, news summaries and links. Nothing is sent anywhere.
          </li>
          <li>
            There is no login. The server listens on this machine only; reach it from elsewhere
            through Tailscale or an authenticating proxy, never the open internet.
          </li>
          <li>
            Historical numbers describe the past. Nothing on these pages is a prediction or a
            recommendation.
          </li>
        </ul>
      </section>
    </div>
  );
}
