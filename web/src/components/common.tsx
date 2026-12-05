import type { ReactNode, Ref } from "react";

/** Error text announced to assistive tech as soon as it appears. */
export function ErrorAlert({
  children,
  id,
  alertRef,
}: {
  children: ReactNode;
  id?: string;
  alertRef?: Ref<HTMLDivElement>;
}) {
  return (
    <div id={id} ref={alertRef} tabIndex={alertRef ? -1 : undefined} role="alert" className="alert alert-error">
      <span aria-hidden="true">✖ </span>
      {children}
    </div>
  );
}

/** Always-mounted polite live region so status changes are announced reliably. */
export function LiveStatus({ children }: { children?: ReactNode }) {
  return (
    <div role="status" className="live-status">
      {children}
    </div>
  );
}

export function formatDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function wordCount(text: string): number {
  const trimmed = text.trim();
  return trimmed ? trimmed.split(/\s+/).length : 0;
}

export const APPLICATION_STATUSES = [
  "draft",
  "applied",
  "interviewing",
  "offer",
  "rejected",
  "withdrawn",
] as const;

export const STATUS_LABELS: Record<(typeof APPLICATION_STATUSES)[number], string> = {
  draft: "Draft",
  applied: "Applied",
  interviewing: "Interviewing",
  offer: "Offer",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
};

/** `YYYY-MM-DD` for a date input from an ISO timestamp ("" if missing). */
export function toDateInput(iso: string | null | undefined): string {
  return iso ? iso.slice(0, 10) : "";
}

/** Noon UTC of a `YYYY-MM-DD` value, so the calendar day survives timezones. */
export function fromDateInput(value: string): string | null {
  return value ? `${value}T12:00:00Z` : null;
}

export function formatDay(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { timeZone: "UTC" });
}
