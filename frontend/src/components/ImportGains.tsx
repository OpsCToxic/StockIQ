import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { fetchAccounts, importHoldings } from "../api/client";
import type { ImportResponse } from "../api/types";
import { signed } from "../lib/format";

/**
 * Realized gains from E*TRADE's Gains & Losses download (ADR 0028), one account at a time. The
 * figures are E*TRADE's own; the file is stored raw and a newer import of the same year takes over
 * from an older one. A file whose columns cannot be read is refused with what it has.
 */
const THIS_YEAR = new Date().getFullYear();
const YEARS = [THIS_YEAR, THIS_YEAR - 1, THIS_YEAR - 2, THIS_YEAR - 3];

export function ImportGains() {
  const queryClient = useQueryClient();
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: fetchAccounts });
  const [accountId, setAccountId] = useState<number | null>(null);
  const [taxYear, setTaxYear] = useState<number | null>(null); // null: the one year in the file
  const [content, setContent] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResponse | null>(null);
  const chosen = accountId ?? accounts.data?.[0]?.account_id ?? null;

  const run = useMutation({
    mutationFn: () =>
      importHoldings({
        format: "etrade_gains",
        content,
        account_id: chosen,
        tax_year: taxYear,
        account_name: null,
        as_of: null,
        run_pipeline: false,
      }),
    onSuccess: (r) => {
      setResult(r);
      if (r.status === "imported") void queryClient.invalidateQueries({ queryKey: ["year"] });
    },
  });

  const onFile = (file: File | undefined) => {
    setResult(null);
    setFileError(null);
    if (!file) return;
    setFileName(file.name);
    if (/\.xlsx?$/i.test(file.name)) {
      setContent("");
      setFileError("That is an Excel file. In E*TRADE, download the Gains & Losses as CSV instead.");
      return;
    }
    void file.text().then(setContent);
  };

  return (
    <section className="card import" aria-labelledby="gains-h">
      <h2 id="gains-h">Import realized gains</h2>
      <p className="lead">
        Download the Gains & Losses from E*TRADE as CSV (Portfolios › Gains & Losses, one account
        and tax year at a time), then choose the account it belongs to. Each import is that
        account's whole tax year, so importing the year again replaces it. The year card on
        Portfolio then shows what you sold at a gain or loss, as E*TRADE reports it.
      </p>
      <form
        className="import-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (content.trim() && chosen != null) run.mutate();
        }}
      >
        <div className="field-row">
          <label className="field">
            <span>Account</span>
            <select
              className="select"
              value={chosen ?? ""}
              onChange={(e) => setAccountId(Number(e.target.value))}
              disabled={!accounts.data?.length}
            >
              {accounts.data?.map((a) => (
                <option key={a.account_id} value={a.account_id}>
                  {a.name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Tax year</span>
            <select
              className="select"
              value={taxYear ?? ""}
              onChange={(e) => setTaxYear(e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">The one in the file</option>
              {YEARS.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>
              Gains & Losses CSV{fileName && <span className="muted"> · {fileName}</span>}
            </span>
            <input type="file" accept=".csv,text/csv" onChange={(e) => onFile(e.target.files?.[0])} />
          </label>
        </div>
        <p>
          <button
            type="submit"
            className="primary-action"
            disabled={run.isPending || !content.trim() || chosen == null}
          >
            {run.isPending ? "Importing…" : "Import gains"}
          </button>
        </p>
      </form>
      {accounts.isError && (
        <p className="error" role="alert">
          {accounts.error.message}
        </p>
      )}
      {fileError && (
        <p className="error" role="alert">
          {fileError}
        </p>
      )}
      {run.isError && (
        <p className="error" role="alert">
          {run.error.message}
        </p>
      )}
      {result?.status === "imported" && (
        <div className="import-result ok" role="status">
          <p>
            <b>{result.message}</b>
            {result.realized_gain != null && <> Realized {signed(result.realized_gain)}.</>}
          </p>
          <p className="muted">
            <a href="#portfolio">See your year on Portfolio ›</a>
          </p>
        </div>
      )}
      {result && result.status !== "imported" && (
        <p className="error" role="alert">
          {result.message}
        </p>
      )}
    </section>
  );
}
