# French factors connector

Daily factor returns from the Kenneth French data library, for attribution (Phase 3).

- **Source:** `https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/`
  - `F-F_Research_Data_5_Factors_2x3_daily_CSV.zip`: Mkt-RF, SMB, HML, RMW, CMA and RF (risk-free).
  - `F-F_Momentum_Factor_daily_CSV.zip`: momentum, stored as `MOM`.
- **Auth:** none. **Rate limit:** none stated; the client sends one request every 5 seconds.
- **Terms:** free, personal and academic use, cite Fama and French. Do not redistribute the files.
- **Cadence:** the library replaces both files monthly (the files checked on 2026-11-08 were cut from
  the 202609 CRSP database and ran to 2026-09-30). Run `python -m stockpad.connectors.french` weekly.
- **Units:** the files are in percent; `factor_return.ret` is a decimal fraction (percent / 100).
- **Raw first:** each zip is stored as it arrived; the document id carries a hash of the content, so
  an unchanged file is not stored again.

## Point in time

The library does not say when a day's return was published, so `known_at` is a stand-in: the end of
the return's month plus 45 days, but never later than the moment we fetched it. This is an
assumption, not a measurement. Revisions are not versioned: if the library now says something
different from what we stored, the run prints how many values differ and keeps the stored ones.

## Known quirks

- A few lines of prose precede the header row, and a copyright line follows the data.
- The momentum column is named `Mom` in the file.
- The files are read as latin-1, which accepts any byte, so a stray non-ASCII character in the prose
  cannot stop a load.
