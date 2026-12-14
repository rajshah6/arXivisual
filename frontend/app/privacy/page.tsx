import type { Metadata } from "next";
import { AccountStatus } from "@/components/SignInGate";
import { SiteFooter } from "@/components/SiteFooter";
import { GITHUB_URL, SiteHeader } from "@/components/SiteHeader";

/**
 * What the site keeps about a visitor, in plain words. Every sentence here is
 * a statement about the code — when one of these changes, change the page:
 *
 *   sign-in            backend/api/auth.py, db/models.py (User, JobOwner)
 *   start-time logs    backend/api/throttle.py (ip_fingerprint, request_context)
 *   analytics          instrumentation-client.ts, components/ConsentBar.tsx
 *   feedback           db/models.py (Feedback: no identity columns)
 *
 * The analytics paragraphs follow the same build variables as the tools
 * themselves, so a build without PostHog or Clarity does not claim to use them.
 */
const TITLE = "Privacy";
const DESCRIPTION =
  "What arXivisual keeps about you: nothing to read and watch, and an email address and a daily count if you sign in to start new papers.";
const UPDATED = "December 14, 2026";

const POSTHOG_ON = Boolean(process.env.NEXT_PUBLIC_POSTHOG_KEY);
const CLARITY_ON = Boolean(process.env.NEXT_PUBLIC_CLARITY_PROJECT_ID);
const TURNSTILE_ON = Boolean(process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY);

export const metadata: Metadata = {
  title: TITLE,
  description: DESCRIPTION,
  alternates: { canonical: "/privacy" },
  openGraph: {
    type: "website",
    url: "/privacy",
    siteName: "arXivisual",
    locale: "en_US",
    title: `${TITLE} · arXivisual`,
    description: DESCRIPTION,
  },
};

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mt-12">
      <h2 className="title text-[clamp(22px,2.4vw,28px)]">{title}</h2>
      <div className="mt-4 space-y-4">{children}</div>
    </section>
  );
}

export default function PrivacyPage() {
  return (
    <main className="flex min-h-dvh flex-col">
      <SiteHeader />

      <div className="flex-1">
        <div className="shell pb-8 pt-10 sm:pt-20">
          <h1 className="display text-[clamp(40px,6.4vw,84px)]">Privacy</h1>
          <div className="max-w-[62ch] text-[17px] leading-relaxed text-copy">
            <p className="mt-6">
              arXivisual needs very little about you. This page is all of it.
            </p>

            <Section title="If you only read and watch">
              <p>You don&apos;t need an account, and we don&apos;t ask who you are.</p>
              {POSTHOG_ON && (
                <p>
                  We count visits with PostHog. Unless you accept the cookie notice it sets no
                  cookies and can&apos;t recognise you from one day to the next. If you accept, a
                  first-party cookie lets it recognise a return visit.
                </p>
              )}
              {CLARITY_ON && (
                <p>
                  If you accept the notice, Microsoft Clarity also records how the site is used
                  (session replays and heatmaps). It isn&apos;t loaded at all unless you accept.
                </p>
              )}
              {!POSTHOG_ON && !CLARITY_ON && <p>This build of the site runs no analytics.</p>}
            </Section>

            <Section title="If you sign in">
              <p>
                Starting a new paper costs us money, so each person gets a few a day, and counting
                per person needs a sign-in. We use Google&apos;s. When you sign in we store:
              </p>
              <ul className="list-disc space-y-1 pl-5">
                <li>the email address on your Google account</li>
                <li>Google&apos;s ID number for that account</li>
                <li>when you last signed in</li>
                <li>which papers you started, to count the daily limit</li>
              </ul>
              <p>
                We don&apos;t keep your name or picture, we never see your password, and your
                email address is not sent to our analytics. The sign-in is remembered in this
                browser for about a month, or until you sign out.
              </p>
              <AccountStatus />
            </Section>

            <Section title="When you start a paper">
              {TURNSTILE_ON && (
                <p>
                  Cloudflare Turnstile checks that you&apos;re a person, not a script. To do that
                  it sees your IP address and details of your browser.
                </p>
              )}
              <p>
                We use your IP address to limit how many papers one connection can start. Our logs
                keep a scrambled form of it (a keyed hash, not the address) with your
                browser&apos;s user agent and language, so we can tell people from scripts.
              </p>
              <p>
                The paper&apos;s text goes to the AI models that write the animations. Nothing
                about you goes with it.
              </p>
            </Section>

            <Section title="Feedback">
              <p>
                A thumbs up or down on a video, and anything you write under “Send feedback”, is
                stored without your account or address attached.
              </p>
            </Section>

            <Section title="Who else is involved">
              <p>
                Microsoft Azure hosts the site and runs the models. Cloudflare stores and serves
                the videos. Google handles the sign-in.
              </p>
            </Section>

            <Section title="Deleting your data">
              <p>
                Signing out removes the sign-in from this browser. To have your account record
                deleted from our side, use “Send feedback” at the bottom of this page and include
                the email address you signed in with. Questions can also go to{" "}
                <a href={GITHUB_URL} target="_blank" rel="noreferrer" className="link">
                  GitHub
                </a>
                .
              </p>
            </Section>

            <p className="mt-12 text-[15px] text-quiet">Last updated {UPDATED}.</p>
          </div>
        </div>
      </div>

      <SiteFooter />
    </main>
  );
}
