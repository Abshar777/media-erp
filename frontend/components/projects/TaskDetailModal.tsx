"use client";

import { useState, useRef, useEffect } from "react";
import { createPortal } from "react-dom";
import { motion, AnimatePresence } from "framer-motion";
import {
  X, Paperclip, Loader2,
  CheckCircle2, Send, Users, Calendar,
  MessageSquare, ArrowRight, UserCircle2,
  History, ClipboardCheck, Play, Pause, RotateCcw,
  UserPlus, GitBranch, Circle, AlertTriangle, BarChart2, ArrowLeftRight,
  Maximize2,
  Minimize2,
  Copy,
  Check,
  FolderKanban,
  Zap,
  UserRoundCheck,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useUpdateTask, useTaskDetail } from "@/hooks/useProjects";
import { TaskHistoryReport } from "@/components/projects/TaskHistoryReport";
import { TransferTaskModal } from "@/components/projects/TransferTaskModal";
import { VerifierPicker } from "@/components/projects/VerifierPicker";
import { RecurrenceStrip } from "@/components/projects/RecurrenceStrip";
import { ProjectPicker } from "@/components/projects/ProjectPicker";
import { useRemoveVerifier } from "@/hooks/useVerify";
import { FileUploader } from "@/components/shared/FileUploader";
import { GrowTextarea } from "@/components/shared/GrowTextarea";
import { useTeams, useTeam, useAllTeams, useAssignableUsers } from "@/hooks/useTeams";
import { useAuthStore } from "@/stores/authStore";
import { useCanApprove } from "@/hooks/useCanApprove";
import type { Task, Attachment, TaskHistoryEntry, TeamFlowStep } from "@/types/project";
import { PRIORITY_META, BOARD_COLUMNS, assigneeLabel, taskProjectList } from "@/types/project";
import { useCanManageProjects } from "@/hooks/useTaskProjects";
import { cn } from "@/lib/utils";
import { SelectField } from "@/components/ui/select-field";
import { toast } from "sonner";
import { fmtDateOnly, fmtDateTime } from "@/lib/datetime";

interface Props {
  task: Task;
  teamName?: string;
  readOnly?: boolean;
  onClose: () => void;
}

// ── History helpers ───────────────────────────────────────────────────────────

const ACTION_META: Record<string, { label: string; icon: React.ReactNode; color: string }> = {
  created:        { label: "Task Created",          icon: <Circle className="size-3.5" />,       color: "text-blue-500 bg-blue-500/10 border-blue-500/30" },
  assigned:       { label: "Assigned",               icon: <UserPlus className="size-3.5" />,     color: "text-indigo-500 bg-indigo-500/10 border-indigo-500/30" },
  started:        { label: "Work Started",           icon: <Play className="size-3.5" />,         color: "text-emerald-600 bg-emerald-500/10 border-emerald-500/30" },
  break:          { label: "Paused",                 icon: <Pause className="size-3.5" />,        color: "text-orange-500 bg-orange-500/10 border-orange-500/30" },
  pending_review: { label: "Submitted for Review",   icon: <Send className="size-3.5" />,         color: "text-purple-600 bg-purple-500/10 border-purple-500/30" },
  approved:       { label: "Approved",               icon: <CheckCircle2 className="size-3.5" />, color: "text-green-600 bg-green-500/10 border-green-500/30" },
  reedit:         { label: "Sent for Revision",      icon: <RotateCcw className="size-3.5" />,    color: "text-rose-600 bg-rose-500/10 border-rose-500/30" },
  transferred:    { label: "Transferred",             icon: <ArrowLeftRight className="size-3.5" />, color: "text-sky-600 bg-sky-500/10 border-sky-500/30" },
  routed:         { label: "Routed to Team",         icon: <GitBranch className="size-3.5" />,    color: "text-amber-600 bg-amber-500/10 border-amber-500/30" },
  received:       { label: "Received by Team",        icon: <GitBranch className="size-3.5" />,    color: "text-teal-600 bg-teal-500/10 border-teal-500/30" },
};

function fmtHistoryTime(iso: string) {
  return fmtDateTime(iso, {
    day: "numeric", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

// Deterministic accent color for a team name (stable across renders).
const TEAM_PALETTE = [
  "#6366f1", "#0ea5e9", "#f59e0b", "#10b981",
  "#ec4899", "#8b5cf6", "#ef4444", "#14b8a6",
];
function teamColor(name?: string): string {
  if (!name) return "#6b7280";
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return TEAM_PALETTE[h % TEAM_PALETTE.length];
}

const OUTCOME_META: Record<string, { label: string; color: string }> = {
  approved: { label: "approved", color: "#22c55e" },
  reedit:   { label: "reedit",   color: "#f43f5e" },
  routed:   { label: "routed",   color: "#f59e0b" },
};

function TeamChip({ name, small }: { name?: string; small?: boolean }) {
  if (!name) return null;
  const c = teamColor(name);
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border font-semibold whitespace-nowrap",
        small ? "px-1.5 py-0.5 text-[9px]" : "px-2 py-0.5 text-[10px]"
      )}
      style={{ color: c, borderColor: `${c}55`, backgroundColor: `${c}15` }}
    >
      <span className="size-1.5 rounded-full" style={{ backgroundColor: c }} />
      {name}
    </span>
  );
}

// Horizontal ribbon summarising the cross-team journey.
function TeamFlowRibbon({ flow }: { flow: TeamFlowStep[] }) {
  if (!flow || flow.length < 2) return null;
  return (
    <div className="mb-4 rounded-xl border bg-muted/20 p-3">
      <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide flex items-center gap-1 mb-2">
        <GitBranch className="size-3" /> Team Flow
      </p>
      <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
        {flow.map((s, i) => {
          const c = teamColor(s.team_name);
          const oc = s.outcome ? OUTCOME_META[s.outcome] : null;
          return (
            <div key={i} className="flex items-center gap-1.5 shrink-0">
              <div
                className="flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5"
                style={{ borderColor: `${c}55`, backgroundColor: `${c}12` }}
              >
                <span className="size-2 rounded-full shrink-0" style={{ backgroundColor: c }} />
                <span className="text-xs font-semibold" style={{ color: c }}>{s.team_name}</span>
                {oc && (
                  <span
                    className="rounded-full px-1.5 py-0.5 text-[9px] font-bold"
                    style={{ color: oc.color, backgroundColor: `${oc.color}20` }}
                  >
                    {oc.label}
                  </span>
                )}
              </div>
              {i < flow.length - 1 && (
                <ArrowRight className="size-3.5 text-muted-foreground shrink-0" />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function HistoryTimeline({
  entries,
  teamFlow,
}: {
  entries: TaskHistoryEntry[];
  teamFlow?: TeamFlowStep[];
}) {
  if (!entries.length) {
    return (
      <div className="flex flex-col items-center gap-2 py-8 text-muted-foreground/50">
        <History className="size-8" />
        <p className="text-xs">No history recorded yet</p>
      </div>
    );
  }

  const sorted = [...entries].sort(
    (a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
  );

  return (
    <div>
      {teamFlow && <TeamFlowRibbon flow={teamFlow} />}

      <div className="relative">
        {/* Vertical line */}
        <div className="absolute left-[18px] top-2 bottom-2 w-px bg-border" />

        <div className="space-y-0">
          {sorted.map((e, i) => {
            const m = ACTION_META[e.action] ?? {
              label: e.action,
              icon: <Circle className="size-3.5" />,
              color: "text-muted-foreground bg-muted border-border",
            };
            return (
              <div key={i} className="relative flex gap-3 pb-4 last:pb-0">
                {/* Icon bubble */}
                <div className={cn(
                  "relative z-10 flex size-9 shrink-0 items-center justify-center rounded-full border",
                  m.color
                )}>
                  {m.icon}
                </div>

                {/* Content */}
                <div className="flex-1 pt-1 min-w-0">
                  <div className="flex items-start justify-between gap-2 flex-wrap">
                    <span className="text-sm font-semibold leading-tight">{m.label}</span>
                    <span className="text-[10px] text-muted-foreground shrink-0 leading-tight">
                      {fmtHistoryTime(e.timestamp)}
                    </span>
                  </div>

                  {/* Actor + team */}
                  <div className="flex items-center gap-2 flex-wrap mt-0.5">
                    {e.actor_name && (
                      <p className="text-xs text-muted-foreground">
                        by <span className="font-medium text-foreground">{e.actor_name}</span>
                      </p>
                    )}
                    <TeamChip name={e.team_name} small />
                  </div>

                  {/* Status transition */}
                  {e.from_status && e.to_status && (
                    <div className="flex items-center gap-1.5 mt-1">
                      <StatusChip status={e.from_status} />
                      <ArrowRight className="size-3 text-muted-foreground shrink-0" />
                      <StatusChip status={e.to_status} />
                    </div>
                  )}

                  {/* Note (reedit reason, assignment note, etc.) */}
                  {e.note && (
                    <div className={cn(
                      "mt-1.5 rounded-md border px-2.5 py-1.5 text-xs leading-relaxed",
                      e.action === "reedit"
                        ? "border-rose-400/30 bg-rose-500/5 text-rose-700 dark:text-rose-400"
                        : "border-border bg-muted/30 text-foreground/70"
                    )}>
                      {e.action === "reedit" && (
                        <span className="flex items-center gap-1 font-semibold mb-0.5 text-rose-600 dark:text-rose-400">
                          <AlertTriangle className="size-3" /> Reason
                        </span>
                      )}
                      {e.note}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function StatusChip({ status }: { status: string }) {
  const col = BOARD_COLUMNS.find((c) => c.key === status);
  const label = col?.label ?? status;
  const color = col?.color ?? "#6366f1";
  return (
    <span
      className="rounded-full px-2 py-0.5 text-[10px] font-semibold border"
      style={{ color, borderColor: `${color}40`, backgroundColor: `${color}15` }}
    >
      {label}
    </span>
  );
}

// ── Main modal ────────────────────────────────────────────────────────────────

type ModalTab = "details" | "history";


/**
 * A long description shown in full, but not at the cost of the rest of the
 * panel. Clamped to a few lines with a toggle, rather than a fixed box the
 * reader has to scroll inside — a scroll area nested in a scrolling modal is
 * easy to miss and awkward to use.
 *
 * The toggle only appears when the text is actually cut off, measured after
 * layout rather than guessed from character count, so a short description in
 * a narrow panel still gets one and a wide one doesn't get a button that
 * does nothing.
 */
function ExpandableText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const [clipped, setClipped] = useState(false);
  const ref = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setClipped(el.scrollHeight > el.clientHeight + 1);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [text, expanded]);

  return (
    <div className="space-y-1">
      <div className="relative">
        <p
          ref={ref}
          className={cn(
            "whitespace-pre-wrap rounded-xl border bg-muted/20 p-3 text-sm leading-relaxed text-foreground/80",
            !expanded && "line-clamp-4"
          )}
        >
          {text}
        </p>
        {!expanded && clipped && (
          /* Fades the cut edge so it reads as "more below" rather than a
             sentence that simply stops. */
          <div className="pointer-events-none absolute inset-x-px bottom-px h-8 rounded-b-xl bg-gradient-to-t from-background to-transparent" />
        )}
      </div>
      {(clipped || expanded) && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex items-center gap-1 text-[11px] font-medium text-primary hover:underline"
        >
          {expanded ? <Minimize2 className="size-3" /> : <Maximize2 className="size-3" />}
          {expanded ? "Show less" : "Show full description"}
        </button>
      )}
    </div>
  );
}

export function TaskDetailModal({
  task,
  teamName: teamNameProp,
  readOnly = false,
  onClose,
}: Props) {
  const update = useUpdateTask();
  const { data: teams = [] } = useTeams();
  const { data: taskDetail, isLoading: historyLoading } = useTaskDetail(task.id);

  const teamName = teamNameProp ?? teams.find((t) => t.id === task.team_id)?.name;

  const [activeTab, setActiveTab] = useState<ModalTab>("details");
  const [showReport, setShowReport] = useState(false);
  const [title, setTitle] = useState(task.title);
  const [description, setDesc] = useState(task.description || "");
  const [attachments, setAttachments] = useState<Attachment[]>(task.attachments ?? []);
  const [descExpanded, setDescExpanded] = useState(false);
  const [descCopied, setDescCopied] = useState(false);
  const [caption, setCaption] = useState("");
  const [submissionShots, setSubmissionShots] = useState<Attachment[]>([]);
  const [showCaptionInput, setShowCaptionInput] = useState(false);
  const [dirty, setDirty] = useState(false);

  // Changing the approver is a leader/admin action (workflow.can_assign_to_others).
  // canApprove is the closest client-side mirror; the server is the real gate.
  const me = useAuthStore((s) => s.user);
  const canApprove = useCanApprove();
  // Passing only team_id is deliberate: with no approver_id/assigned_to this
  // evaluates the leader/admin branch alone, which is the rule the server uses
  // for setting an approver (can_assign_to_others). Passing the whole task
  // would also let a named approver see a picker the server would reject.
  const maySetApprover = !readOnly && canApprove({ team_id: task.team_id }) && !!task.team_id;
  const { data: taskTeam } = useTeam(maySetApprover ? (task.team_id ?? "") : "");
  const [approverId, setApproverId] = useState(task.approver_id ?? "");
  const [projectIds, setProjectIds] = useState<string[]>(() => taskProjectList(task).map((p) => p.id));
  const multiProject = useCanManageProjects();
  // A task with several projects is changed by team leaders / admins only (server rule too).
  const projectsLocked = !multiProject && taskProjectList(task).length > 1;
  const [transferOpen, setTransferOpen] = useState(false);
  // Any employee may hand off a task assigned to them; leaders/admins may move
  // anyone's. Mirrors workflow.can_transfer_own_task — the server is the gate.
  const mayTransfer =
    !readOnly && !!task.team_id &&
    (task.assigned_to === me?.id || canApprove({ team_id: task.team_id }));

  // Verifiers are chosen as people and/or whole teams; a team expands to its
  // members when the task enters review. Anyone who can assign may set them.
  const { data: allTeamsForVerify = [] } = useAllTeams();
  const { data: directory = [] } = useAssignableUsers();
  const [verifyUsers, setVerifyUsers] = useState<string[]>(task.verify_users ?? []);
  const [verifyTeams, setVerifyTeams] = useState<string[]>(task.verify_teams ?? []);
  const [verifyNote, setVerifyNote] = useState(task.verify_instructions ?? "");
  const [verifyDirty, setVerifyDirty] = useState(false);
  const verifications = task.verifications ?? [];
  const outstanding = verifications.filter((v) => v.status !== "passed").length;
  // The round of verification under way was fixed when the task went for review.
  const inReview = task.status === "pending_review";

  // Removing a verifier is an escalation, not a leader action — the leader is
  // the one blocked, so letting them clear it would let them approve alone.
  const ELEVATED = ["Super Admin", "Admin", "Coordinator"];
  const canRemoveVerifier =
    !readOnly && !!me?.role?.role_name && ELEVATED.includes(me.role.role_name);
  const [removing, setRemoving] = useState<{ user_id: string; name: string } | null>(null);
  const [removeReason, setRemoveReason] = useState("");
  const removeVerifier = useRemoveVerifier(task.id);

  async function saveVerifiers() {
    await update.mutateAsync({
      id: task.id,
      payload: {
        verify_users: verifyUsers,
        verify_teams: verifyTeams,
        verify_instructions: verifyNote.trim(),
      },
    });
    setVerifyDirty(false);
    // In review the round under way stays as it was: anyone added is asked now,
    // anyone taken off here is only left out of the next round.
    const droppedSomeone =
      (task.verify_users ?? []).some((u) => !verifyUsers.includes(u)) ||
      (task.verify_teams ?? []).some((t) => !verifyTeams.includes(t));
    toast.success(
      inReview && droppedSomeone
        ? "Saved — this applies from the next review. This review still waits on the people listed above."
        : "Verifiers saved"
    );
  }

  // Saved as soon as it's picked, like the approver — nothing else to confirm.
  async function saveProject(next: string[]) {
    const prev = projectIds;
    setProjectIds(next);
    try {
      await update.mutateAsync({ id: task.id, payload: { project_ids: next } });
      toast.success(next.length ? (next.length > 1 ? "Projects updated" : "Project updated") : "Project cleared");
    } catch {
      setProjectIds(prev);  // the server refused; don't show a state it rejected
    }
  }

  async function saveApprover(next: string) {
    const prev = approverId;
    setApproverId(next);
    try {
      await update.mutateAsync({
        id: task.id,
        payload: {
          approver_id: next,
          approver_name: taskTeam?.members.find((m) => m.user_id === next)?.name ?? "",
        },
      });
      toast.success(next ? "Approver updated" : "Approver cleared — leaders only");
    } catch {
      setApproverId(prev);   // the server refused; don't show a state it rejected
    }
  }

  const meta = PRIORITY_META[task.priority];
  const statusColor = BOARD_COLUMNS.find((c) => c.key === task.status)?.color ?? "#6366f1";
  const statusLabel = BOARD_COLUMNS.find((c) => c.key === task.status)?.label ?? task.status;
  const canSubmitForReview = ["started", "reedit"].includes(task.status);
  const assignee = assigneeLabel(task);

  // Use live-fetched history if available, fall back to task.history
  const historyEntries = taskDetail?.history ?? task.history ?? [];

  async function save() {
    await update.mutateAsync({
      id: task.id,
      payload: { title: title.trim(), description, attachments },
    });
    setDirty(false);
    toast.success("Task saved");
  }

  async function submitForReview() {
    if (!caption.trim()) return;
    await update.mutateAsync({
      id: task.id,
      payload: {
        title: title.trim(),
        description,
        attachments,
        status: "pending_review",
        caption: caption.trim(),
        submission_attachments: submissionShots,
      },
    });
    toast.success("Submitted for review");
    onClose();
  }

  const tabs: { id: ModalTab; label: string; icon: React.ReactNode; badge?: number }[] = [
    { id: "details", label: "Details",  icon: <ClipboardCheck className="size-3.5" /> },
    { id: "history", label: "History",  icon: <History className="size-3.5" />, badge: historyEntries.length || undefined },
  ];

  const modal = createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <motion.div
        initial={{ opacity: 0, scale: 0.95, y: 10 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.95, y: 10 }}
        transition={{ type: "spring", stiffness: 380, damping: 30 }}
        className="w-full max-w-xl max-h-[92vh] overflow-hidden rounded-2xl border bg-card shadow-2xl flex flex-col"
      >
        {/* ── Header ── */}
        <div className="flex items-center justify-between border-b px-5 py-4 shrink-0">
          <div className="flex items-center gap-2.5 min-w-0">
            <span
              className="shrink-0 size-2.5 rounded-full"
              style={{ backgroundColor: statusColor }}
            />
            <span className="text-xs font-semibold" style={{ color: statusColor }}>
              {statusLabel}
            </span>
            <span className="text-muted-foreground/30 text-xs">·</span>
            <span className={cn("rounded-full px-2 py-0.5 text-[10px] font-semibold shrink-0", meta.color)}>
              {meta.label}
            </span>
          </div>
          <button
            onClick={onClose}
            className="ml-4 shrink-0 rounded-md p-1 hover:bg-muted transition-colors"
          >
            <X className="size-4" />
          </button>
        </div>

        {/* ── Tab bar ── */}
        <div className="flex gap-0.5 border-b px-5 pt-2 shrink-0 bg-card">
          {tabs.map(({ id, label, icon, badge }) => (
            <button
              key={id}
              onClick={() => setActiveTab(id)}
              className={cn(
                "flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors -mb-px",
                activeTab === id
                  ? "border-primary text-primary"
                  : "border-transparent text-muted-foreground hover:text-foreground"
              )}
            >
              {icon} {label}
              {badge !== undefined && (
                <span className="flex h-4 min-w-4 px-1 items-center justify-center rounded-full bg-muted text-[10px] font-bold text-foreground">
                  {badge}
                </span>
              )}
            </button>
          ))}
        </div>

        {/* ── Scrollable body ── */}
        <div className="flex-1 overflow-y-auto">
          <AnimatePresence mode="wait" initial={false}>
            {activeTab === "details" ? (
              <motion.div
                key="details"
                initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
                transition={{ duration: 0.12 }}
                className="p-5 flex flex-col gap-5"
              >
                {/* Task title */}
                {readOnly ? (
                  <h2 className="text-lg font-bold leading-snug">{task.title}</h2>
                ) : (
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-muted-foreground">Title</label>
                    <input
                      value={title}
                      onChange={(e) => { setTitle(e.target.value); setDirty(true); }}
                      className="w-full rounded-lg border bg-background px-3 py-2 text-sm font-semibold outline-none focus:border-ring focus:ring-2 focus:ring-ring/30 transition"
                    />
                  </div>
                )}

                {/* Who & where */}
                <div className="grid grid-cols-2 gap-3">
                  <div className="rounded-xl border bg-muted/20 p-3 space-y-1.5">
                    <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide flex items-center gap-1">
                      <UserCircle2 className="size-3" /> Worked by
                    </p>
                    {assignee ? (
                      <div className="flex items-center gap-2">
                        <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground text-xs font-bold">
                          {assignee[0]?.toUpperCase()}
                        </span>
                        <span className="text-sm font-medium truncate">{assignee}</span>
                      </div>
                    ) : (
                      <p className="text-xs text-muted-foreground italic">Unassigned</p>
                    )}
                  </div>
                  <div className="rounded-xl border bg-muted/20 p-3 space-y-1.5">
                    <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide flex items-center gap-1">
                      <Users className="size-3" /> Team
                    </p>
                    <p className="text-sm font-medium truncate">{teamName || "—"}</p>
                  </div>
                </div>

                {/* Repeating series — renders nothing on an ordinary task */}
                <RecurrenceStrip task={task} />

                {/* Routed from provenance */}
                {(task.former_assigned_to_name || task.former_team_name) && (
                  <div className="rounded-xl border border-amber-400/30 bg-amber-500/5 p-3 space-y-1.5">
                    <p className="text-[10px] font-semibold text-amber-600 dark:text-amber-400 uppercase tracking-wide">
                      Routed from
                    </p>
                    <div className="flex items-center gap-2 text-sm">
                      {task.former_team_name && (
                        <span className="rounded-full bg-amber-100 dark:bg-amber-900/30 px-2.5 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-300">
                          {task.former_team_name}
                        </span>
                      )}
                      {task.former_assigned_to_name && task.former_team_name && (
                        <ArrowRight className="size-3.5 text-muted-foreground shrink-0" />
                      )}
                      {task.former_assigned_to_name && (
                        <div className="flex items-center gap-1.5">
                          <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-amber-200 dark:bg-amber-800 text-amber-800 dark:text-amber-200 text-[9px] font-bold">
                            {task.former_assigned_to_name[0]?.toUpperCase()}
                          </span>
                          <span className="text-sm font-medium">{task.former_assigned_to_name}</span>
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {/* Due date */}
                {task.due_date && (
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <Calendar className="size-3.5" />
                    Due{" "}
                    <span className="font-medium text-foreground">
                      {fmtDateOnly(task.due_date, {
                        day: "numeric", month: "long", year: "numeric",
                      })}
                    </span>
                  </div>
                )}

                {/* Description */}
                {readOnly ? (
                  task.description ? (
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between">
                        <p className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Description</p>
                        <button
                          type="button"
                          onClick={async () => {
                            try {
                              await navigator.clipboard.writeText(task.description || "");
                              setDescCopied(true);
                              setTimeout(() => setDescCopied(false), 2000);
                            } catch {
                              toast.error("Couldn't copy description");
                            }
                          }}
                          className="flex items-center gap-1 text-[11px] font-medium text-primary hover:underline"
                        >
                          {descCopied ? <Check className="size-3 text-emerald-500" /> : <Copy className="size-3" />}
                          {descCopied ? "Copied" : "Copy"}
                        </button>
                      </div>
                      <ExpandableText text={task.description} />
                    </div>
                  ) : null
                ) : (
                  <div className="space-y-1">
                    <div className="flex items-center justify-between">
                      <label className="text-xs font-medium text-muted-foreground">Description</label>
                      <div className="flex items-center gap-2.5">
                        <button
                          type="button"
                          onClick={async () => {
                            try {
                              await navigator.clipboard.writeText(description);
                              setDescCopied(true);
                              setTimeout(() => setDescCopied(false), 2000);
                            } catch {
                              toast.error("Couldn't copy description");
                            }
                          }}
                          className="flex items-center gap-1 text-[11px] font-medium text-primary hover:underline"
                        >
                          {descCopied ? <Check className="size-3 text-emerald-500" /> : <Copy className="size-3" />}
                          {descCopied ? "Copied" : "Copy"}
                        </button>
                        {/* Only offered once there is enough text to be worth it —
                            a toggle on two lines is noise. */}
                        {description.length > 120 && (
                          <button
                            type="button"
                            onClick={() => setDescExpanded((v) => !v)}
                            className="flex items-center gap-1 text-[11px] font-medium text-primary hover:underline"
                          >
                            {descExpanded ? <Minimize2 className="size-3" /> : <Maximize2 className="size-3" />}
                            {descExpanded ? "Collapse" : "Expand"}
                          </button>
                        )}
                      </div>
                    </div>
                    <textarea
                      value={description}
                      onChange={(e) => { setDesc(e.target.value); setDirty(true); }}
                      rows={descExpanded ? 14 : 3}
                      placeholder="Add more context..."
                      className="w-full resize-none rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:border-ring focus:ring-2 focus:ring-ring/30 transition"
                    />
                  </div>
                )}

                {/* Project (ad account) — optional */}
                {readOnly ? (
                  taskProjectList(task).length ? (
                    <div className="space-y-1.5">
                      <p className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">
                        {taskProjectList(task).length > 1 ? "Projects" : "Project"}
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        {taskProjectList(task).map((p) => (
                          <span key={p.id} className="inline-flex max-w-full items-center gap-1.5 rounded-lg border bg-muted/30 px-2.5 py-1.5 text-sm font-medium">
                            <FolderKanban className="size-3.5 shrink-0 text-muted-foreground" />
                            <span className="truncate">{p.name}</span>
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null
                ) : (
                  <div className="space-y-1">
                    <label htmlFor="task-detail-project" className="flex items-baseline justify-between text-xs font-medium text-muted-foreground">
                      {multiProject ? "Projects" : "Project"} <span className="text-[11px] font-normal">Optional</span>
                    </label>
                    <ProjectPicker id="task-detail-project" value={projectIds} onChange={saveProject} multiple={multiProject}
                      fallbackNames={Object.fromEntries(taskProjectList(task).map((p) => [p.id, p.name]))}
                      disabled={update.isPending || projectsLocked} />
                    {projectsLocked && (
                      <p className="text-[11px] text-muted-foreground">This task has several projects — only a team leader can change them.</p>
                    )}
                  </div>
                )}

                {/* A leader's auto-approve covers this submission: say when (or that it's held). */}
                {task.status === "pending_review" && (task.auto_approvals?.length || task.auto_approve_hold) ? (() => {
                  const next = [...(task.auto_approvals ?? [])].sort((x, y) => Date.parse(x.at) - Date.parse(y.at))[0];
                  const waiting = (task.verifications ?? []).some((v) => v.status !== "passed");
                  return (
                    <p className="flex items-center gap-1.5 rounded-lg bg-emerald-500/10 px-3 py-2 text-xs text-emerald-800 dark:text-emerald-300">
                      <Zap className="size-3.5 shrink-0 fill-current" />
                      {task.auto_approve_hold
                        ? "A team leader will approve this by hand."
                        : waiting
                          ? "Will be approved automatically once the verifiers sign off."
                          : `Will be approved automatically around ${new Date(next!.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}.`}
                    </p>
                  );
                })() : null}

                {/* Routed to an away leader: it came to their stand-in. */}
                {task.standin_for_name && (
                  <p className="flex items-center gap-1.5 rounded-lg bg-violet-500/10 px-3 py-2 text-xs text-violet-800 dark:text-violet-300">
                    <UserRoundCheck className="size-3.5 shrink-0" />
                    Sent to {task.standin_for_name} — handed to {task.assigned_to_name || "their stand-in"} while {task.standin_for_name} is away.
                  </p>
                )}

                {/* Submission note */}
                {(task.caption || (task.submission_attachments?.length ?? 0) > 0) && (
                  <div className="rounded-xl border border-purple-400/30 bg-purple-500/5 p-3 space-y-2">
                    <p className="text-[10px] font-semibold text-purple-600 dark:text-purple-400 uppercase tracking-wide flex items-center gap-1">
                      <MessageSquare className="size-3" /> Submission Note
                    </p>
                    {task.caption && <ExpandableText text={task.caption} />}
                    {(task.submission_attachments?.length ?? 0) > 0 && (
                      <div className="space-y-1.5">
                        <p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                          Screenshots
                        </p>
                        <FileUploader value={task.submission_attachments ?? []} readOnly compact />
                      </div>
                    )}
                  </div>
                )}

                {/* Reedit reason */}
                {task.reedit_reason && (
                  <div className="rounded-xl border border-rose-400/30 bg-rose-500/5 p-3 space-y-1.5">
                    <p className="text-[10px] font-semibold text-rose-600 dark:text-rose-400 uppercase tracking-wide flex items-center gap-1">
                      <RotateCcw className="size-3" /> Reedit Reason
                    </p>
                    <p className="text-sm text-foreground/80 leading-relaxed whitespace-pre-wrap">
                      {task.reedit_reason}
                    </p>
                  </div>
                )}

                {/* Approver — who may approve besides the team's leaders */}
                {maySetApprover && (
                  <div className="space-y-1.5">
                    <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide">
                      Approved By
                    </p>
                    <SelectField
                      aria-label="Approved by"
                      value={approverId}
                      // While the team loads (or if the approver left it) the value has no row:
                      // show who it is rather than "Select…".
                      placeholder={task.approver_name || "Team leaders only (default)"}
                      // Re-picking the current person must not fire a save (a native select wouldn't).
                      onValueChange={(v) => { if (v !== approverId) saveApprover(v); }}
                      disabled={update.isPending}
                      options={[
                        { value: "", label: "Team leaders only (default)" },
                        ...(taskTeam?.members ?? []).map((m) => ({
                          value: m.user_id,
                          label: m.name,
                          description: [m.role === "leader" ? "Leader" : "", m.designation].filter(Boolean).join(" · ") || undefined,
                        })),
                      ]}
                    />
                    <p className="text-[11px] text-muted-foreground">
                      Lets a chosen member approve this task. Team leaders keep
                      their approval rights either way.
                    </p>
                  </div>
                )}

                {/* Verification */}
                {!readOnly && (
                  <div className="space-y-2 rounded-xl border p-3">
                    <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide">
                      Verification
                    </p>

                    {verifications.length > 0 ? (
                      <div className="space-y-1">
                        {verifications.map((v) => (
                          <div key={v.user_id} className="flex items-center justify-between gap-2 text-xs">
                            <span className="truncate">{v.name}</span>
                            <div className="flex shrink-0 items-center gap-1.5">
                              <span className={cn(
                                "rounded-full px-2 py-0.5 text-[10px] font-medium",
                                v.status === "passed"   ? "bg-green-500/10 text-green-600" :
                                v.status === "rejected" ? "bg-rose-500/10 text-rose-600"   :
                                                          "bg-muted text-muted-foreground"
                              )}>
                                {v.status === "passed" ? "Verified"
                                  : v.status === "rejected" ? "Needs changes" : "Waiting"}
                              </span>
                              {/* Escape hatch for a verification that can never
                                  complete. Elevated roles only — the server
                                  refuses anyone else regardless. */}
                              {canRemoveVerifier && v.status !== "passed" && (
                                <button
                                  type="button"
                                  title={`Remove ${v.name} as a verifier`}
                                  onClick={() => setRemoving(v)}
                                  className="rounded p-0.5 text-muted-foreground/60 hover:bg-destructive/10 hover:text-destructive transition-colors"
                                >
                                  <X className="size-3" />
                                </button>
                              )}
                            </div>
                          </div>
                        ))}
                        {outstanding > 0 && (
                          <p className="pt-1 text-[11px] text-amber-600">
                            {outstanding} still to verify — the task can&apos;t be approved yet.
                          </p>
                        )}
                      </div>
                    ) : (
                      <p className="text-[11px] text-muted-foreground">
                        Nobody is asked yet. Whoever you pick is emailed when this task
                        goes for review.
                      </p>
                    )}

                    <div className="space-y-1.5 pt-1">
                      <label className="text-xs font-medium">Verified by</label>
                      {inReview && verifications.length > 0 && (
                        <p className="text-[11px] text-muted-foreground">
                          This review is already under way. Anyone you add here is asked now;
                          taking someone off here only applies from the next review.{" "}
                          {canRemoveVerifier
                            ? "To take someone off this review, use × next to their name."
                            : "To take someone off this review, ask an Admin or Coordinator."}
                        </p>
                      )}
                      <VerifierPicker
                        teams={allTeamsForVerify}
                        people={directory}
                        selectedTeams={verifyTeams}
                        selectedPeople={verifyUsers}
                        excludePersonId={task.assigned_to}
                        onToggleTeam={(id) => {
                          setVerifyTeams((p) => p.includes(id) ? p.filter((x) => x !== id) : [...p, id]);
                          setVerifyDirty(true);
                        }}
                        onTogglePerson={(id) => {
                          setVerifyUsers((p) => p.includes(id) ? p.filter((x) => x !== id) : [...p, id]);
                          setVerifyDirty(true);
                        }}
                      />
                    </div>

                    <div className="space-y-1.5">
                      <label className="text-xs font-medium">What should they check?</label>
                      <textarea
                        value={verifyNote}
                        onChange={(e) => { setVerifyNote(e.target.value); setVerifyDirty(true); }}
                        rows={2}
                        placeholder="e.g. check the logo version and the headline copy"
                        className="w-full resize-none rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:border-ring focus:ring-2 focus:ring-ring/30"
                      />
                    </div>

                    {verifyDirty && (
                      <Button size="sm" onClick={saveVerifiers} disabled={update.isPending}>
                        {update.isPending ? <Loader2 className="size-4 animate-spin mr-1.5" /> : null}
                        Save verifiers
                      </Button>
                    )}
                  </div>
                )}

                {/* Media & Attachments */}
                <div className="space-y-2.5">
                  <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wide flex items-center gap-1.5">
                    <Paperclip className="size-3" /> Media &amp; Attachments
                    {attachments.length > 0 && (
                      <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-semibold text-foreground normal-case">
                        {attachments.length}
                      </span>
                    )}
                  </p>
                  <FileUploader
                    value={attachments}
                    onChange={readOnly ? undefined : (a) => { setAttachments(a); setDirty(true); }}
                    readOnly={readOnly}
                    label="Add media or files"
                  />
                </div>

                {/* Caption input (submit for review flow) */}
                {!readOnly && showCaptionInput && (
                  <div className="space-y-2.5 rounded-xl border border-purple-400/30 bg-purple-500/5 p-3">
                    <GrowTextarea
                      autoFocus
                      value={caption}
                      onChange={setCaption}
                      minRows={3}
                      maxRows={8}
                      placeholder="e.g. Completed design mockups and updated the colour scheme…"
                      label={
                        <label className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-purple-600 dark:text-purple-400">
                          <MessageSquare className="size-3" /> Submission Note *
                        </label>
                      }
                      hint={
                        <p className="text-xs text-muted-foreground">
                          Briefly explain what you completed or updated. Required.
                        </p>
                      }
                    />

                    <div className="space-y-1.5">
                      <p className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-purple-600 dark:text-purple-400">
                        <Paperclip className="size-3" /> Screenshots
                        <span className="normal-case text-muted-foreground">(optional)</span>
                      </p>
                      {/* Kept apart from the task's own files so the approver
                          sees what was handed in for this round of review. */}
                      <FileUploader
                        value={submissionShots}
                        onChange={setSubmissionShots}
                        compact
                        label="Add a screenshot"
                      />
                    </div>
                  </div>
                )}
              </motion.div>
            ) : (
              <motion.div
                key="history"
                initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
                transition={{ duration: 0.12 }}
                className="p-5"
              >
                <div className="flex items-center justify-between mb-4">
                  <h3 className="text-sm font-semibold flex items-center gap-2">
                    <History className="size-4 text-muted-foreground" />
                    Task History
                  </h3>
                  <div className="flex items-center gap-2">
                    {historyLoading && (
                      <Loader2 className="size-4 animate-spin text-muted-foreground" />
                    )}
                    {historyEntries.length > 0 && !historyLoading && (
                      <button
                        onClick={() => setShowReport(true)}
                        className="flex items-center gap-1.5 rounded-lg border border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-900/20 hover:bg-indigo-100 dark:hover:bg-indigo-900/40 px-2.5 py-1.5 text-xs font-semibold text-indigo-600 dark:text-indigo-400 transition-colors"
                      >
                        <BarChart2 className="size-3.5" /> View Report
                      </button>
                    )}
                  </div>
                </div>
                <HistoryTimeline entries={historyEntries} teamFlow={taskDetail?.team_flow} />
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        {/* ── Footer (edit mode only) ── */}
        {!readOnly && activeTab === "details" && (
          <div className="border-t px-5 py-4 flex items-center justify-between gap-3 shrink-0 bg-card">
            <div>
              {showCaptionInput && (
                <button
                  onClick={() => setShowCaptionInput(false)}
                  className="text-xs text-muted-foreground hover:text-foreground transition-colors"
                >
                  ← Back
                </button>
              )}
            </div>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={onClose}>Close</Button>
              {mayTransfer && !showCaptionInput && (
                <Button
                  size="sm" variant="outline"
                  onClick={() => setTransferOpen(true)}
                  className="border-sky-300 text-sky-600 hover:bg-sky-50 dark:border-sky-800 dark:hover:bg-sky-900/30"
                >
                  <ArrowLeftRight className="size-4 mr-1.5" /> Transfer
                </Button>
              )}
              {dirty && !showCaptionInput && (
                <Button
                  size="sm" variant="outline"
                  onClick={save}
                  disabled={update.isPending || !title.trim()}
                >
                  {update.isPending ? <Loader2 className="size-4 animate-spin mr-1.5" /> : null}
                  Save
                </Button>
              )}
              {canSubmitForReview && !showCaptionInput && (
                <Button
                  size="sm"
                  onClick={() => setShowCaptionInput(true)}
                  className="bg-purple-600 hover:bg-purple-700 text-white"
                >
                  <Send className="size-4 mr-1.5" /> Submit for Review
                </Button>
              )}
              {showCaptionInput && (
                <Button
                  size="sm"
                  onClick={submitForReview}
                  disabled={!caption.trim() || update.isPending}
                  className="bg-purple-600 hover:bg-purple-700 text-white"
                >
                  {update.isPending
                    ? <Loader2 className="size-4 animate-spin mr-1.5" />
                    : <CheckCircle2 className="size-4 mr-1.5" />}
                  Confirm Submit
                </Button>
              )}
            </div>
          </div>
        )}
      </motion.div>
    </div>,
    document.body
  );

  return (
    <>
      {modal}
      {removing && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
          <div className="w-full max-w-sm rounded-2xl border bg-card shadow-2xl overflow-hidden">
            <div className="border-b px-5 py-4">
              <h2 className="text-sm font-semibold">Remove verifier</h2>
            </div>
            <div className="space-y-3 p-5">
              <p className="text-xs text-muted-foreground">
                <span className="font-medium text-foreground">{removing.name}</span> will
                no longer be asked to verify this task. If they were the last one
                outstanding, it becomes approvable straight away.
              </p>
              <div className="space-y-1.5">
                <label className="text-sm font-medium">Why? *</label>
                <textarea
                  autoFocus
                  value={removeReason}
                  onChange={(e) => setRemoveReason(e.target.value)}
                  rows={3}
                  placeholder="e.g. left the company, on long leave, added by mistake"
                  className="w-full resize-none rounded-lg border bg-background px-3 py-2 text-sm outline-none focus:border-ring focus:ring-2 focus:ring-ring/30"
                />
                <p className="text-[11px] text-muted-foreground">
                  Recorded in the task history, so the removal is visible later.
                </p>
              </div>
            </div>
            <div className="flex justify-end gap-3 border-t px-5 py-4">
              <Button variant="outline" size="sm"
                onClick={() => { setRemoving(null); setRemoveReason(""); }}>
                Cancel
              </Button>
              <Button
                size="sm"
                disabled={!removeReason.trim() || removeVerifier.isPending}
                onClick={async () => {
                  await removeVerifier.mutateAsync({
                    userId: removing.user_id, reason: removeReason.trim(),
                  });
                  setRemoving(null); setRemoveReason("");
                }}
                className="bg-destructive hover:bg-destructive/90 text-white"
              >
                {removeVerifier.isPending ? <Loader2 className="size-4 animate-spin mr-1.5" /> : null}
                Remove
              </Button>
            </div>
          </div>
        </div>
      )}

      {transferOpen && (
        <TransferTaskModal
          task={task}
          onClose={() => setTransferOpen(false)}
          onDone={onClose}
        />
      )}

      {showReport && (
        <TaskHistoryReport
          task={task}
          historyEntries={historyEntries}
          onClose={() => setShowReport(false)}
        />
      )}
    </>
  );
}
