import { CheckCircle2, CircleSlash, TriangleAlert, Unplug } from "lucide-react";
import { cn } from "@/lib/utils";
import type { MetaAccount } from "@/hooks/useMetaAccounts";

const TONE = {
  ok:        { icon: CheckCircle2,  cls: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400" },
  attention: { icon: TriangleAlert, cls: "bg-red-500/10 text-red-700 dark:text-red-400" },
  closed:    { icon: CircleSlash,   cls: "bg-muted text-muted-foreground" },
} as const;

/** The account's state in Meta's words, with an icon so it never relies on colour alone. */
export function MetaStatusChip({ account, className }: { account: Pick<MetaAccount, "status" | "gone">; className?: string }) {
  if (account.gone) {
    return (
      <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground", className)}>
        <Unplug className="size-3" /> No longer shared
      </span>
    );
  }
  const t = TONE[account.status.tone] ?? TONE.attention;
  const Icon = t.icon;
  return (
    <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium", t.cls, className)}>
      <Icon className="size-3" /> {account.status.label}
    </span>
  );
}
