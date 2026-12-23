"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import api from "@/lib/axios";

/**
 * Meta ad accounts (backend: /api/v1/meta) — the company's read-only connection
 * to Meta and the ad accounts it can see. The token is write-only: it is sent
 * once on connect and no response ever carries it back.
 */

export type MetaTone = "ok" | "attention" | "closed";

export interface MetaConnection {
  connected: boolean;
  status: "not_connected" | "connected" | "token_invalid" | "token_unreadable";
  token_hint: string | null;            // last four characters only
  identity: { name: string; scopes: string[] } | null;
  warnings: string[];
  connected_by_name: string | null;
  connected_at: string | null;
  last_sync: {
    trigger: "connect" | "manual" | "schedule";
    started_at: string | null;
    finished_at: string | null;
    ok: boolean;
    accounts: number | null;
    error: string | null;
    error_kind: string | null;
  } | null;
  syncing: boolean;
  sync_minutes: number;
  graph_version: string;
  can_connect: boolean;                 // Super Admin
  can_sync: boolean;
}

export interface MetaAccount {
  id: string;                           // "act_1234567890"
  number: string;                       // "1234567890"
  name: string;
  status: { code: number | null; key: string; label: string; tone: MetaTone };
  disable_reason: { code: number; key: string; label: string } | null;
  currency: string;
  currency_offset: number;              // minor units per unit: 100, or 1 for yen and the like
  timezone_name: string;
  timezone_offset_hours_utc: number | null;
  amount_spent: number | null;          // all money: whole minor units of `currency`
  spend_cap: number | null;             // null = no cap
  spend_remaining: number | null;
  spend_cap_used_pct: number | null;
  balance: number | null;
  min_daily_budget: number | null;
  business: { id: string; name: string };
  funding: { type: string | null; display: string };
  is_prepay: boolean | null;
  country: string;
  end_advertiser_name: string;
  meta_created_time: string;
  first_seen_at: string | null;
  synced_at: string | null;
  gone: boolean;                        // Meta no longer returns it
  gone_since: string | null;
  ads_manager_url: string;
}

export interface MetaAccountList {
  items: MetaAccount[];
  summary: {
    total: number;
    ok: number;
    attention: number;
    closed: number;
    gone: number;
    spent_by_currency: { currency: string; currency_offset: number; amount_spent: number; accounts: number }[];
  };
}

type ApiError = { response?: { status?: number; data?: { message?: string } } };
const messageOf = (e: unknown, fallback: string) => (e as ApiError)?.response?.data?.message || fallback;
export const statusOf = (e: unknown) => (e as ApiError)?.response?.status;

export function useMetaConnection(enabled = true) {
  return useQuery<MetaConnection>({
    queryKey: ["meta", "connection"],
    queryFn: async () => (await api.get("/meta/connection")).data.data,
    enabled,
    staleTime: 30_000,
    retry: (count, e) => statusOf(e) !== 403 && count < 2,
  });
}

export function useMetaAccounts(enabled = true) {
  return useQuery<MetaAccountList>({
    queryKey: ["meta", "accounts"],
    queryFn: async () => (await api.get("/meta/accounts")).data.data,
    enabled,
    staleTime: 60_000,
    retry: (count, e) => statusOf(e) !== 403 && count < 2,
  });
}

function useMetaMutation<T>(fn: (arg: T) => Promise<{ message?: string }>, done: string, failed: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: async (res) => {
      toast.success(res.message || done);
      await qc.invalidateQueries({ queryKey: ["meta"] });
    },
    onError: async (e) => {
      toast.error(messageOf(e, failed));
      await qc.invalidateQueries({ queryKey: ["meta", "connection"] });
    },
  });
}

export const useConnectMeta = () =>
  useMetaMutation<string>(async (token) => (await api.put("/meta/connection", { token })).data,
    "Connected to Meta", "Couldn't connect to Meta");

export const useDisconnectMeta = () =>
  useMetaMutation<void>(async () => (await api.delete("/meta/connection")).data,
    "Meta disconnected", "Couldn't disconnect Meta");

export const useSyncMeta = () =>
  useMetaMutation<void>(async () => (await api.post("/meta/sync")).data,
    "Accounts read from Meta", "Couldn't read the accounts from Meta");

/** 1620032 minor units of INR → "₹16,200.32". "—" when Meta gave nothing. */
export function metaMoney(minor: number | null | undefined, currency: string, offset = 100): string {
  if (minor === null || minor === undefined) return "—";
  const digits = offset === 1 ? 0 : 2;
  const value = minor / (offset || 100);
  try {
    return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en", {
      style: "currency", currency: currency || "USD", minimumFractionDigits: digits, maximumFractionDigits: digits,
    }).format(value);
  } catch {
    return `${value.toFixed(digits)} ${currency}`.trim();
  }
}

/** "UTC+5:30" from 5.5. */
export function utcOffsetLabel(hours: number | null | undefined): string {
  if (hours === null || hours === undefined) return "";
  const sign = hours < 0 ? "-" : "+";
  const abs = Math.abs(hours);
  const h = Math.floor(abs);
  const m = Math.round((abs - h) * 60);
  return `UTC${sign}${h}${m ? `:${String(m).padStart(2, "0")}` : ""}`;
}
