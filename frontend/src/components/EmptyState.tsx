interface Props {
  title: string;
  body: string;
  action?: { href: string; label: string };
}

/** What a page shows when there is nothing to show yet, and what to do about it (ADR 0016). */
export function EmptyState({ title, body, action }: Props) {
  return (
    <section className="card empty" aria-labelledby="empty-h">
      <h2 id="empty-h">{title}</h2>
      <p className="lead">{body}</p>
      {action && (
        <a className="button-link" href={action.href}>
          {action.label}
        </a>
      )}
    </section>
  );
}
