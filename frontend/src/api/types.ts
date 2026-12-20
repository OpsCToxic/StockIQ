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
export type FeedItem = S["FeedItemOut"];
export type Tone = S["ToneOut"];
export type Filings = S["FilingsResponse"];
export type FilingItem = S["FilingOut"];

export type HoldingsResponse = S["HoldingsResponse"];
export type HoldingRow = S["HoldingRowOut"];
export type ImportRequest = S["ImportRequest"];
export type ImportResponse = S["ImportResponse"];
export type Unresolved = S["UnresolvedOut"];
export type ImportJob = S["JobOut"];
export type ImportStep = S["StepOut"];

export type Social = S["SocialResponse"];
export type SocialCompany = S["SocialCompanyOut"];
export type SocialChip = S["SocialChipOut"];
export type SocialPost = S["SocialPostOut"];
