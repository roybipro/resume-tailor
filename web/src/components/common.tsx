import type { ReactNode } from "react";

/** Error text announced to assistive tech as soon as it appears. */
export function ErrorAlert({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <div id={id} role="alert" className="alert alert-error">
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
