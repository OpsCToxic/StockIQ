import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { subscribeNews } from "../api/client";

/**
 * Keeps the page current: when the server says new news is ready, the feed queries are fetched
 * again at once; new prices refetch the holdings (ADR 0022), new filings the filings, new Reddit posts the social view.
 * Returns whether
 * the live stream is connected; while it is not, the pages' own 5-minute poll still runs.
 */
export function useLiveNews(): boolean {
  const client = useQueryClient();
  const [live, setLive] = useState(false);
  useEffect(
    () =>
      subscribeNews(
        () => {
          void client.invalidateQueries({ queryKey: ["feed"] });
          void client.invalidateQueries({ queryKey: ["company"] });
        },
        setLive,
        () => {
          void client.invalidateQueries({ queryKey: ["holdings"] });
          void client.invalidateQueries({ queryKey: ["market"] }); // the ticker tape's market prices
          void client.invalidateQueries({ queryKey: ["company"] }); // an open company sheet's price
        },
        () => void client.invalidateQueries({ queryKey: ["filings"] }),
        () => {
          void client.invalidateQueries({ queryKey: ["social"] });
          void client.invalidateQueries({ queryKey: ["company"] });
        },
        () => void client.invalidateQueries({ queryKey: ["upcoming"] }),
      ),
    [client],
  );
  return live;
}
