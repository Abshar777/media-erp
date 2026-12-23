"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import {
  Archive, CheckCircle2, ChevronLeft, ChevronRight, Clock, ImageIcon, Loader2, PauseCircle, RefreshCw, Search, TriangleAlert,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fmtDate, fmtDateTime } from "@/lib/datetime";
import { cn } from "@/lib/utils";
import {
  type MetaAccount, type MetaBucket, type MetaLevel, type MetaNode,
  metaMoney, metaWords, statusOf, useMetaLevel, useSyncMetaAccount,
} from "@/hooks/useMetaAccounts";

/**
 * Inside one Meta ad account (2026-12-23): campaigns → ad sets → ads, read-only.
 * Where you are lives in the address (?campaign=…&adset=…), so Back and a shared
 * link both work.
 */

const NOUN: Record<MetaLevel, { one: string; many: string }> = {
  campaigns: { one: "campaign", many: "campaigns" },
  adsets: { one: "ad set", many: "ad sets" },
  ads: { one: "ad", many: "ads" },
};
const BUCKET: Record<MetaBucket, { label: string; icon: React.ElementType; cls: string }> = {
  attention: { label: "Need attention", icon: TriangleAlert, cls: "bg-red-500/10 text-red-700 dark:text-red-400" },
  active:    { label: "Active",         icon: CheckCircle2,  cls: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400" },
  review:    { label: "In review",      icon: Clock,         cls: "bg-blue-500/10 text-blue-700 dark:text-blue-400" },
  paused:    { label: "Paused",         icon: PauseCircle,   cls: "bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  ended:     { label: "Ended",          icon: Archive,       cls: "bg-muted text-muted-foreground" },
};

function Chip({ n }: { n: MetaNode }) {
  const b = n.gone ? BUCKET.ended : BUCKET[n.status.bucket] ?? BUCKET.attention;
  const Icon = b.icon;
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium", b.cls)}>
      <Icon className="size-3" /> {n.gone ? "Removed in Meta" : n.status.label}
    </span>
  );
}

function Thumb({ url }: { url: string | null }) {
  const [bad, setBad] = useState(false);
  useEffect(() => setBad(false), [url]);
  return url && !bad ? (
    // Meta's own short-lived link: a plain <img>, with an icon once it stops working.
    // eslint-disable-next-line @next/next/no-img-element
    <img src={url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setBad(true)} className="size-12 shrink-0 rounded-lg border object-cover" />
  ) : (
    <span className="flex size-12 shrink-0 items-center justify-center rounded-lg border bg-muted text-muted-foreground"><ImageIcon className="size-4" /></span>
  );
}

function Budget({ n, a, level }: { n: MetaNode; a: MetaAccount; level: MetaLevel }) {
  if (n.budget === null) return <span className="text-xs text-muted-foreground">{level === "campaigns" ? "Set on ad sets" : "Set on campaign"}</span>;
  return (
    <span className="tabular-nums">
      {metaMoney(n.budget, a.currency, a.currency_offset)}
      <span className="text-xs text-muted-foreground"> {n.budget_type === "daily" ? "a day" : "in total"}</span>
    </span>
  );
}

const dates = (n: MetaNode) =>
  n.start_time || n.end_time ? `${n.start_time ? fmtDate(n.start_time) : "…"} – ${n.end_time ? fmtDate(n.end_time) : "no end date"}` : "—";

function Inside() {
  const { id } = useParams<{ id: string }>();
  const sp = useSearchParams();
  const campaign = sp.get("campaign") ?? "";
  const adset = sp.get("adset") ?? "";
  const level: MetaLevel = adset ? "ads" : campaign ? "adsets" : "campaigns";
  const parent = adset || campaign || id;
  // A new level starts with a clean search, filter and page.
  return <Level key={`${level}:${parent}`} id={id} level={level} parent={parent} />;
}

function Level({ id, level, parent }: { id: string; level: MetaLevel; parent: string }) {
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [bucket, setBucket] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => { const t = setTimeout(() => { setQ(text.trim()); setPage(1); }, 300); return () => clearTimeout(t); }, [text]);
  const { data: d, isLoading, isFetching, error } = useMetaLevel(level, parent, { q, bucket, page });
  const sync = useSyncMetaAccount(id);
  const base = `/meta-accounts/${id}`;
  const noun = NOUN[level];
  const hrefOf = (n: MetaNode) =>
    level === "campaigns" ? `${base}?campaign=${n.id}` : level === "adsets" ? `${base}?campaign=${parent}&adset=${n.id}` : null;

  if (isLoading) return <div className="flex justify-center py-16"><Loader2 className="size-6 animate-spin text-muted-foreground" /></div>;
  if (error || !d) {
    const code = statusOf(error);
    return (
      <div className="flex flex-col items-center gap-3 rounded-xl border bg-card p-8 text-center text-sm text-muted-foreground">
        {code === 403 ? "You don't have access to the Meta ad accounts." : code === 404 || code === 400 ? "This wasn't found. It may have been removed, or not read from Meta yet." : "This couldn't be loaded. Try again in a moment."}
        <Link href="/meta-accounts" className="font-medium text-primary hover:underline">Back to Meta Accounts</Link>
      </div>
    );
  }

  const a = d.account;
  const crumbs = [{ name: a.name, href: base }, ...d.trail.map((t) => ({
    name: t.name, href: t.level === "campaign" ? `${base}?campaign=${t.id}` : `${base}?campaign=${d.trail[0].id}&adset=${t.id}`,
  }))];
  const here = d.trail[d.trail.length - 1];
  const filters: [string, string, number][] = [["", "All", d.summary.total],
    ...(Object.keys(BUCKET) as MetaBucket[]).map((b): [string, string, number] => [b, BUCKET[b].label, d.summary[b]]),
    ["gone", "Removed in Meta", d.summary.gone]];
  const never = !d.sync.synced_at;

  return (
    <div className="flex flex-col gap-4 pb-6">
      <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
        <Link href="/meta-accounts" className="hover:text-foreground hover:underline">Meta Accounts</Link>
        {crumbs.slice(0, -1).map((c) => (
          <span key={c.href} className="flex min-w-0 items-center gap-1">
            <ChevronRight className="size-3 shrink-0" />
            <Link href={c.href} className="max-w-[14rem] truncate hover:text-foreground hover:underline">{c.name}</Link>
          </span>
        ))}
      </nav>

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="flex flex-wrap items-center gap-2 text-xl font-bold tracking-tight">
            <span className="min-w-0 break-words">{crumbs[crumbs.length - 1].name}</span> {here && <Chip n={here} />}
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">
            {here ? <>{here.level === "campaign" ? `Campaign · ${metaWords(here.objective)}` : `Ad set · ${metaWords(here.optimization_goal)}`} · {dates(here)}</>
              : <>Campaigns in this ad account{a.currency ? ` · ${a.currency}` : ""}</>}
          </p>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {d.sync.syncing ? "Reading from Meta now…" : never ? "Not read from Meta yet" : `Last read ${fmtDateTime(d.sync.synced_at)}`}
          </p>
        </div>
        <Button variant="outline" size="sm" disabled={sync.isPending || d.sync.syncing} onClick={() => sync.mutate()}>
          {sync.isPending || d.sync.syncing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />} Sync now
        </Button>
      </div>

      {d.sync.error && !d.sync.syncing && (
        <p role="alert" className="rounded-lg bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400">
          The last read failed: {d.sync.error}{never ? "" : " What you see is from the last good read."}
        </p>
      )}
      {d.sync.truncated.length > 0 && (
        <p role="note" className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300">
          This account is very large: not every {d.sync.truncated.map((l) => NOUN[l].one).join(", ")} was read.
        </p>
      )}
      {here && here.problems.length > 0 && (
        <p role="note" className="rounded-lg bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400">Meta says: {here.problems.join(" · ")}</p>
      )}

      {d.summary.total + d.summary.gone > 0 && (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by status">
            {filters.filter(([k, , n]) => k === "" || n > 0 || k === bucket).map(([k, label, n]) => (
              <button key={k} type="button" aria-pressed={bucket === k} onClick={() => { setBucket(k); setPage(1); }}
                className={cn("rounded-full border px-3 py-1 text-xs font-medium transition-colors", bucket === k ? "border-primary bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted")}>
                {label} <span className="tabular-nums">{n}</span>
              </button>
            ))}
          </div>
          <div className="relative max-w-sm">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input aria-label={`Search ${noun.many}`} value={text} onChange={(e) => setText(e.target.value)} placeholder={`Search ${noun.many} by name or ID`} className="pl-9" />
          </div>
        </div>
      )}

      {d.items.length === 0 ? (
        <div className="rounded-xl border bg-card p-8 text-center text-sm text-muted-foreground">
          {q || bucket ? `No ${noun.many} match.` : never ? "The campaigns appear here once Meta has been read. Press Sync now to read them." : `There are no ${noun.many} here.`}
        </div>
      ) : (
        <ul className={cn("divide-y overflow-hidden rounded-xl border bg-card transition-opacity", isFetching && !d.sync.syncing && "opacity-70")}>
          {d.items.map((n) => {
            const href = hrefOf(n);
            const kids = [n.adsets_count !== null ? `${n.adsets_count} ad set${n.adsets_count === 1 ? "" : "s"}` : "", n.ads_count !== null ? `${n.ads_count} ad${n.ads_count === 1 ? "" : "s"}` : ""].filter(Boolean).join(" · ");
            const body = (
              <>
                {level === "ads" && <Thumb url={n.thumbnail_url} />}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="min-w-0 break-words text-sm font-medium group-hover:underline">{n.name}</span> <Chip n={n} />
                  </div>
                  {level === "ads" ? (
                    (n.creative_title || n.creative_body) && <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{[n.creative_title, n.creative_body].filter(Boolean).join(" — ")}</p>
                  ) : (
                    <p className="mt-0.5 text-xs text-muted-foreground">{metaWords(level === "campaigns" ? n.objective : n.optimization_goal)} · {kids}</p>
                  )}
                  {n.problems.length > 0 && <p className="mt-0.5 text-xs text-red-700 dark:text-red-400">Meta says: {n.problems.join(" · ")}</p>}
                </div>
                {level !== "ads" && (
                  <div className="w-full text-sm sm:w-56 sm:text-right">
                    <Budget n={n} a={a} level={level} />
                    <span className="block text-xs text-muted-foreground">{dates(n)}</span>
                  </div>
                )}
                {href && <ChevronRight className="hidden size-4 shrink-0 text-muted-foreground sm:block" />}
              </>
            );
            const cls = cn("group flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 sm:flex-nowrap", n.gone && "opacity-70");
            return <li key={n.id}>{href ? <Link href={href} className={cn(cls, "transition-colors hover:bg-muted/40")}>{body}</Link> : <div className={cls}>{body}</div>}</li>;
          })}
        </ul>
      )}

      {d.pages > 1 && (
        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <span>{d.total} {noun.many} · page {d.page} of {d.pages}</span>
          <span className="flex gap-1">
            <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft className="size-4" /></Button>
            <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={page >= d.pages} onClick={() => setPage(page + 1)}><ChevronRight className="size-4" /></Button>
          </span>
        </div>
      )}
    </div>
  );
}

export default function MetaAccountPage() {
  return <Suspense><Inside /></Suspense>;
}
