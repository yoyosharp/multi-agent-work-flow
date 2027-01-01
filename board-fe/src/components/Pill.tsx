import { statusClass } from "../format";

export function Pill({
  label,
  kind,
}: {
  label: string | null | undefined;
  kind?: string;
}) {
  const text = label === null || label === undefined || label === "" ? "—" : String(label);
  return <span className={kind ?? statusClass(text)}>{text}</span>;
}

export function CountPill({ label, count }: { label: string; count: number }) {
  return (
    <span className="pill pill-count">
      {label} <strong>{count}</strong>
    </span>
  );
}