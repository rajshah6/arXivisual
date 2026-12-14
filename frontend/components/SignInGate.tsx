"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { GoogleSignIn } from "@/components/GoogleSignIn";
import { track } from "@/lib/analytics";
import {
  fetchAccount,
  fetchAuthConfig,
  signInWithGoogle,
  signOut,
  useSession,
  waitPhrase,
  type Account,
  type AuthConfig,
  type Session,
} from "@/lib/auth";

/** API errors arrive as "[403] sentence"; people only need the sentence. */
function sentence(err: unknown, fallback: string): string {
  const message = err instanceof Error ? err.message : "";
  return message.replace(/^\[\d+\]\s*/, "") || fallback;
}

export interface StartAccess {
  /** Still asking the API whether sign-in is on; show nothing decisive yet. */
  checking: boolean;
  /** Starting a paper needs a session, by config or because the API just said so. */
  mustSignIn: boolean;
  config: AuthConfig | null;
  session: Session | null;
  /** The signed-in account's quota; null until loaded (or when signed out). */
  account: Account | null;
  /** Why this account cannot start papers at all (e.g. it was disabled). */
  accountError: string | null;
}

/**
 * Everything the start screen needs to decide between "sign in first", "go
 * ahead" and "you are out of papers for today".
 *
 * `prompted` is the reactive half: the API answered a start with 401 (the
 * session died, or the config call failed and we guessed "open"), so ask for
 * sign-in whatever the config said. A failed config call is treated as
 * "sign-in off" on purpose — the page keeps working as it always did, and a
 * 401 corrects the guess.
 */
export function useStartAccess(prompted: boolean): StartAccess {
  const session = useSession();
  const token = session?.token ?? null;
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [configFailed, setConfigFailed] = useState(false);
  // Tagged with the token it was fetched for, so a previous session's quota
  // is never shown for the next one.
  const [loaded, setLoaded] = useState<{
    token: string;
    account: Account | null;
    error: string | null;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchAuthConfig().then(
      (value) => {
        if (!cancelled) setConfig(value);
      },
      () => {
        if (!cancelled) setConfigFailed(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    fetchAccount().then(
      (account) => {
        if (!cancelled) setLoaded({ token, account, error: null });
      },
      (err) => {
        if (!cancelled) {
          setLoaded({ token, account: null, error: sentence(err, "Could not load your account.") });
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [token]);

  const current = loaded !== null && loaded.token === token ? loaded : null;
  return {
    checking: config === null && !configFailed,
    mustSignIn: (config?.signInRequired ?? false) || prompted,
    config,
    session,
    account: current?.account ?? null,
    accountError: current?.error ?? null,
  };
}

/**
 * Shown in place of the Start button while starting a paper needs a session
 * and there is none: one sentence on why, Google's button, one sentence on
 * what we keep.
 */
export function SignInPrompt({
  arxivId,
  clientId,
  dailyLimit,
  expired,
}: {
  arxivId: string;
  /** Null when the API requires sign-in but cannot offer it right now. */
  clientId: string | null;
  dailyLimit: number | null;
  /** The person had a session and the API no longer accepts it. */
  expired: boolean;
}) {
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);

  // How many people meet the sign-in wall (and, against `sign_in`, how many
  // get past it). No identity in any of these events.
  useEffect(() => {
    track("sign_in_prompt", { arxiv_id: arxivId });
  }, [arxivId]);

  const onCredential = useCallback(
    async (credential: string) => {
      setWorking(true);
      setError(null);
      try {
        await signInWithGoogle(credential);
        // The session store now holds a session; the start screen re-renders
        // without this prompt.
        track("sign_in", { arxiv_id: arxivId });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        track("sign_in_failed", { arxiv_id: arxivId, reason: message.slice(0, 200) });
        setError(sentence(err, "Sign-in didn’t work. Try again in a moment."));
      } finally {
        setWorking(false);
      }
    },
    [arxivId],
  );

  if (!clientId) {
    return (
      <p role="alert" className="max-w-[54ch] text-[15px] leading-relaxed text-copy">
        Starting a new paper needs you to sign in, and sign-in isn&apos;t available right now. Try
        again in a little while.
      </p>
    );
  }

  return (
    <div>
      <p className="max-w-[54ch] text-[15px] leading-relaxed text-copy">
        {expired ? "Your sign-in has expired. " : null}
        Sign in to start it.{" "}
        {dailyLimit
          ? `Each account can start ${dailyLimit} new ${dailyLimit === 1 ? "paper" : "papers"} a day; `
          : "New papers are limited per account; "}
        watching is open to everyone.
      </p>
      <div className="mt-4" aria-busy={working}>
        <GoogleSignIn clientId={clientId} onCredential={onCredential} />
      </div>
      {working && (
        <p role="status" className="mt-3 text-sm text-quiet">
          Signing you in
        </p>
      )}
      {error && (
        <p role="alert" className="mt-3 max-w-[54ch] text-sm text-red">
          {error}
        </p>
      )}
      <p className="mt-3 max-w-[54ch] text-sm leading-relaxed text-quiet">
        We keep your Google email and account ID to count that limit, and nothing else from
        Google.{" "}
        <Link href="/privacy" prefetch={false} className="link">
          Privacy
        </Link>
      </p>
    </div>
  );
}

/**
 * Who is signed in, what they have left, and the way out. Also says so plainly
 * when the day's papers are used up, with the wait — the Start button next to
 * it is disabled by the caller.
 */
export function AccountLine({
  session,
  account,
  accountError,
}: {
  session: Session;
  account: Account | null;
  accountError: string | null;
}) {
  const limit = account?.dailyLimit ?? null;
  const remaining = account?.remaining ?? null;
  const papers = limit === 1 ? "paper" : "papers";
  return (
    <div className="mt-5 max-w-[64ch] text-sm leading-relaxed text-quiet">
      {accountError ? (
        <p role="alert" className="text-red">
          {accountError}
        </p>
      ) : account && limit !== null && remaining === 0 ? (
        <p role="status" className="text-ink">
          You&apos;ve started your {limit} new {papers} for the last 24 hours.
          {account.nextAvailableIn
            ? ` The next one opens up in ${waitPhrase(account.nextAvailableIn)}.`
            : null}
        </p>
      ) : null}
      <p className={accountError || remaining === 0 ? "mt-2" : undefined}>
        Signed in as{" "}
        {/* data-clarity-mask: session replays (only with consent) never show the address. */}
        <span data-clarity-mask="true" className="break-all text-ink">
          {session.email}
        </span>
        .
        {account && limit !== null && remaining !== null && remaining > 0
          ? ` ${remaining} of ${limit} new ${papers} left today.`
          : null}{" "}
        <button type="button" onClick={signOut} className="link cursor-pointer">
          Sign out
        </button>
      </p>
    </div>
  );
}

/**
 * The privacy page's "your account" line: who is signed in on this browser
 * and the way out, or that nobody is. Renders "not signed in" on the server
 * and through hydration (the session lives in localStorage).
 */
export function AccountStatus() {
  const session = useSession();
  if (!session) {
    return <p className="text-quiet">You&apos;re not signed in on this browser.</p>;
  }
  return (
    <p>
      You&apos;re signed in as{" "}
      <span data-clarity-mask="true" className="break-all text-white">
        {session.email}
      </span>
      .{" "}
      <button type="button" onClick={signOut} className="link cursor-pointer">
        Sign out
      </button>
    </p>
  );
}
