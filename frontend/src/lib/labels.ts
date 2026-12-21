/**
 * Plain-language wording for the numbers the API sends (ADR 0016, D). The API keeps its own
 * keys and labels; every sentence a reader sees by default is written here, so the words can be
 * reviewed in one place. Technical terms (Herfindahl, R², loadings, pro forma) stay in the
 * "About these numbers" blocks and the drawers, not on the default views.
 */
import type { Flag, HoldingRow, Tone } from "../api/types";
import { num, percent } from "./format";

/** The sentence under "What stands out" for one concentration flag. */
export function flagSentence(f: Flag): string {
  const share = percent(f.share, 0);
  if (f.kind === "coverage") {
    return `${share} of your portfolio is in funds whose holdings are not known yet`;
  }
  if (f.kind === "company") {
    return f.basis === "economic"
      ? `${f.name} is ${share} of your money once swaps are counted`
      : `${f.name} is ${share} of your money`;
  }
  if (f.kind === "country") return `${share} of your money is in ${countryName(f.name)} companies`;
  return `${share} of your money is in ${f.name}`;
}

const COUNTRIES: Record<string, string> = { US: "US", GB: "UK", CA: "Canadian", JP: "Japanese" };

export function countryName(code: string): string {
  return COUNTRIES[code] ?? code;
}

/** "You are spread across about 2 companies" from the effective number of companies. */
export function spreadSentence(effectiveN: string | number, countingSwaps: boolean): string {
  const n = num(effectiveN);
  const about = n < 10 ? n.toFixed(1) : Math.round(n).toString();
  const tail = countingSwaps ? ", counting swaps" : "";
  return `Your money behaves as if spread across about ${about} companies${tail}`;
}

/** One line under a holding on Home: what it really is once a fund is opened up. */
export function lookThroughNote(h: HoldingRow): string {
  if (h.kind === "stock") return "One company, held directly";
  if (h.companies === 0) return "A fund whose holdings are not known yet";
  const top = h.top_company ?? "one company";
  const share = h.top_company_share == null ? null : num(h.top_company_share);
  if (h.has_swaps && share != null && share >= 1.2) {
    return `Really ${top} at ${share.toFixed(1)}x this position, through swaps`;
  }
  if (h.companies === 1) return `A fund that is all ${top}`;
  const largest = share == null ? "" : `, the largest ${top} at ${percent(share, 0)}`;
  return `${h.companies} companies${largest}`;
}

/** The day's move in words, for the Home hero line. */
export function moveWord(change: number): string {
  if (change > 0) return "up";
  if (change < 0) return "down";
  return "flat";
}

const TONE_WORDS: Record<string, string> = {
  positive: "Positive",
  negative: "Negative",
  neutral: "Neutral",
};

/** The chip text for an article's tone toward a company (ADR 0020). */
export function toneWord(t: Pick<Tone, "label">): string {
  return TONE_WORDS[t.label] ?? t.label;
}

/** The hover text behind the tone chip: the score, and Massive's opinion when it differs. */
export function toneDetail(t: Tone): string {
  const score = num(t.score);
  const signed = `${score >= 0 ? "+" : ""}${score.toFixed(2)}`;
  const lines = [
    `Tone of the wording toward this company, read by a model (FinBERT), score ${signed} from -1 to +1.`,
    "Not checked by hand, and not a forecast.",
  ];
  if (t.vendor_label) {
    const agrees = t.vendor_label === t.label ? "agrees" : `says ${toneWord({ label: t.vendor_label }).toLowerCase()}`;
    const late = t.vendor_hindsight ? " (possibly written after the price moved)" : "";
    lines.push(`Massive's model ${agrees}${late}.`);
    if (t.vendor_reasoning) lines.push(t.vendor_reasoning);
  }
  return lines.join("\n");
}

/** The note under a feed that shows tones. */
export const TONE_NOTE =
  "Tone is a model's reading of each headline and summary: not checked by hand, and not a forecast.";

const NY = "America/New_York";
const nyDate = new Intl.DateTimeFormat("en-CA", { timeZone: NY, year: "numeric", month: "2-digit", day: "2-digit" });
const nyTime = new Intl.DateTimeFormat("en-US", { timeZone: NY, hour: "numeric", minute: "2-digit" });
const nyWeekday = new Intl.DateTimeFormat("en-US", { timeZone: NY, weekday: "short" });
const nyMonthDay = new Intl.DateTimeFormat("en-US", { timeZone: NY, month: "short", day: "numeric" });

/**
 * When the latest price was current (ADR 0022), in New York time: "as of 10:45 AM ET · 15 min
 * delayed" today, "as of Fri 8:00 PM ET · …" within the week, or "at Thursday's close" for a daily
 * close. `now` is a parameter so tests can fix it.
 */
export function priceAsOf(at: string, delayed: boolean, delayMinutes: number, now: Date = new Date()): string {
  const t = new Date(at);
  const today = nyDate.format(t) === nyDate.format(now);
  const thisWeek = now.getTime() - t.getTime() < 6 * 86_400_000;
  const day = thisWeek ? nyWeekday.format(t) : nyMonthDay.format(t);
  const text = delayed
    ? `as of ${today ? "" : `${day} `}${nyTime.format(t)} ET · ${delayMinutes} min delayed`
    : today
      ? "at today's close"
      : `at the close on ${day}`;
  return text.replace(/ /g, " "); // newer ICU puts a narrow no-break space before AM/PM
}

const utcDay = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC",
  weekday: "short",
  month: "short",
  day: "numeric",
});

/** The label beside every price change on Home: it is always measured from the last close. */
export const SINCE_LAST_CLOSE = "since last close";

/**
 * The hover text naming that close: "Since the last close, Fri, Dec 18". On a weekday evening the
 * official close is not out yet, so the day's last minute of trading stands in (`provisional`).
 * `day` is a New York date (YYYY-MM-DD).
 */
export function lastCloseDetail(day: string, provisional = false): string {
  const named = utcDay.format(new Date(`${day}T12:00:00Z`)); // midday UTC keeps the date's own day
  const note = provisional
    ? " (its last minute of trading; the official close arrives overnight)"
    : "";
  return `Since the last close, ${named}${note}`;
}

/** When the Reddit data ends, in New York time: the archive runs behind Reddit. */
export function dataThrough(at: string, now: Date = new Date()): string {
  const t = new Date(at);
  const thisWeek = now.getTime() - t.getTime() < 6 * 86_400_000;
  const day = thisWeek ? nyWeekday.format(t) : nyMonthDay.format(t);
  return `data through ${day} ${nyTime.format(t)} ET`.replace(/ /g, " ");
}

const LEGAL_SUFFIX = /[,.]?\s+(inc|corp|corporation|co|company|ltd|plc|pbc|lp|n\.?v|s\.?a|holdings|group)\.?$/i;

/** A company name for a chip: legal suffixes dropped, shouting capitals put in title case. */
export function shortName(name: string): string {
  let out = name.replace(/\/[A-Z]+\/?$/, "").trim(); // "COSTCO WHOLESALE CORP /NEW"
  for (let i = 0; i < 2 && LEGAL_SUFFIX.test(out); i++) out = out.replace(LEGAL_SUFFIX, "").trim();
  if (out === out.toUpperCase() && /[A-Z]{4,}/.test(out)) {
    out = out.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
  }
  return out;
}

export interface Pill {
  text: string;
  kind: "up" | "down" | "flat" | "new";
}

/** The attention chip: up, about usual, quieter, or new (no posts in the 30 days before). */
export function attentionPill(ratio: number | null | undefined, usual: number): Pill {
  if (usual <= 0 || ratio == null) return { text: "New", kind: "new" };
  if (ratio >= 1.5) return { text: `▲ ${ratio.toFixed(1)}× usual`, kind: "up" };
  if (ratio <= 0.67) return { text: "▼ Quieter", kind: "down" };
  return { text: "≈ Usual", kind: "flat" };
}
