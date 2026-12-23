"use client";

import { useState } from "react";
import { CheckCircle2, KeyRound, Loader2, PlugZap, RefreshCw, TriangleAlert, Unplug } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fmtDateTime } from "@/lib/datetime";
import { cn } from "@/lib/utils";
import { type MetaConnection, useConnectMeta, useDisconnectMeta, useSyncMeta } from "@/hooks/useMetaAccounts";

/**
 * The company's connection to Meta. A Super Admin pastes the Business Manager's
 * system-user token here once; everyone else only sees whether it is working.
 * The token is never shown again — only its last four characters.
 */
export function MetaConnectionCard({ conn }: { conn: MetaConnection }) {
  const [token, setToken] = useState("");
  const [replacing, setReplacing] = useState(false);
  const [confirmOff, setConfirmOff] = useState(false);
  const connect = useConnectMeta();
  const disconnect = useDisconnectMeta();
  const sync = useSyncMeta();

  const broken = conn.status === "token_invalid" || conn.status === "token_unreadable";
  const showForm = conn.can_connect && (!conn.connected || replacing || broken);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const t = token.trim();
    if (!t || connect.isPending) return;
    connect.mutate(t, { onSuccess: () => { setToken(""); setReplacing(false); } });
  };

  return (
    <section aria-label="Meta connection" className="flex flex-col gap-3 rounded-xl border bg-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <div className={cn("mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg",
            !conn.connected ? "bg-muted text-muted-foreground"
              : broken ? "bg-red-500/10 text-red-600 dark:text-red-400"
              : "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400")}>
            {!conn.connected ? <Unplug className="size-4" /> : broken ? <TriangleAlert className="size-4" /> : <CheckCircle2 className="size-4" />}
          </div>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">
              {!conn.connected ? "Meta isn't connected"
                : conn.status === "token_invalid" ? "Meta no longer accepts the token"
                : conn.status === "token_unreadable" ? "The stored token can't be read"
                : "Connected to Meta"}
            </h2>
            {conn.connected ? (
              <p className="mt-0.5 text-xs text-muted-foreground">
                {conn.identity?.name ? `${conn.identity.name} · ` : ""}token ending <span className="font-mono">{conn.token_hint}</span>
                {conn.connected_by_name ? ` · connected by ${conn.connected_by_name}` : ""}
                {conn.connected_at ? ` on ${fmtDateTime(conn.connected_at)}` : ""}
              </p>
            ) : (
              <p className="mt-0.5 text-xs text-muted-foreground">
                {conn.can_connect
                  ? "Paste the system-user token from Meta Business settings to read the ad accounts."
                  : "A Super Admin needs to connect Meta before the ad accounts can be read."}
              </p>
            )}
            {conn.connected && conn.last_sync && (
              <p className={cn("mt-0.5 text-xs", conn.last_sync.ok ? "text-muted-foreground" : "text-red-600 dark:text-red-400")}>
                {conn.last_sync.ok
                  ? `Last read ${fmtDateTime(conn.last_sync.finished_at ?? conn.last_sync.started_at)} — ${conn.last_sync.accounts ?? 0} account${conn.last_sync.accounts === 1 ? "" : "s"}. Read again every ${conn.sync_minutes} minutes.`
                  : `Last read failed ${fmtDateTime(conn.last_sync.started_at)}: ${conn.last_sync.error ?? "unknown error"}`}
              </p>
            )}
          </div>
        </div>

        {conn.connected && (
          <div className="flex flex-wrap items-center gap-2">
            {conn.can_sync && !broken && (
              <Button variant="outline" size="sm" disabled={sync.isPending || conn.syncing} onClick={() => sync.mutate()}>
                {sync.isPending || conn.syncing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
                Sync now
              </Button>
            )}
            {conn.can_connect && !showForm && (
              <Button variant="outline" size="sm" onClick={() => setReplacing(true)}>
                <KeyRound className="size-3.5" /> Replace token
              </Button>
            )}
            {conn.can_connect && (confirmOff ? (
              <>
                <Button variant="destructive" size="sm" disabled={disconnect.isPending}
                  onClick={() => disconnect.mutate(undefined, { onSettled: () => setConfirmOff(false) })}>
                  {disconnect.isPending && <Loader2 className="size-3.5 animate-spin" />} Remove the token
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmOff(false)}>Keep it</Button>
              </>
            ) : (
              <Button variant="ghost" size="sm" onClick={() => setConfirmOff(true)}>
                <Unplug className="size-3.5" /> Disconnect
              </Button>
            ))}
          </div>
        )}
      </div>

      {conn.warnings.map((w) => (
        <p key={w} role="note" className="flex items-start gap-2 rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" /> {w}
        </p>
      ))}

      {showForm && (
        <form onSubmit={submit} className="flex flex-col gap-2 border-t pt-3">
          <label htmlFor="meta-token" className="text-xs font-medium">System-user access token</label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input
              id="meta-token" type="password" autoComplete="off" spellCheck={false} value={token}
              onChange={(e) => setToken(e.target.value)} placeholder="Paste the token"
              aria-describedby="meta-token-help" className="font-mono sm:flex-1"
            />
            <Button type="submit" disabled={!token.trim() || connect.isPending}>
              {connect.isPending ? <Loader2 className="size-4 animate-spin" /> : <PlugZap className="size-4" />}
              {conn.connected ? "Replace and test" : "Connect and test"}
            </Button>
            {replacing && !broken && (
              <Button type="button" variant="ghost" onClick={() => { setReplacing(false); setToken(""); }}>Cancel</Button>
            )}
          </div>
          <p id="meta-token-help" className="text-xs text-muted-foreground">
            In Meta Business settings: Users → System users → pick the user → assign the ad accounts → Generate token
            with <span className="font-mono">ads_read</span> only. The token is tested against Meta, stored encrypted,
            and never shown again. Media ERP only reads — it cannot change an ad or a budget.
          </p>
        </form>
      )}
    </section>
  );
}
