interface Props {
  live: boolean;
}

/** Whether the feed is updating live, or falling back to its 5-minute check. */
export function LiveStatus({ live }: Props) {
  return (
    <span className={live ? "live-status on" : "live-status"} role="status">
      <span className="live-dot" aria-hidden="true" />
      <span className="muted">
        {live ? "Live: new stories appear as they arrive" : "Reconnecting; checking every 5 minutes meanwhile"}
      </span>
    </span>
  );
}
