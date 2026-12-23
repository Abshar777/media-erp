"use client";

import Link from "next/link";
import { ChevronRight, ExternalLink, Landmark } from "lucide-react";
import { ModalShell } from "@/components/ad-reports/ModalShell";
import { fmtDate, fmtDateTime } from "@/lib/datetime";
import { type MetaAccount, metaMoney, utcOffsetLabel } from "@/hooks/useMetaAccounts";
import { MetaStatusChip } from "./MetaStatusChip";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-1.5">
      <dt className="shrink-0 text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words text-right text-sm">{children}</dd>
    </div>
  );
}

/** Everything read from Meta about one ad account. */
export function MetaAccountDetail({ account, onClose }: { account: MetaAccount | null; onClose: () => void }) {
  const a = account;
  const money = (v: number | null) => (a ? metaMoney(v, a.currency, a.currency_offset) : "—");
  return (
    <ModalShell open={!!a} onClose={onClose} title={a?.name ?? "Ad account"} icon={<Landmark className="size-4" />}>
      {a && (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-2">
            <MetaStatusChip account={a} />
            <span className="font-mono text-xs text-muted-foreground">{a.id}</span>
          </div>

          {a.disable_reason && (
            <p role="note" className="rounded-lg bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-400">
              Reason given by Meta: {a.disable_reason.label}
            </p>
          )}
          {a.gone && (
            <p role="note" className="rounded-lg bg-muted px-3 py-2 text-xs text-muted-foreground">
              Meta stopped returning this account{a.gone_since ? ` on ${fmtDate(a.gone_since)}` : ""}. It may have been
              removed from the system user. The details below are as last read.
            </p>
          )}

          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Money</h3>
            <dl className="divide-y">
              <Row label="Amount spent">{money(a.amount_spent)}</Row>
              <Row label="Spend cap">{a.spend_cap === null ? "No cap" : money(a.spend_cap)}</Row>
              {a.spend_cap !== null && (
                <Row label="Left before the cap">
                  {money(a.spend_remaining)}{a.spend_cap_used_pct !== null ? ` (${a.spend_cap_used_pct}% used)` : ""}
                </Row>
              )}
              <Row label="Bill due">{money(a.balance)}</Row>
              <Row label="Paid by">
                {[a.funding.type, a.funding.display].filter(Boolean).join(" · ") || "—"}
                {a.is_prepay === true ? " · prepaid" : ""}
              </Row>
              <Row label="Currency">{a.currency || "—"}</Row>
            </dl>
          </div>

          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Account</h3>
            <dl className="divide-y">
              <Row label="Business">{a.business.name || "—"}</Row>
              {a.end_advertiser_name && <Row label="Advertiser">{a.end_advertiser_name}</Row>}
              <Row label="Time zone">
                {a.timezone_name || "—"}{a.timezone_offset_hours_utc !== null ? ` (${utcOffsetLabel(a.timezone_offset_hours_utc)})` : ""}
              </Row>
              {a.country && <Row label="Country">{a.country}</Row>}
              {a.meta_created_time && <Row label="Created in Meta">{fmtDate(a.meta_created_time)}</Row>}
              <Row label="Last read from Meta">{a.synced_at ? fmtDateTime(a.synced_at) : "—"}</Row>
            </dl>
          </div>

          <p className="text-xs text-muted-foreground">
            Meta counts each day in the account&apos;s own time zone, and all amounts are in the account&apos;s currency.
          </p>

          <Link href={`/meta-accounts/${a.id}`}
            className="inline-flex items-center gap-1.5 self-start text-sm font-medium text-primary hover:underline">
            Campaigns, ad sets and ads <ChevronRight className="size-3.5" />
          </Link>
          {a.ads_manager_url && (
            <a href={a.ads_manager_url} target="_blank" rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 self-start text-sm font-medium text-primary hover:underline">
              Open in Ads Manager <ExternalLink className="size-3.5" />
            </a>
          )}
        </div>
      )}
    </ModalShell>
  );
}
