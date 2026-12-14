"use client";

import { useEffect, useRef, useState } from "react";

declare global {
  interface Window {
    google?: {
      accounts: {
        id: {
          initialize: (opts: {
            client_id: string;
            callback: (response: { credential?: string }) => void;
            auto_select?: boolean;
          }) => void;
          renderButton: (
            el: HTMLElement,
            opts: {
              type?: "standard" | "icon";
              theme?: "outline" | "filled_blue" | "filled_black";
              size?: "large" | "medium" | "small";
              text?: "signin_with" | "signup_with" | "continue_with" | "signin";
              shape?: "rectangular" | "pill";
              logo_alignment?: "left" | "center";
              width?: number;
            }
          ) => void;
          disableAutoSelect: () => void;
        };
      };
    };
  }
}

const SCRIPT_SRC = "https://accounts.google.com/gsi/client";
const LOAD_HINT_MS = 10_000;
// Left to itself the button fills its container — a full-width bar on a wide
// page. 300px fits "Sign in as <name>" (what returning Google users see) and
// a 390px phone with the page gutters; Google caps it at 400.
const BUTTON_WIDTH = 300;

// Google's initialize() is page-global and a second call replaces the first,
// so it runs once per client ID and its callback forwards to whichever button
// is mounted right now.
let initializedFor: string | null = null;
let deliver: ((credential: string) => void) | null = null;

/**
 * Google's own "Sign in with Google" button (Google Identity Services).
 * Clicking it opens Google's account chooser and hands `onCredential` an ID
 * token: a JWT Google signed for our client ID. The token proves nothing by
 * being here — the API verifies the signature (backend/api/auth.py); this
 * component only fetches it.
 *
 * No redirect, no client secret, no cookie of ours. The button is an iframe
 * Google renders, as its branding rules require; we choose theme and size.
 */
export function GoogleSignIn({
  clientId,
  onCredential,
}: {
  clientId: string;
  onCredential: (credential: string) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const onCredentialRef = useRef(onCredential);
  // Content blockers often block accounts.google.com; after a while say so
  // instead of leaving an empty space where the button should be.
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    onCredentialRef.current = onCredential;
  }, [onCredential]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    let cancelled = false;
    const slowTimer = setTimeout(() => setSlow(true), LOAD_HINT_MS);
    const mine = (credential: string) => onCredentialRef.current(credential);

    function render() {
      if (cancelled || !window.google || !container) return;
      clearTimeout(slowTimer);
      if (initializedFor !== clientId) {
        window.google.accounts.id.initialize({
          client_id: clientId,
          callback: (response) => {
            if (response.credential) deliver?.(response.credential);
          },
        });
        initializedFor = clientId;
      }
      deliver = mine;
      // renderButton appends; clear first so a remount never stacks two.
      container.replaceChildren();
      window.google.accounts.id.renderButton(container, {
        type: "standard",
        theme: "filled_black",
        size: "large",
        text: "signin_with",
        shape: "rectangular",
        logo_alignment: "left",
        width: BUTTON_WIDTH,
      });
    }

    function onLoad() {
      setSlow(false);
      render();
    }

    let script: HTMLScriptElement | null = null;
    if (window.google) {
      render();
    } else {
      script = document.querySelector<HTMLScriptElement>(`script[src="${SCRIPT_SRC}"]`);
      if (!script) {
        script = document.createElement("script");
        script.src = SCRIPT_SRC;
        script.async = true;
        document.head.appendChild(script);
      }
      script.addEventListener("load", onLoad);
    }

    return () => {
      cancelled = true;
      clearTimeout(slowTimer);
      script?.removeEventListener("load", onLoad);
      if (deliver === mine) deliver = null;
    };
  }, [clientId]);

  return (
    <div>
      {/* The site declares color-scheme: dark, and a cross-origin iframe with
          a different scheme gets an opaque backdrop — a white box around
          Google's button. Declaring light here keeps the iframe transparent.
          min-h reserves the button's height so nothing jumps when it lands. */}
      <div
        ref={containerRef}
        className="min-h-[44px] max-w-full"
        style={{ colorScheme: "light", width: BUTTON_WIDTH }}
      />
      {slow && (
        <p className="mt-3 max-w-[52ch] text-sm text-quiet">
          Google sign-in is taking a while to load. If you use a content
          blocker, allow accounts.google.com and reload.
        </p>
      )}
    </div>
  );
}
