export function DbDownBanner({ onRetry }: { onRetry?: () => void }) {
  return (
    <div className="db-down-banner" role="alert">
      <strong>Database unreachable — fail closed.</strong> No live data is
      shown until the central database answers again.
      {onRetry ? (
        <button type="button" className="btn" onClick={onRetry}>
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function DbDownPanel({ message }: { message: string }) {
  return (
    <div className="db-down-panel" role="status">
      <p>Database unavailable — this screen is fail-closed.</p>
      <p className="muted">{message}</p>
    </div>
  );
}