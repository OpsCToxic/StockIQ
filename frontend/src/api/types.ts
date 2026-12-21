import type { components } from "./schema";

// Types come from the API's OpenAPI spec (npm run gen:api), so they cannot drift from the backend.
type S = components["schemas"];

export type ExposureResponse = S["ExposureResponse"];
export type EvidenceResponse = S["EvidenceResponse"];
export type Holding = S["HoldingOut"];
export type Segment = S["SegmentOut"];
export type ExposureBar = S["ExposureBarOut"];
export type Line = S["Line"];
export type BreakdownPart = S["BreakdownOut"];
export type BreakdownItem = S["BreakdownItemOut"];
export type Flag = S["FlagOut"];
export type Herfindahl = S["HerfindahlOut"];

export type ReviewQueue = S["ReviewQueueResponse"];
export type ReviewItem = S["ReviewItemOut"];
export type EntityHit = S["EntityHit"];

export type Feed = S["FeedResponse"];
export type Breaking = S["BreakingResponse"];
export type BreakingItem = S["BreakingItemOut"];
export type SearchHit = S["SearchHit"];
export type FeedItem = S["FeedItemOut"];
export type Tone = S["ToneOut"];
export type Filings = S["FilingsResponse"];
export type FilingItem = S["FilingOut"];

export type HoldingsResponse = S["HoldingsResponse"];
export type HoldingRow = S["HoldingRowOut"];
export type HoldingAccount = S["AccountOut"];
export type AccountHolding = S["AccountHoldingOut"];
export type ImportRequest = S["ImportRequest"];
export type ImportResponse = S["ImportResponse"];
export type Unresolved = S["UnresolvedOut"];
export type ImportJob = S["JobOut"];
export type ImportStep = S["StepOut"];

export type Trending = S["TrendingResponse"];
export type TrendingItem = S["TrendingOut"];
export type TrendingWindow = "day" | "week";
export type SocialPost = S["SocialPostOut"];
export type Posts = S["PostsResponse"];
export type PostTone = "positive" | "negative" | "neutral";

export type Upcoming = S["UpcomingResponse"];
export type UpcomingEvent = S["UpcomingOut"];

export type Company = S["CompanyResponse"];
export type CompanyNews = S["NewsOut"];
export type CompanyFiling = S["CompanyFilingOut"];
export type PriceQuote = S["PriceOut"];

export type MarketTape = S["TapeResponse"];
export type Movers = S["MoversResponse"];
export type Mover = S["MoverOut"];
export type MoverWindow = "day" | "week" | "month";
export type MarketTapeItem = S["TapeItemOut"];

export type YearSummary = S["YearResponse"];
export type YearAccount = S["YearAccountOut"];
export type YearTotals = S["YearTotalsOut"];
export type Realized = S["RealizedOut"];
export type AccountChoice = S["AccountChoiceOut"];
