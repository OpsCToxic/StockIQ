import { describe, expect, it } from "vitest";
import { exploreHash, hashFor, parseHash } from "./route";

describe("parseHash", () => {
  it("reads the page and its parameters", () => {
    const route = parseHash("#explore?holding=VOO");
    expect(route.page).toBe("explore");
    expect(route.params.get("holding")).toBe("VOO");
  });

  it("falls back to the home page for an empty or unknown hash", () => {
    expect(parseHash("").page).toBe("home");
    expect(parseHash("#nonsense").page).toBe("home");
    expect(parseHash("#moved?date=2026-07-23").page).toBe("home"); // the removed page
  });

  it("keeps the older page names working", () => {
    expect(parseHash("#exposure").page).toBe("portfolio");
    expect(parseHash("#holdings?open=7").page).toBe("portfolio");
    expect(parseHash("#holdings?open=7").params.get("open")).toBe("7");
    const filings = parseHash("#filings?holding=VOO");
    expect(filings.page).toBe("explore");
    expect(filings.params.get("tab")).toBe("filings");
    expect(filings.params.get("holding")).toBe("VOO");
    // Filings' window has its own name, so it cannot collide with the news cards' on one page.
    const old = parseHash("#filings?window=1y");
    expect(old.params.get("fwindow")).toBe("1y");
    expect(old.params.get("window")).toBeNull();
    const review = parseHash("#review");
    expect(review.page).toBe("settings");
    expect(review.params.get("section")).toBe("review");
  });

  it("knows every page", () => {
    const news = parseHash("#news?window=7d");
    expect(news.page).toBe("explore");
    expect(news.params.get("tab")).toBe("mine");
    expect(news.params.get("window")).toBe("7d");
    expect(parseHash("#news?tab=filings").params.get("tab")).toBe("filings");
    for (const page of ["home", "portfolio", "explore", "settings"] as const) {
      expect(parseHash(`#${page}`).page).toBe(page);
    }
  });
});

describe("exploreHash", () => {
  it("changes one card's filters and keeps the other cards'", () => {
    const current = new URLSearchParams("tab=mine&sector=all&window=7d&fwindow=1y");
    expect(exploreHash(current, { window: undefined, holding: "VOO" })).toBe(
      "#explore?sector=all&fwindow=1y&holding=VOO",
    );
    expect(exploreHash(new URLSearchParams("tab=filings"), {})).toBe("#explore");
  });
});

describe("hashFor", () => {
  it("round-trips with parseHash and drops empty parameters", () => {
    expect(hashFor("explore", { holding: "VOO", other: undefined })).toBe("#explore?holding=VOO");
    expect(hashFor("settings")).toBe("#settings");
    expect(parseHash(hashFor("settings", { section: "import" })).params.get("section")).toBe("import");
  });
});
