import { describe, expect, it } from "vitest";
import type { Flag, HoldingRow, Tone } from "../api/types";
import {
  attentionPill,
  dataThrough,
  flagSentence,
  lookThroughNote,
  lastCloseDetail,
  priceAsOf,
  shortName,
  spreadSentence,
  toneDetail,
  toneWord,
} from "./labels";

const flag = (over: Partial<Flag>): Flag => ({
  kind: "company",
  basis: "funded",
  name: "Tesla, Inc.",
  value: "1",
  share: "0.9911",
  threshold: "0.1",
  ...over,
});

const row = (over: Partial<HoldingRow>): HoldingRow => ({
  holding_id: 1,
  ticker: "X",
  name: "X",
  kind: "fund",
  qty: "1",
  value: "100",
  share: "0.5",
  cost_basis: null,
  price_paid: null,
  gain: null,
  gain_share: null,
  price_date: null,
  last_close: null,
  prev_close: null,
  day_return: null,
  day_change: null,
  companies: 0,
  top_company: null,
  top_company_share: null,
  has_swaps: false,
  report_as_of: null,
  latest_price: null,
  latest_at: null,
  latest_delayed: false,
  latest_value: "100",
  latest_change: null,
  latest_return: null,
  latest_since: null,
  latest_since_provisional: false,
  ...over,
});

describe("flagSentence", () => {
  it("says what a concentration flag means without jargon", () => {
    expect(flagSentence(flag({ basis: "economic" }))).toBe(
      "Tesla, Inc. is 99% of your money once swaps are counted",
    );
    expect(flagSentence(flag({ kind: "country", name: "US", share: "0.552" }))).toBe(
      "55% of your money is in US companies",
    );
    expect(flagSentence(flag({ kind: "coverage", share: "0.2" }))).toContain("not known yet");
  });
});

describe("lookThroughNote", () => {
  it("names leverage, a single company, many companies and a plain stock", () => {
    expect(
      lookThroughNote(row({ companies: 1, top_company: "Tesla, Inc.", top_company_share: "1.99999", has_swaps: true })),
    ).toBe("Really Tesla, Inc. at 2.0x this position, through swaps");
    expect(lookThroughNote(row({ companies: 490, top_company: "NVIDIA CORP", top_company_share: "0.0751" }))).toBe(
      "490 companies, the largest NVIDIA CORP at 8%",
    );
    expect(lookThroughNote(row({ kind: "stock", companies: 1 }))).toBe("One company, held directly");
    expect(lookThroughNote(row({}))).toContain("not known yet");
  });
});

describe("the rest", () => {
  it("rounds the effective number of companies sensibly", () => {
    expect(spreadSentence("2.2177", true)).toBe(
      "Your money behaves as if spread across about 2.2 companies, counting swaps",
    );
    expect(spreadSentence("25.4", false)).toBe("Your money behaves as if spread across about 25 companies");
  });
});

const tone = (over: Partial<Tone>): Tone => ({
  label: "negative",
  score: "-0.68",
  model: "ProsusAI/finbert@0bc2ac10dda6/t1",
  vendor_label: null,
  vendor_reasoning: null,
  vendor_hindsight: null,
  ...over,
});

describe("tone", () => {
  it("names the label in plain words", () => {
    expect(toneWord(tone({ label: "positive" }))).toBe("Positive");
  });

  it("gives the signed score and says it is unchecked and not a forecast", () => {
    const text = toneDetail(tone({}));
    expect(text).toContain("score -0.68 from -1 to +1");
    expect(text).toContain("not a forecast");
    expect(text).not.toContain("Massive");
  });

  it("says when Massive's model disagrees, and when its label may carry hindsight", () => {
    const text = toneDetail(
      tone({ vendor_label: "positive", vendor_reasoning: "Beat estimates.", vendor_hindsight: true }),
    );
    expect(text).toContain("Massive's model says positive (possibly written after the price moved).");
    expect(text).toContain("Beat estimates.");
    expect(toneDetail(tone({ vendor_label: "negative" }))).toContain("Massive's model agrees.");
  });
});

describe("priceAsOf", () => {
  const saturdayNoon = new Date("2026-12-19T17:00:00Z");
  it("gives the time and the delay for a minute bar from today", () => {
    expect(priceAsOf("2026-12-19T15:46:00Z", true, 15, saturdayNoon)).toBe(
      "as of 10:46 AM ET · 15 min delayed",
    );
  });
  it("names the weekday for an after-hours bar from an earlier day this week", () => {
    expect(priceAsOf("2026-12-19T01:00:00Z", true, 15, saturdayNoon)).toBe(
      "as of Fri 8:00 PM ET · 15 min delayed",
    );
  });
  it("says a daily close is a close, with its day", () => {
    expect(priceAsOf("2026-12-18T21:00:00Z", false, 15, saturdayNoon)).toBe("at the close on Fri");
    expect(priceAsOf("2026-12-01T21:00:00Z", false, 15, saturdayNoon)).toBe("at the close on Dec 1");
  });
});

describe("lastCloseDetail", () => {
  it("names the day of the last close", () => {
    expect(lastCloseDetail("2026-12-18")).toBe("Since the last close, Fri, Dec 18");
  });
  it("says when the session's last minute stands in for an official close not out yet", () => {
    expect(lastCloseDetail("2026-12-21", true)).toBe(
      "Since the last close, Mon, Dec 21 (its last minute of trading; the official close arrives overnight)",
    );
  });
});

describe("social wording", () => {
  it("says when the data ends", () => {
    expect(dataThrough("2026-12-17T18:06:45Z", new Date("2026-12-20T05:00:00Z"))).toBe(
      "data through Thu 1:06 PM ET",
    );
  });
});

describe("chips", () => {
  it("shortens company names for a chip", () => {
    expect(shortName("NVIDIA CORP")).toBe("Nvidia");
    expect(shortName("ADVANCED MICRO DEVICES INC")).toBe("Advanced Micro Devices");
    expect(shortName("Tesla, Inc.")).toBe("Tesla");
    expect(shortName("COSTCO WHOLESALE CORP /NEW")).toBe("Costco Wholesale");
    expect(shortName("Anthropic, PBC")).toBe("Anthropic");
  });
  it("turns attention into a short chip", () => {
    expect(attentionPill(2.31, 4)).toEqual({ text: "▲ 2.3× usual", kind: "up" });
    expect(attentionPill(1.0, 4).kind).toBe("flat");
    expect(attentionPill(0.5, 4)).toEqual({ text: "▼ Quieter", kind: "down" });
    expect(attentionPill(null, 0).kind).toBe("new");
  });
});
