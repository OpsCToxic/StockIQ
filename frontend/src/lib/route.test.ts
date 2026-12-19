import { describe, expect, it } from "vitest";
import { hashFor, parseHash } from "./route";

describe("parseHash", () => {
  it("reads the page and its parameters", () => {
    const route = parseHash("#news?holding=VOO");
    expect(route.page).toBe("news");
    expect(route.params.get("holding")).toBe("VOO");
  });

  it("falls back to the home page for an empty or unknown hash", () => {
    expect(parseHash("").page).toBe("home");
    expect(parseHash("#nonsense").page).toBe("home");
    expect(parseHash("#moved?date=2026-07-23").page).toBe("home"); // the removed page
  });

  it("keeps the older page names working", () => {
    expect(parseHash("#exposure").page).toBe("holdings");
    const review = parseHash("#review");
    expect(review.page).toBe("settings");
    expect(review.params.get("section")).toBe("review");
  });

  it("knows every page", () => {
    for (const page of ["home", "holdings", "news", "filings", "settings"] as const) {
      expect(parseHash(`#${page}`).page).toBe(page);
    }
  });
});

describe("hashFor", () => {
  it("round-trips with parseHash and drops empty parameters", () => {
    expect(hashFor("news", { holding: "VOO", other: undefined })).toBe("#news?holding=VOO");
    expect(hashFor("settings")).toBe("#settings");
    expect(parseHash(hashFor("settings", { section: "import" })).params.get("section")).toBe("import");
  });
});
