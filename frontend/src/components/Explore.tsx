import { useEffect } from "react";
import { useLiveNews } from "../lib/liveNews";
import { Movers } from "./Movers";
import { BreakingCard, FilingsCard, MyNewsCard } from "./News";
import { Popping } from "./Popping";
import { Search } from "./Search";

const FIRST = 10; // What's popping rows before "Show all"; the card scrolls inside itself

type Section = "movers" | "breaking" | "popping" | "mine" | "filings";
const SECTIONS: readonly (readonly [Section, string])[] = [
  ["movers", "Winners & losers"],
  ["breaking", "Breaking news"],
  ["popping", "What's popping"],
  ["mine", "My news"],
  ["filings", "Filings"],
];

function jump(section: Section): void {
  document.getElementById(`explore-${section}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

/**
 * Explore (ADR 0027; one page since Cameron 2026-12-21): the place for looking beyond Home, as one
 * scroll of cards instead of tabs. A search box opens any company or fund in the company sheet;
 * below it the market's top winners and losers, breaking news by sector beside what Reddit is
 * talking about, then your own news and filings in depth. The long lists scroll inside their
 * cards. Each card keeps its filters in the URL under its own names, so one card's filter never
 * resets another's (winners and losers share `mwindow`: day, week or month). `?tab=mine` (and the old `#news` and `#filings`) scroll to that card.
 */
export function Explore({ params }: { params: URLSearchParams }) {
  const live = useLiveNews(); // new stories and Reddit posts refresh the cards as soon as they land
  const tab = params.get("tab");
  useEffect(() => {
    if (!tab || !SECTIONS.some(([key]) => key === tab)) return;
    // The cards above grow as their lists load, so scroll again once they have settled.
    const timers = [0, 600, 2000].map((ms) => window.setTimeout(() => jump(tab as Section), ms));
    return () => timers.forEach((id) => window.clearTimeout(id));
  }, [tab]);
  return (
    <div className="page explore">
      <div className="explore-bar">
        <nav className="explore-jump" aria-label="Jump to a card">
          {SECTIONS.map(([key, label]) => (
            <button key={key} type="button" onClick={() => jump(key)}>
              {label}
            </button>
          ))}
        </nav>
        <Search />
      </div>
      <div className="explore-grid">
        <div id="explore-movers" className="explore-row explore-movers">
          <Movers params={params} />
        </div>
        <div className="explore-row">
          <div id="explore-breaking" className="explore-cell">
            <BreakingCard live={live} params={params} />
          </div>
          <div id="explore-popping" className="explore-cell">
            <section className="card explore-popping" aria-labelledby="social-h">
              <Popping first={FIRST} />
            </section>
          </div>
        </div>
        <div className="explore-row">
          <div id="explore-mine" className="explore-cell">
            <MyNewsCard live={live} params={params} />
          </div>
          <div id="explore-filings" className="explore-cell">
            <FilingsCard />
          </div>
        </div>
      </div>
    </div>
  );
}
