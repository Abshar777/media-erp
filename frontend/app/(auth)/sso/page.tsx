"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { AlertCircle, ArrowRight } from "lucide-react";
import axios from "axios";
import { DEMO_BASE, LIVE_BASE, clearDemoLeftovers, inDemo } from "@/lib/demo";
import { useAuthStore } from "@/stores/authStore";
import { redirectAfterLogin } from "@/lib/redirectTo";

/**
 * Arriving from the Root portal.
 *
 * The portal signs somebody in once and sends them here with a single-use
 * token in the address. The login page has long understood `?sso=` on itself,
 * but the portal sends everybody to `/sso?token=` — every other system in the
 * estate answers there — so a launch into this one landed on nothing at all.
 *
 * There is nothing to click. Somebody who followed the link has already
 * decided to come, and a button would only be a second decision about the same
 * thing.
 */

const BLUE = "#0057b8";

function Redeem() {
  const router = useRouter();
  const params = useSearchParams();
  // `token` is what the portal sends; `sso` is what this application's own
  // login page has always accepted. Both are read so neither link breaks.
  const token = params.get("token") ?? params.get("sso");
  // From Root's demo: signed in to the demo inside the API, never to the live system (lib/demo.ts).
  const demo = params.get("demo") === "1";
  const [error, setError] = useState<string | null>(null);
  const [demoStarting, setDemoStarting] = useState(false);
  const setAuth = useAuthStore((s) => s.setAuth);

  /*
   * Redeemed once, even under React's development double-mount.
   *
   * The token is single-use: a second attempt spends nothing and is refused,
   * which would replace a working sign-in with "invalid or expired" on the
   * screen of somebody who had in fact just signed in.
   */
  const tried = useRef(false);

  useEffect(() => {
    if (tried.current) return;
    tried.current = true;

    if (!token) {
      setError(demo ? "The demo has closed. Open it again from the portal." : "This sign-in link has no token in it. Open Media ERP from the portal again.");
      return;
    }

    const wasDemo = inDemo();
    // Named here, not left to the sign-in this browser still holds: it may be the other kind.
    const signIn = async (tries: number) => {
      try {
        return await axios.post(`${demo ? DEMO_BASE : LIVE_BASE}/auth/sso-login`, { ssoToken: token }, {
          timeout: demo ? 60_000 : 30_000,
          headers: demo ? { Authorization: `Bearer ${token}` } : {},
        });
      } catch (err) {
        // The first visitor of the day waits for the demo to start.
        if (demo && tries > 0 && axios.isAxiosError(err) && err.response?.status === 503) {
          setDemoStarting(true);
          await new Promise((r) => setTimeout(r, 3000));
          return signIn(tries - 1);
        }
        throw err;
      }
    };

    void (async () => {
      try {
        const res = await signIn(20);
        const { access_token, refresh_token, user } = res.data?.data ?? res.data ?? {};
        if (!access_token) {
          setError("That sign-in could not be completed. Open Media ERP from the portal again.");
          return;
        }
        /*
         * Through the store, not straight into localStorage.
         *
         * Writing the tokens by hand looked equivalent and was not: the store
         * holds `isAuthenticated`, the dashboard layout gates every page on
         * it, and router.replace is a client-side navigation — so nothing
         * reloads and nothing rehydrates the store from localStorage. The
         * tokens were there, the flag was false, and the layout sent the
         * person straight back to /login having just signed them in.
         */
        setAuth(user, access_token, refresh_token);
        // Between the live system and the demo: a fresh page, so nothing loaded from one is shown in the other.
        if (demo || wasDemo) {
          clearDemoLeftovers();
          window.location.replace(redirectAfterLogin());
          return;
        }
        // replace, not push: the address holds a spent token, and Back should
        // not return to a page that will now refuse.
        router.replace(redirectAfterLogin());
      } catch (err) {
        // The server's own words. It knows whether the token was spent, the
        // account is unknown here, or the portal could not be reached — and
        // each of those needs something different done about it.
        const message =
          (err as { response?: { data?: { message?: string; detail?: string } } })?.response?.data
            ?.message ??
          (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ??
          "That sign-in could not be completed. Open Media ERP from the portal again.";
        setError(message);
      }
    })();
  }, [token, demo, router, setAuth]);

  if (error) {
    return (
      <div className="flex flex-col items-center gap-4 py-20 text-center">
        <AlertCircle className="h-8 w-8 text-red-500" />
        <div>
          <p className="font-medium text-white">Could not sign you in</p>
          <p className="mt-1 max-w-sm" style={{ fontSize: 13, color: "rgba(255,255,255,0.55)" }}>
            {error}
          </p>
        </div>
        <Link
          href="/login"
          className="inline-flex items-center gap-1.5 text-sm hover:underline"
          style={{ color: BLUE }}
        >
          Sign in with your email instead <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-4 py-20">
      <div
        className="h-9 w-9 animate-spin rounded-full border-[3px] border-white/20"
        style={{ borderTopColor: BLUE }}
      />
      <p style={{ fontSize: 13, color: "rgba(255,255,255,0.55)" }}>
        {demoStarting ? "Getting the demo ready…" : "Signing you in via Root ERP…"}
      </p>
    </div>
  );
}

export default function SsoPage() {
  return (
    // useSearchParams needs a boundary, or the whole route opts out of static
    // rendering at build time.
    <Suspense
      fallback={
        <div className="flex flex-col items-center gap-4 py-20">
          <div
            className="h-9 w-9 animate-spin rounded-full border-[3px] border-white/20"
            style={{ borderTopColor: BLUE }}
          />
        </div>
      }
    >
      <Redeem />
    </Suspense>
  );
}
