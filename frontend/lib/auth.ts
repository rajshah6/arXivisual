/**
 * Sign-in (client only): who is signed in on this browser, and the calls
 * behind it. Watching papers never needs any of this; starting a new one does
 * once the API says so.
 *
 * How it works (backend/api/auth.py is the other half):
 *
 *   1. `fetchAuthConfig()` asks the API whether sign-in is on, whether it is
 *      required, and for the Google client ID. The API's env is the only place
 *      those live — there is no NEXT_PUBLIC_ copy to rebuild for.
 *   2. components/GoogleSignIn.tsx renders Google's button, which hands the
 *      page a signed ID token.
 *   3. `signInWithGoogle()` trades it at POST /api/auth/google for our own
 *      session token, kept here in localStorage.
 *   4. lib/api.ts sends that token as `Authorization: Bearer` when starting a
 *      paper. A header, not a cookie: the API is on another site.
 *
 * The session is a convenience, not a secret worth much: all it authorizes is
 * starting a few papers a day. The API re-checks it on every request, so a
 * stale or forged copy here only earns a 401, which signs this browser out.
 */
import { useSyncExternalStore } from "react";
import { API_BASE, apiError } from "./api";

const USE_MOCK = process.env.NEXT_PUBLIC_USE_MOCK === "true";

export interface AuthConfig {
  /** Null while sign-in is not configured on the API. */
  googleClientId: string | null;
  /** True when starting a new paper needs a session. */
  signInRequired: boolean;
  /** Default new papers per account per 24 h; null = no limit. */
  dailyLimit: number | null;
}

export interface Account {
  email: string;
  unlimited: boolean;
  dailyLimit: number | null;
  used: number;
  /** Papers left right now; null = no limit. */
  remaining: number | null;
  /** Seconds until a slot frees; only set when `remaining` is 0. */
  nextAvailableIn: number | null;
}

export interface Session {
  token: string;
  email: string;
  /** Milliseconds since the epoch. A hint only: the API is the judge. */
  expiresAt: number;
}

const SIGN_IN_OFF: AuthConfig = { googleClientId: null, signInRequired: false, dailyLimit: null };

// --- the session store -------------------------------------------------------
//
// A tiny external store over localStorage, read through useSyncExternalStore
// so the server render and hydration both see "signed out" (no mismatch) and
// every mounted component switches together on sign-in, sign-out, or the same
// thing happening in another tab.

const STORAGE_KEY = "arxivisual.session";
const listeners = new Set<() => void>();
// undefined = localStorage not read yet. Cached because getSnapshot must
// return the same object until something actually changes.
let snapshot: Session | null | undefined;

function readStored(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (typeof value !== "object" || value === null) return null;
    const { token, email, expiresAt } = value as Record<string, unknown>;
    if (typeof token !== "string" || typeof email !== "string" || typeof expiresAt !== "number") {
      return null;
    }
    return expiresAt > Date.now() ? { token, email, expiresAt } : null;
  } catch {
    return null;
  }
}

function onStorage(event: StorageEvent): void {
  if (event.key !== null && event.key !== STORAGE_KEY) return;
  snapshot = readStored();
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) window.addEventListener("storage", onStorage);
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) window.removeEventListener("storage", onStorage);
  };
}

/** The session on this browser, or null. Safe to call anywhere on the client. */
export function getSession(): Session | null {
  if (snapshot === undefined) snapshot = readStored();
  return snapshot;
}

function getServerSession(): Session | null {
  return null;
}

function setSession(next: Session | null): void {
  try {
    if (next) window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Private mode / blocked storage: the session lasts for this page load.
  }
  snapshot = next;
  listeners.forEach((listener) => listener());
}

/** Reactive session: re-renders on sign-in and sign-out, in any tab. */
export function useSession(): Session | null {
  return useSyncExternalStore(subscribe, getSession, getServerSession);
}

/**
 * Forget the session. `ifToken` limits it to "the session I just used": a 401
 * that arrives after the person already signed in again in another tab must
 * not throw the new session away.
 */
export function clearSession(ifToken?: string): void {
  const current = getSession();
  if (!current || (ifToken !== undefined && current.token !== ifToken)) return;
  setSession(null);
}

export function signOut(): void {
  setSession(null);
  try {
    // Otherwise Google may sign the same account straight back in.
    window.google?.accounts.id.disableAutoSelect();
  } catch {
    // Google's script is not loaded or misbehaved; signing out here still worked.
  }
}

// --- the API calls -----------------------------------------------------------

interface AccountPayload {
  email: string;
  unlimited: boolean;
  daily_limit: number | null;
  used: number;
  remaining: number | null;
  next_available_in?: number | null;
}

function toAccount(body: AccountPayload): Account {
  return {
    email: body.email,
    unlimited: body.unlimited,
    dailyLimit: body.daily_limit,
    used: body.used,
    remaining: body.remaining,
    nextAvailableIn: body.next_available_in ?? null,
  };
}

/** The API hands out naive UTC timestamps; without a zone JS reads them as local time. */
function parseUtc(iso: string): number {
  const withZone = /(?:Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`;
  const ms = Date.parse(withZone);
  return Number.isNaN(ms) ? Date.now() + 24 * 3600 * 1000 : ms;
}

let configPromise: Promise<AuthConfig> | null = null;

/**
 * Whether sign-in is on, required, and with which Google client. Fetched once
 * per page load; a failure is not cached, so the next caller tries again.
 * An API from before sign-in existed answers 404, which means "off".
 */
export function fetchAuthConfig(): Promise<AuthConfig> {
  if (USE_MOCK) return Promise.resolve(SIGN_IN_OFF);
  if (configPromise === null) {
    configPromise = (async () => {
      // Bounded: the start screen waits on this before it shows its button.
      const res = await fetch(`${API_BASE}/api/auth/config`, { signal: AbortSignal.timeout(6000) });
      if (res.status === 404) return SIGN_IN_OFF;
      if (!res.ok) throw await apiError(res, "Could not load sign-in settings.");
      const body = await res.json();
      return {
        googleClientId:
          typeof body.google_client_id === "string" && body.google_client_id
            ? body.google_client_id
            : null,
        signInRequired: body.sign_in_required === true,
        dailyLimit: typeof body.daily_limit === "number" ? body.daily_limit : null,
      };
    })().catch((err) => {
      configPromise = null;
      throw err;
    });
  }
  return configPromise;
}

/** Trade Google's ID token for our session; stores it and returns the account. */
export async function signInWithGoogle(credential: string): Promise<Account> {
  const res = await fetch(`${API_BASE}/api/auth/google`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential }),
  });
  if (!res.ok) throw await apiError(res, "Sign-in failed.");
  const body = await res.json();
  const account = toAccount(body.account);
  setSession({ token: body.token, email: account.email, expiresAt: parseUtc(body.expires_at) });
  return account;
}

/**
 * The signed-in account and its quota, or null when there is no live session
 * (a 401 also clears the dead one). Throws ApiError for anything else, e.g.
 * 403 for a disabled account.
 */
export async function fetchAccount(): Promise<Account | null> {
  const session = getSession();
  if (!session) return null;
  const res = await fetch(`${API_BASE}/api/me`, {
    headers: { Authorization: `Bearer ${session.token}` },
  });
  if (res.status === 401) {
    clearSession(session.token);
    return null;
  }
  if (!res.ok) throw await apiError(res, "Could not load your account.");
  return toAccount(await res.json());
}

/** "about 5 hours" / "about 20 minutes" — same wording as the API's own sentences. */
export function waitPhrase(seconds: number): string {
  if (seconds >= 5400) return `about ${Math.round(seconds / 3600)} hours`;
  if (seconds >= 3600) return "about an hour";
  const minutes = Math.max(1, Math.round(seconds / 60));
  return `about ${minutes} minute${minutes === 1 ? "" : "s"}`;
}
