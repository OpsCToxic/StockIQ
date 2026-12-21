import { useInfiniteQuery } from "@tanstack/react-query";
import { fetchBreaking, fetchFeed } from "../api/client";
import type { Breaking, BreakingItem, Feed, FeedItem } from "../api/types";

const FEED_POLL_MS = 5 * 60_000; // the fallback while the live stream is down (ADR 0009, F)
export const FEED_PAGE = 50; // stories per request; older ones follow by cursor

export interface FeedPages {
  first: Feed | undefined; // the first page: holdings, the window, the total
  items: FeedItem[]; // every page loaded so far, newest first
  liveCount: number; // how many of `items` came from the first page (only those can be new arrivals)
  isPending: boolean;
  error: Error | null;
  hasMore: boolean;
  loadMore: () => void;
  loadingMore: boolean;
}

/**
 * The feed, newest first unless told to rank by impact, a page at a time (cursor pagination).
 * `since` is read when the first page is fetched, so the window moves forward on every refresh;
 * later pages keep the first page's window through their cursor. A live update or the poll
 * refetches the loaded pages from the first, each with a fresh cursor, so the list stays consistent.
 */
export function useFeedPages(
  key: readonly string[],
  since: () => string,
  holding?: string,
  sort: "newest" | "impact" = "newest",
  perCompany?: number, // at most this many stories per company (a "top stories" list)
): FeedPages {
  const feed = useInfiniteQuery({
    queryKey: ["feed", ...key, sort, perCompany ?? "all"],
    queryFn: ({ pageParam }) =>
      fetchFeed(pageParam ? undefined : since(), holding, sort, FEED_PAGE, pageParam, perCompany),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: FEED_POLL_MS,
    placeholderData: (previous) => previous, // keep the list on screen while a filter loads
  });
  const pages = feed.data?.pages ?? [];
  return {
    first: pages[0],
    items: pages.flatMap((p) => p.items),
    liveCount: pages[0]?.items.length ?? 0,
    isPending: feed.isPending,
    error: feed.error,
    hasMore: feed.hasNextPage,
    loadMore: () => void feed.fetchNextPage(),
    loadingMore: feed.isFetchingNextPage,
  };
}

export interface BreakingPages {
  first: Breaking | undefined;
  items: BreakingItem[];
  liveCount: number;
  isPending: boolean;
  error: Error | null;
  hasMore: boolean;
  loadMore: () => void;
  loadingMore: boolean;
}

/**
 * Explore's breaking news (ADR 0027), a page at a time, newest first, in one sector or all
 * (`sector` undefined). Same paging as the feed: `since` is read for the first page; later pages
 * keep its window through their cursor. Its key starts with "feed", so the live stream's news
 * events refetch it too.
 */
export function useBreakingPages(windowKey: string, since: () => string, sector?: string): BreakingPages {
  const feed = useInfiniteQuery({
    queryKey: ["feed", "breaking", windowKey, sector ?? "all"],
    queryFn: ({ pageParam }) =>
      fetchBreaking(pageParam ? undefined : since(), FEED_PAGE, pageParam, sector),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: FEED_POLL_MS,
    placeholderData: (previous) => previous,
  });
  const pages = feed.data?.pages ?? [];
  return {
    first: pages[0],
    items: pages.flatMap((p) => p.items),
    liveCount: pages[0]?.items.length ?? 0,
    isPending: feed.isPending,
    error: feed.error,
    hasMore: feed.hasNextPage,
    loadMore: () => void feed.fetchNextPage(),
    loadingMore: feed.isFetchingNextPage,
  };
}
