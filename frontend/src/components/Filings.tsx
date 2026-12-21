import { useQuery } from "@tanstack/react-query";
import { fetchFilings } from "../api/client";
import type { FilingItem } from "../api/types";
import { dateLabel, percent } from "../lib/format";
import { exploreHash, parseHash } from "../lib/route";
import { Segmented } from "./Segmented";

const PAGE_SIZE = 100;

type Form = "all" | "annual" | "quarterly" | "current";
type Window = "30d" | "90d" | "1y";

const FORMS: readonly { key: Form; label: string; hint: string }[] = [
  { key: "all", label: "All", hint: "Every kind" },
  { key: "current", label: "8-K", hint: "Current reports: filed when something happens" },
  { key: "quarterly", label: "10-Q", hint: "Quarterly reports" },
  { key: "annual", label: "10-K", hint: "Annual reports" },
];
const WINDOWS: readonly { key: Window; label: string; days: number }[] = [
  { key: "30d", label: "30 days", days: 30 },
  { key: "90d", label: "90 days", days: 90 },
  { key: "1y", label: "1 year", days: 365 },
];

const TIME = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });

interface Filters {
  holding?: string;
  company?: number;
  form: Form;
  window: Window;
}

/**
 * The SEC filings of the companies behind your holdings, newest first by when each became public:
 * the News page's second tab (Cameron 2026-12-21). Filters live in the URL
 * (`#explore?holding=VOO&form=current&fwindow=1y`; the holding is shared with My news). Without a holding it covers the
 * companies that are at least 1% of your money; with one, every company that holding reaches at
 * 0.1% or more. Links go to the filing on EDGAR; the text is not copied here.
 */
export function FilingsPanel() {
  const params = parseHash(window.location.hash).params;
  const companyParam = params.get("company");
  const filters: Filters = {
    holding: params.get("holding") ?? undefined,
    company: companyParam ? Number(companyParam) : undefined,
    form: (FORMS.find((f) => f.key === params.get("form"))?.key ?? "all") as Form,
    window: (WINDOWS.find((w) => w.key === params.get("fwindow"))?.key ?? "90d") as Window,
  };
  const choose = (change: Partial<Filters>) => {
    const next = { ...filters, ...change };
    window.location.hash = exploreHash(params, {
      holding: next.holding, // shared with the My news card beside it
      company: next.company == null ? undefined : String(next.company),
      form: next.form === "all" ? undefined : next.form, // defaults stay out of the URL
      fwindow: next.window === "90d" ? undefined : next.window,
    });
  };
  const days = WINDOWS.find((w) => w.key === filters.window)?.days ?? 90;
  const filings = useQuery({
    queryKey: ["filings", filters.holding ?? "all", filters.company ?? "all", filters.form, filters.window],
    queryFn: () =>
      fetchFilings({
        holding: filters.holding,
        company: filters.company,
        form: filters.form,
        since: new Date(Date.now() - days * 24 * 60 * 60 * 1000).toISOString(),
        limit: PAGE_SIZE,
      }),
    placeholderData: (previous) => previous, // keep the list on screen while a filter loads
  });
  const data = filings.data;
  const holdings = data?.holdings ?? [];
  const companies = data?.companies ?? [];

  return (
    <>
      <div className="toolbar">
        <Segmented
          label="Time window"
          value={filters.window}
          onChange={(w) => choose({ window: w })}
          options={WINDOWS.map((w) => [w.key, w.label, `Filed in the last ${w.label}`] as const)}
        />
        <Segmented
          label="Kind of filing"
          value={filters.form}
          onChange={(f) => choose({ form: f })}
          options={FORMS.map((f) => [f.key, f.label, f.hint] as const)}
        />
        {holdings.length > 0 && (
          <Segmented
            label="Filter the filings by holding"
            value={filters.holding ?? ""}
            onChange={(h) => choose({ holding: h || undefined, company: undefined })}
            options={[
              ["", "All holdings", "The companies that are at least 1% of your money"],
              ...holdings.map((h) => [h, h, `Every company ${h} reaches at 0.1% of your money or more`] as const),
            ]}
          />
        )}
        {companies.length > 1 && (
          <select
            className="select"
            aria-label="Company"
            value={filters.company ?? ""}
            onChange={(e) => choose({ company: e.target.value ? Number(e.target.value) : undefined })}
          >
            <option value="">All {companies.length} companies</option>
            {companies.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({percent(c.share, 1)} of your money)
              </option>
            ))}
          </select>
        )}
      </div>

      {filings.isPending && <p className="muted">Loading…</p>}
      {filings.isError && (
        <p className="error" role="alert">
          {filings.error.message}
        </p>
      )}
      {data && <FilingList items={data.items} />}
      {data && data.total > data.items.length && (
        <p className="muted">
          Showing the newest {data.items.length} of {data.total}. Narrow the window, the kind or
          the company to see the rest.
        </p>
      )}
    </>
  );
}

/** One filing per row, linked to EDGAR. Home passes a time-of-day format and its own empty text. */
export function FilingList({
  items,
  time = TIME,
  empty = "No filings in this window for these companies.",
}: {
  items: FilingItem[];
  time?: Intl.DateTimeFormat;
  empty?: string;
}) {
  if (items.length === 0) {
    return <p className="muted">{empty}</p>;
  }
  return (
    <ol className="feed">
      {items.map((f) => {
        const items8k = f.item_labels.filter((l) => !l.startsWith("9.01")); // exhibits only
        return (
          <li key={f.id} className="feed-item">
            <div className="feed-head">
              <b>{f.company}</b>
              <span className="chip">{f.form}</span>
              <span className="muted">{time.format(new Date(f.known_at))}</span>
            </div>
            <a href={f.url} target="_blank" rel="noopener noreferrer" className="feed-headline">
              {f.form_label}
              {f.report_date && !f.form.startsWith("8-K") ? ` for the period to ${dateLabel(f.report_date)}` : ""}
            </a>
            {items8k.length > 0 && <p className="feed-summary">{items8k.join(" · ")}</p>}
          </li>
        );
      })}
    </ol>
  );
}
