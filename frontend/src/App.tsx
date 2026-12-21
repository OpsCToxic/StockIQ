import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchExposure, isNotFound } from "./api/client";
import type { ExposureResponse } from "./api/types";
import { AppBar } from "./components/AppBar";
import { CompanySheetProvider } from "./components/CompanySheet";
import { CompanyLevel } from "./components/CompanyLevel";
import { EmptyState } from "./components/EmptyState";
import { EvidenceDrawer } from "./components/EvidenceDrawer";
import { HoldingLevel } from "./components/HoldingLevel";
import { Home } from "./components/Home";
import { Explore } from "./components/Explore";
import { PortfolioLevel, type Lens } from "./components/PortfolioLevel";
import { Settings } from "./components/Settings";
import { Summary } from "./components/Summary";
import { TickerTape } from "./components/TickerTape";
import { YearCard } from "./components/YearCard";
import { holdingHue } from "./lib/drill";
import { num } from "./lib/format";
import { hashFor, parseHash, type Page, type Route } from "./lib/route";

// Ask the API for every company inside each fund, so the drill-down can list them all.
const ALL_COMPANIES = 1000;

type Load =
  | { status: "loading"; previous?: ExposureResponse }
  | { status: "error"; message: string; notFound: boolean }
  | { status: "ok"; data: ExposureResponse };

/** Where the drill-down is: the whole portfolio, one holding, or one company. */
type View = { level: "portfolio" } | { level: "holding"; id: number } | { level: "company"; id: number };

const TITLES: Record<Page, string> = {
  home: "Home",
  portfolio: "Portfolio",
  explore: "Explore",
  settings: "Settings",
};

// The everyday pages; Settings is the gear beside them (Cameron 2026-12-21).
const NAV: readonly Page[] = ["home", "portfolio", "explore"];

export default function App() {
  // The page and its parameters live in the URL hash, so a reload or a shared link lands on the
  // same page.
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));
  useEffect(() => {
    const onHash = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const page = route.page;
  const openHolding = route.params.get("open");

  const [asOfDate, setAsOfDate] = useState("");
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [view, setView] = useState<View>({ level: "portfolio" });
  const [lens, setLens] = useState<Lens>("holdings");
  const [edgeId, setEdgeId] = useState<number | null>(null);

  // A link from Home opens one holding straight away.
  useEffect(() => {
    if (page === "portfolio" && openHolding) setView({ level: "holding", id: Number(openHolding) });
  }, [page, openHolding]);

  useEffect(() => {
    if (page !== "portfolio") return; // load the portfolio page only when it is shown
    let cancelled = false;
    setLoad((prev) => ({ status: "loading", previous: prev.status === "ok" ? prev.data : undefined }));
    setEdgeId(null);
    // A date means "as of the end of that day"; empty means now.
    fetchExposure(asOfDate ? `${asOfDate}T23:59:59Z` : undefined, ALL_COMPANIES)
      .then((data) => {
        if (!cancelled) setLoad({ status: "ok", data });
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setLoad({
            status: "error",
            message: error instanceof Error ? error.message : String(error),
            notFound: isNotFound(error),
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [asOfDate, page]);

  const closeEvidence = useCallback(() => setEdgeId(null), []);
  const data = load.status === "ok" ? load.data : load.status === "loading" ? load.previous : undefined;

  return (
    <CompanySheetProvider>
    <main>
      <AppBar page={page} nav={NAV} titles={TITLES} />
      <TickerTape />
      {/* Every page goes straight to its content, like Home: the title is for screen readers. */}
      <div className="topbar topbar-hidden">
        <h1 className="visually-hidden">{TITLES[page]}</h1>
      </div>

      {page === "home" && <Home />}
      {page === "explore" && <Explore params={route.params} />}
      {page === "settings" && <Settings section={route.params.get("section") ?? undefined} />}

      {page === "portfolio" && load.status === "error" && load.notFound && (
        <EmptyState
          title="Nothing here yet"
          body="Import your holdings to see what each one is made of."
          action={{ href: hashFor("settings", { section: "import" }), label: "Import your holdings" }}
        />
      )}
      {page === "portfolio" && load.status === "error" && !load.notFound && (
        <p className="error" role="alert">
          {load.message}
        </p>
      )}
      {page === "portfolio" && load.status === "loading" && !data && <p className="muted">Loading…</p>}

      {page === "portfolio" && data && (
        <div className={load.status === "loading" ? "page portfolio refetching" : "page portfolio"}>
          <Summary data={data} asOfDate={asOfDate} onAsOfDate={setAsOfDate} />
          <YearCard asOf={asOfDate ? `${asOfDate}T23:59:59Z` : undefined} />
          <Drill data={data} view={view} setView={setView} lens={lens} setLens={setLens} onOpenEvidence={setEdgeId} />
          <details className="notes">
            <summary>About these numbers</summary>
            <ul>
              {data.caveats.map((c) => (
                <li key={c}>{c}</li>
              ))}
              <li>
                "Spread across about N companies" is the effective number of companies, 1 over the
                Herfindahl index of your company shares
                {data.herfindahl.map((h) => ` (${h.basis}: ${num(h.hhi).toFixed(2)})`).join("")}.
              </li>
              <li>These describe what you hold at the dates shown. They are not predictions.</li>
            </ul>
          </details>
        </div>
      )}
      {page === "portfolio" && edgeId != null && <EvidenceDrawer edgeId={edgeId} onClose={closeEvidence} />}
    </main>
    </CompanySheetProvider>
  );
}

function Drill(props: {
  data: ExposureResponse;
  view: View;
  setView: (view: View) => void;
  lens: Lens;
  setLens: (lens: Lens) => void;
  onOpenEvidence: (edgeId: number) => void;
}) {
  const { data, view, setView, lens, setLens, onOpenEvidence } = props;
  const total = num(data.total_value);
  // Hues follow the holding, in value order, and never cycle.
  const hues = useMemo(() => new Map(data.holdings.map((h, i) => [h.holding_id, holdingHue(i)])), [data.holdings]);

  // A view can point at something a different as-of date no longer has; fall back to the top.
  const holding = view.level === "holding" ? data.holdings.find((h) => h.holding_id === view.id) : undefined;
  const bar = view.level === "company" ? data.exposure.find((b) => b.company_id === view.id) : undefined;
  const current = view.level === "portfolio" ? "portfolio" : holding ? "holding" : bar ? "company" : "portfolio";

  const openHolding = (id: number) => setView({ level: "holding", id });
  const openCompany = (id: number) => setView({ level: "company", id });

  return (
    <section className="card drill" aria-labelledby="drill-h">
      <nav className="crumbs" aria-label="Where you are">
        <ol>
          <li>
            {current === "portfolio" ? (
              <span aria-current="page" id="drill-h">
                Portfolio
              </span>
            ) : (
              <button type="button" className="link" onClick={() => setView({ level: "portfolio" })}>
                Portfolio
              </button>
            )}
          </li>
          {current === "holding" && holding && (
            <li aria-current="page" id="drill-h">
              {holding.holding}
            </li>
          )}
          {current === "company" && bar && (
            <li aria-current="page" id="drill-h">
              {bar.name}
            </li>
          )}
        </ol>
        {current !== "portfolio" && (
          <button type="button" className="back" onClick={() => setView({ level: "portfolio" })}>
            ‹ Back
          </button>
        )}
      </nav>
      <div className="level" key={`${current}-${view.level === "portfolio" ? lens : view.id}`}>
        {current === "portfolio" && (
          <PortfolioLevel data={data} lens={lens} setLens={setLens} hues={hues} onOpenHolding={openHolding} onOpenCompany={openCompany} />
        )}
        {current === "holding" && holding && (
          <HoldingLevel holding={holding} hue={hues.get(holding.holding_id) ?? "var(--node-muted)"} total={total} onOpenEvidence={onOpenEvidence} />
        )}
        {current === "company" && bar && (
          <CompanyLevel bar={bar} holdings={data.holdings} hues={hues} total={total} onOpenHolding={openHolding} onOpenEvidence={onOpenEvidence} />
        )}
      </div>
    </section>
  );
}
