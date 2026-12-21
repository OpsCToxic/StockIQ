import { describe, expect, it } from "vitest";
import { headingFor, parseWindow, sinceFor, sortFor } from "./newsWindow";

describe("parseWindow", () => {
  it("defaults to today", () => {
    expect(parseWindow(null)).toBe("today");
  });

  it("accepts the known windows and ignores anything else", () => {
    expect(parseWindow("7d")).toBe("7d");
    expect(parseWindow("1y")).toBe("today");
  });
});

describe("sinceFor", () => {
  const now = new Date(2026, 10, 9, 15, 30); // 9 Nov 2026, 15:30 local time

  it("starts Today at local midnight", () => {
    expect(new Date(sinceFor("today", now)).getTime()).toBe(new Date(2026, 10, 9, 0, 0).getTime());
  });

  it("counts the other windows back from now", () => {
    const sevenDays = 7 * 24 * 60 * 60 * 1000;
    expect(new Date(sinceFor("7d", now)).getTime()).toBe(now.getTime() - sevenDays);
    expect(new Date(sinceFor("30d", now)).getTime()).toBe(now.getTime() - 30 * 24 * 60 * 60 * 1000);
  });
});

describe("headingFor", () => {
  it("names the window", () => {
    expect(headingFor("today")).toBe("News Today");
    expect(headingFor("30d")).toBe("Top stories, last 30 days");
  });
});

describe("sortFor", () => {
  it("reads the short windows newest first and the month by impact", () => {
    expect(sortFor("today")).toBe("newest");
    expect(sortFor("7d")).toBe("newest");
    expect(sortFor("30d")).toBe("impact");
  });
});
