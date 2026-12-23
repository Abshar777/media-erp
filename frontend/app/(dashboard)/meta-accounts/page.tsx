"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { Landmark, Loader2, Lock, Search } from "lucide-react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import {
  type MetaAccount, type MetaTone, metaMoney, statusOf, useMetaAccounts, useMetaConnection, utcOffsetLabel,
} from "@/hooks/useMetaAccounts";
import { MetaConnectionCard } from "@/components/meta-accounts/MetaConnectionCard";
import { MetaAccountDetail } from "@/components/meta-accounts/MetaAccountDetail";
import { MetaStatusChip } from "@/components/meta-accounts/MetaStatusChip";

/**
 * Meta Accounts (2026-12-22) — the company's ad accounts read straight from
 * Meta: status, spend, cap, bill due, how each is paid for. Read-only. Admin
 * roles, or a role given "Meta Ad Accounts → view".
 */

type Filter = "all" | MetaTone | "gone";

function Tile({ label, value, hint, active, onClick }: {
  label: string; value: React.ReactNode; hint?: string; active?: boolean; onClick?: () => void;
}) {
  const body = (
    <>
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-xl font-bold tabular-nums tracking-tight">{value}</span>
      {hint && <span className="text-[11px] text-muted-foreground">{hint}</span>}
    </>
  );
  const cls = cn("flex flex-col gap-0.5 rounded-xl border bg-card p-3 text-left", active && "border-primary ring-1 ring-primary");
  return onClick
    ? <button type="button" aria-pressed={!!active} onClick={onClick} className={cn(cls, "transition-colors hover:bg-muted/50")}>{body}</button>
    : <div className={cls}>{body}</div>;
}

export default function MetaAccountsPage() {
  const conn = useMetaConnection();
  const denied = statusOf(conn.error) === 403;
  const list = useMetaAccounts(!denied && !conn.isLoading && !conn.error);
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [openId, setOpenId] = useState<string | null>(null);

  const all = list.data?.items ?? [];
  const summary = list.data?.summary;
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return all.filter((a) =>
      (filter === "all" ? true : filter === "gone" ? a.gone : !a.gone && a.status.tone === filter) &&
      (!needle || a.name.toLowerCase().includes(needle) || a.number.includes(needle) || a.business.name.toLowerCase().includes(needle)));
  }, [all, q, filter]);
  const open = all.find((a) => a.id === openId) ?? null;
  const toggle = (f: Filter) => setFilter((cur) => (cur === f ? "all" : f));

  return (
    <div className="flex flex-col gap-5 pb-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-bold tracking-tight">
          <Landmark className="size-5 text-primary" /> Meta Accounts
        </h1>
        <p className="mt-0.5 text-sm text-muted-foreground">
          The company&apos;s ad accounts, read straight from Meta — status, spend, cap and what is owed.
        </p>
      </div>

      {conn.isLoading ? (
        <div className="flex justify-center py-16"><Loader2 className="size-6 animate-spin text-muted-foreground" /></div>
      ) : denied ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border bg-card p-8 text-center">
          <Lock className="size-5 text-muted-foreground" />
          <p className="text-sm font-medium">You don&apos;t have access to the Meta ad accounts</p>
          <p className="text-xs text-muted-foreground">A Super Admin can give your role &quot;Meta Ad Accounts → view&quot; under Roles.</p>
        </div>
      ) : conn.error || !conn.data ? (
        <div className="rounded-xl border bg-card p-6 text-center text-sm text-muted-foreground">
          The Meta connection couldn&apos;t be loaded. Try again in a moment.
        </div>
      ) : (
        <>
          <MetaConnectionCard conn={conn.data} />

          {summary && (summary.total > 0 || summary.gone > 0) && (
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Tile label="Ad accounts" value={summary.total} hint={summary.gone ? `${summary.gone} no longer shared` : undefined}
                active={filter === "all"} onClick={() => setFilter("all")} />
              <Tile label="Active" value={summary.ok} active={filter === "ok"} onClick={() => toggle("ok")} />
              <Tile label="Need attention" value={summary.attention} hint="Disabled, overdue or under review"
                active={filter === "attention"} onClick={() => toggle("attention")} />
              <Tile label="Amount spent"
                value={summary.spent_by_currency.length
                  ? <span className="flex flex-col text-base leading-tight">
                      {summary.spent_by_currency.map((s) => <span key={s.currency}>{metaMoney(s.amount_spent, s.currency, s.currency_offset)}</span>)}
                    </span>
                  : "—"}
                hint="Lifetime, per currency — never added together" />
            </div>
          )}

          {list.isLoading ? (
            <div className="flex justify-center py-10"><Loader2 className="size-6 animate-spin text-muted-foreground" /></div>
          ) : list.error ? (
            <div className="rounded-xl border bg-card p-6 text-center text-sm text-muted-foreground">
              The ad accounts couldn&apos;t be loaded. Try again in a moment.
            </div>
          ) : all.length === 0 ? (
            <div className="rounded-xl border bg-card p-8 text-center">
              <p className="text-sm font-medium">No ad accounts yet</p>
              <p className="mt-1 text-xs text-muted-foreground">
                {conn.data.connected
                  ? "Meta returned none. Assign the ad accounts to the system user in Meta Business settings, then press Sync now."
                  : "They appear here as soon as Meta is connected."}
              </p>
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <div className="relative max-w-sm">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input aria-label="Search ad accounts" value={q} onChange={(e) => setQ(e.target.value)}
                  placeholder="Search by name, number or business" className="pl-9" />
              </div>

              {shown.length === 0 ? (
                <p className="rounded-xl border bg-card p-6 text-center text-sm text-muted-foreground">No ad account matches.</p>
              ) : (
                <>
                  {/* Table from sm up */}
                  <div className="hidden overflow-x-auto rounded-xl border bg-card sm:block">
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b text-left text-xs text-muted-foreground">
                          <th scope="col" className="px-4 py-2.5 font-medium">Account</th>
                          <th scope="col" className="px-4 py-2.5 font-medium">Status</th>
                          <th scope="col" className="px-4 py-2.5 text-right font-medium">Spent</th>
                          <th scope="col" className="px-4 py-2.5 text-right font-medium">Cap</th>
                          <th scope="col" className="px-4 py-2.5 text-right font-medium">Bill due</th>
                          <th scope="col" className="px-4 py-2.5 font-medium">Time zone</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y">
                        {shown.map((a) => <AccountRow key={a.id} a={a} onOpen={() => setOpenId(a.id)} />)}
                      </tbody>
                    </table>
                  </div>
                  {/* Cards on a phone */}
                  <ul className="flex flex-col gap-2 sm:hidden">
                    {shown.map((a) => (
                      <li key={a.id}>
                        <button type="button" onClick={() => setOpenId(a.id)}
                          className={cn("flex w-full flex-col gap-2 rounded-xl border bg-card p-3 text-left", a.gone && "opacity-70")}>
                          <span className="flex items-start justify-between gap-2">
                            <span className="min-w-0">
                              <span className="block truncate text-sm font-medium">{a.name}</span>
                              <span className="block font-mono text-[11px] text-muted-foreground">{a.number}</span>
                            </span>
                            <MetaStatusChip account={a} className="shrink-0" />
                          </span>
                          <span className="flex justify-between text-xs">
                            <span className="text-muted-foreground">Spent</span>
                            <span className="tabular-nums">{metaMoney(a.amount_spent, a.currency, a.currency_offset)}</span>
                          </span>
                          <span className="flex justify-between text-xs">
                            <span className="text-muted-foreground">Bill due</span>
                            <span className="tabular-nums">{metaMoney(a.balance, a.currency, a.currency_offset)}</span>
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
        </>
      )}

      <MetaAccountDetail account={open} onClose={() => setOpenId(null)} />
    </div>
  );
}

function AccountRow({ a, onOpen }: { a: MetaAccount; onOpen: () => void }) {
  const money = (v: number | null) => metaMoney(v, a.currency, a.currency_offset);
  return (
    <tr className={cn("transition-colors hover:bg-muted/40", a.gone && "opacity-70")}>
      <th scope="row" className="px-4 py-2.5 text-left font-normal">
        <button type="button" onClick={onOpen} className="max-w-[22rem] text-left">
          <span className="block truncate font-medium hover:underline">{a.name}</span>
          <span className="block truncate text-[11px] text-muted-foreground">
            <span className="font-mono">{a.number}</span>{a.business.name ? ` · ${a.business.name}` : ""}
          </span>
        </button>
        <Link href={`/meta-accounts/${a.id}`} aria-label={`Campaigns in ${a.name}`} className="text-xs font-medium text-primary hover:underline">Campaigns</Link>
      </th>
      <td className="px-4 py-2.5">
        <MetaStatusChip account={a} />
        {a.disable_reason && !a.gone && <span className="mt-0.5 block text-[11px] text-muted-foreground">{a.disable_reason.label}</span>}
      </td>
      <td className="px-4 py-2.5 text-right tabular-nums">{money(a.amount_spent)}</td>
      <td className="px-4 py-2.5 text-right tabular-nums">
        {a.spend_cap === null ? <span className="text-muted-foreground">No cap</span> : (
          <>
            {money(a.spend_cap)}
            {a.spend_cap_used_pct !== null && (
              <span className={cn("block text-[11px]", a.spend_cap_used_pct >= 90 ? "text-red-600 dark:text-red-400" : "text-muted-foreground")}>
                {a.spend_cap_used_pct}% used
              </span>
            )}
          </>
        )}
      </td>
      <td className="px-4 py-2.5 text-right tabular-nums">{money(a.balance)}</td>
      <td className="px-4 py-2.5 text-xs text-muted-foreground">
        {a.timezone_name || "—"}
        {a.timezone_offset_hours_utc !== null && <span className="block">{utcOffsetLabel(a.timezone_offset_hours_utc)}</span>}
      </td>
    </tr>
  );
}
