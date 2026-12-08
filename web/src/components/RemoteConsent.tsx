import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";

import { getLlmInfo } from "../api/client";

const KEY_PREFIX = "rt-ai-consent:";

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function hasConsent(provider: string): boolean {
  return storage()?.getItem(KEY_PREFIX + provider) === "1";
}

function ConsentDialog({
  provider,
  model,
  onAccept,
  onCancel,
}: {
  provider: string;
  model: string | null;
  onAccept: () => void;
  onCancel: () => void;
}) {
  const titleId = useId();
  const descId = useId();
  const acceptRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    acceptRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      previous?.focus?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- onCancel is stable enough per mount
  }, []);

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={descId}
      className="card consent-notice"
    >
      <h2 id={titleId}>Send text to Anthropic?</h2>
      <p id={descId}>
        This action uses a remote AI provider ({provider}
        {model ? `, model ${model}` : ""}). Your bullet text, summary and the job description will
        be sent to Anthropic to do the work. Your contact details (name, email, phone, location and
        links) are not sent. If you would rather keep everything on this computer, cancel and
        configure a local provider instead.
      </p>
      <div className="button-row">
        <button type="button" ref={acceptRef} onClick={onAccept}>
          Accept and continue
        </button>
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

/**
 * Gate for actions that send resume text to a remote model provider. Call `await ensure()`
 * before the action: it resolves true straight away for local providers or after a one-time
 * acceptance (remembered per provider), and false if the user cancels. Render `dialog`.
 */
export function useRemoteConsent(): { ensure: () => Promise<boolean>; dialog: ReactNode } {
  const [pending, setPending] = useState<{ provider: string; model: string | null } | null>(null);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  useEffect(
    () => () => {
      resolver.current?.(false);
      resolver.current = null;
    },
    [],
  );

  const ensure = useCallback(async () => {
    let info;
    try {
      info = await getLlmInfo();
    } catch {
      return true; // the action itself will surface a backend problem
    }
    if (!info.remote || hasConsent(info.provider)) return true;
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
      setPending({ provider: info.provider, model: info.model });
    });
  }, []);

  function settle(ok: boolean) {
    if (ok && pending) storage()?.setItem(KEY_PREFIX + pending.provider, "1");
    setPending(null);
    resolver.current?.(ok);
    resolver.current = null;
  }

  const dialog = pending ? (
    <ConsentDialog
      provider={pending.provider}
      model={pending.model}
      onAccept={() => settle(true)}
      onCancel={() => settle(false)}
    />
  ) : null;
  return { ensure, dialog };
}
