"use client";

import { useEffect, useState } from "react";
import { inDemo, sayDemo } from "@/lib/demo";

/** Shown on every page of the demo (lib/demo.ts), so made-up figures are never taken for real ones. */
export function DemoNotice() {
  const [demo, setDemo] = useState(false);

  useEffect(() => {
    const was = inDemo();
    // Another tab signed in to the other one: start afresh, so nothing of one is shown in the other.
    const onStorage = (e: StorageEvent) => {
      if (e.key === "access_token" && e.newValue && inDemo() !== was) window.location.reload();
    };
    window.addEventListener("storage", onStorage);
    if (!was) return () => window.removeEventListener("storage", onStorage);

    setDemo(true);
    // Other sites are real: a demo's links and buttons to them say so and stop.
    const elsewhere = (to: string) => {
      try {
        const url = new URL(to, window.location.href);
        return url.origin !== window.location.origin && !/^(blob|data|javascript):/.test(url.protocol);
      } catch {
        return false;
      }
    };
    const onClick = (e: MouseEvent) => {
      const href = (e.target as Element | null)?.closest?.("a[href]")?.getAttribute("href");
      if (href && elsewhere(href)) {
        e.preventDefault();
        e.stopPropagation();
        sayDemo();
      }
    };
    const open = window.open;
    window.open = (url, ...rest) => {
      if (url && elsewhere(String(url))) {
        sayDemo();
        return null;
      }
      return open.call(window, url, ...rest);
    };
    document.addEventListener("click", onClick, true);
    document.addEventListener("auxclick", onClick, true);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.open = open;
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("auxclick", onClick, true);
    };
  }, []);

  if (!demo) return null;
  return (
    <div
      role="status"
      className="shrink-0 border-b border-amber-500/30 bg-amber-500/10 px-4 py-1.5 text-center text-xs font-medium text-amber-800 dark:text-amber-300"
    >
      Demo: everything here is made up. Change anything you like; it starts afresh each day.
    </div>
  );
}
