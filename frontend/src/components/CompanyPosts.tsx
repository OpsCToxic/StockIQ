import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchPosts } from "../api/client";
import type { PostTone } from "../api/types";
import { PostCard } from "./Popping";
import { Segmented } from "./Segmented";

type Filter = "all" | PostTone;

/**
 * Every Reddit post about one company in the latest week of data, newest first, in the company
 * sheet's Buzz tab (Cameron 2026-12-21; it showed only the three top-scored). Ordered by time, not
 * score: scores are as the archive first served them, minutes after posting, and are not re-read.
 * A tone filter shows one side of the talk; tone is FinBERT's, unverified and not a forecast.
 */
export function CompanyPosts({ companyId }: { companyId: number }) {
  const [filter, setFilter] = useState<Filter>("all");
  const tone = filter === "all" ? undefined : filter;
  const posts = useInfiniteQuery({
    queryKey: ["social", "posts", companyId, filter],
    queryFn: ({ pageParam }) => fetchPosts(companyId, tone, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: (previous) => previous, // keep the list while another filter loads
  });
  const first = posts.data?.pages[0];
  const shown = posts.data?.pages.flatMap((p) => p.posts) ?? [];
  const counts = first?.tone ?? {};
  const count = (t: Filter) => (t === "all" ? (first?.total ?? 0) : (counts[t] ?? 0));
  const label = (t: Filter, word: string) => (first ? `${word} ${count(t)}` : word);

  return (
    <section className="company-posts" aria-label="Posts">
      <div className="company-posts-head">
        <h3>Posts, latest week of data</h3>
        <Segmented
          label="Tone"
          value={filter}
          onChange={setFilter}
          options={[
            ["all", label("all", "All"), "Every post, newest first"],
            ["positive", label("positive", "Positive"), "Posts FinBERT read as positive (unverified)"],
            ["negative", label("negative", "Negative"), "Posts FinBERT read as negative (unverified)"],
            ["neutral", label("neutral", "Neutral"), "Posts FinBERT read as neutral (unverified)"],
          ]}
        />
      </div>
      {posts.isPending && <p className="muted">Loading…</p>}
      {posts.isError && (
        <p className="error" role="alert">
          {posts.error.message}
        </p>
      )}
      {posts.data && shown.length === 0 && (
        <p className="muted">{filter === "all" ? "No posts in the latest week of data." : `No ${filter} posts in the latest week of data.`}</p>
      )}
      {shown.length > 0 && (
        <ul className={posts.isPlaceholderData ? "post-cards refetching" : "post-cards"}>
          {shown.map((p) => (
            <PostCard key={p.url} p={p} />
          ))}
        </ul>
      )}
      {posts.hasNextPage && (
        <button
          type="button"
          className="link company-posts-more"
          onClick={() => void posts.fetchNextPage()}
          disabled={posts.isFetchingNextPage}
        >
          {posts.isFetchingNextPage ? "Loading…" : `Show more (${shown.length} of ${count(filter)})`}
        </button>
      )}
      <p className="muted company-posts-note">
        Newest first. Scores (▲) are as Reddit showed them minutes after posting, so they are not
        a ranking. Tone is a model's reading, not checked by hand and not a forecast.
      </p>
    </section>
  );
}
