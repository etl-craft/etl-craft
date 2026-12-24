import * as React from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { AppLink as Link } from "@/components/navigation";
import { Fact, FactList } from "@/components/common";
import { ALERT_OUTCOME, AlertOutcome } from "@/components/alert-outcome";
import { StatusBadge, taskStatus } from "@/components/status";
import { When } from "@/components/when";
import { formatDuration } from "@/lib/format";
import { handlerLabel } from "@/lib/labels";
import { catalogPath } from "@/lib/routes";
import type { Explanation, GridCell, RunView } from "@/lib/types";

type TaskAttempt = NonNullable<Explanation["task"]>["attempts"][number];

export interface TaskPanelTab {
  id: string;
  label: string;
}

export interface TaskPanelContext {
  code: string;
  pipeline: string;
  run: RunView;
  task: string;
  handler?: string;
  action?: string;
  cell?: GridCell;
  explanation: UseQueryResult<Explanation>;
  attempt?: TaskAttempt;
  attempts: TaskAttempt[];
  failed: boolean;
  start?: string | null;
  end?: string | null;
  now: number;
  waiting: boolean;
  relatedRuns: React.ReactNode;
}

export interface HandlerPanelDesign {
  /** Primary status badge rendered in the panel heading. */
  primaryStatus: (ctx: TaskPanelContext) => { status: string; label?: string };
  /** Whether to show Started/Ended/Duration facts in the facts row. */
  showTimingFacts: boolean;
  /** Whether to show the Try selector and AttemptMetrics strip. */
  showAttempts: boolean;
  /** Whether AttemptMetrics links to SQL statement timings in the log. */
  showTimingsLink: boolean;
  /** Whether AttemptMetrics offers the reject breakdown drawer. */
  showRejects: boolean;
  /** Ordered tabs for this handler; omitted views are never rendered. */
  tabs: (ctx: TaskPanelContext) => TaskPanelTab[];
  /** Default tab when the current tab selection is not in this handler's tabs. */
  defaultTab: string;
  /** Optional custom body replacing the tabbed attempt workspace (e.g. ALERT). */
  customBody?: (ctx: TaskPanelContext) => React.ReactNode;
}

function defaultStatus(ctx: TaskPanelContext): { status: string; label?: string } {
  const summary = ctx.explanation.data?.task;
  const status = ctx.waiting
    ? "WAITING"
    : ctx.attempt?.status ?? taskStatus(summary?.status ?? ctx.cell?.status ?? null, ctx.run);
  return { status };
}

function buildTabs(
  ctx: TaskPanelContext,
  options: { sourceLabel?: string; includeItems?: boolean; detailsFirst?: boolean } = {},
): TaskPanelTab[] {
  const failure = ctx.failed && ctx.attempt ? [{ id: "failure", label: `Try ${ctx.attempt.attempt_number} failure` }] : [];
  const source = options.sourceLabel ? [{ id: "source", label: options.sourceLabel }] : [];
  const items =
    options.includeItems && ctx.cell?.items_total
      ? [{ id: "items", label: `Work items (${ctx.cell.items_total.toLocaleString("en-GB")})` }]
      : [];
  const base = options.detailsFirst
    ? [{ id: "details", label: "Details" }, { id: "logs", label: "Logs" }, ...failure, { id: "attempts", label: "Attempts" }]
    : [{ id: "logs", label: "Logs" }, ...failure, ...source, { id: "details", label: "Details" }, { id: "attempts", label: "Attempts" }, ...items];
  return base;
}

export const HANDLER_DESIGNS: Record<string, HandlerPanelDesign> = {
  SQL: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: true,
    showRejects: true,
    tabs: (ctx) => buildTabs(ctx, { sourceLabel: "SQL" }),
    defaultTab: "logs",
  },
  SQL_SCRIPT: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: true,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx, { sourceLabel: "SQL" }),
    defaultTab: "logs",
  },
  PYTHON: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx, { sourceLabel: "Script", includeItems: true }),
    defaultTab: "logs",
  },
  FILE_VALIDATION: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx, { sourceLabel: "Validation script" }),
    defaultTab: "logs",
  },
  BUSINESS_RULES: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx),
    defaultTab: "logs",
  },
  ERASURE: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx),
    defaultTab: "logs",
  },
  EVENT_WAIT: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx, { detailsFirst: true }),
    defaultTab: "details",
  },
  RUN_PIPELINE: {
    primaryStatus: defaultStatus,
    showTimingFacts: true,
    showAttempts: true,
    showTimingsLink: false,
    showRejects: false,
    tabs: (ctx) => buildTabs(ctx, { detailsFirst: true }),
    defaultTab: "details",
  },
  ALERT: {
    primaryStatus: (ctx) => {
      const alert = ctx.explanation.data?.alert;
      if (alert) return ALERT_OUTCOME[alert.outcome];
      return defaultStatus(ctx);
    },
    showTimingFacts: false,
    showAttempts: false,
    showTimingsLink: false,
    showRejects: false,
    tabs: () => [],
    defaultTab: "",
    customBody: (ctx) => (
      <AlertOutcome code={ctx.code} pipeline={ctx.pipeline} task={ctx.task} explanation={ctx.explanation} />
    ),
  },
};

const FALLBACK_DESIGN: HandlerPanelDesign = {
  primaryStatus: defaultStatus,
  showTimingFacts: true,
  showAttempts: true,
  showTimingsLink: false,
  showRejects: false,
  tabs: (ctx) => buildTabs(ctx, { sourceLabel: "SQL / script", includeItems: true }),
  defaultTab: "logs",
};

export function panelDesign(handler?: string): HandlerPanelDesign {
  return (handler && HANDLER_DESIGNS[handler]) || FALLBACK_DESIGN;
}

/** Shared task-panel template: heading, facts row, and handler-supplied body. */
export function TaskPanelTemplate({
  ctx,
  design,
  children,
}: {
  ctx: TaskPanelContext;
  design: HandlerPanelDesign;
  children: React.ReactNode;
}) {
  const badge = design.primaryStatus(ctx);
  const runId = ctx.run.pipeline_run_id;
  return (
    <div className="flex min-w-0 flex-col gap-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto [&>*:not([role=tabpanel])]:shrink-0">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="break-all text-lg font-semibold">{ctx.task}</h2>
        <StatusBadge status={badge.status} label={badge.label} />
        <span className="text-xs text-muted">Run #{runId}</span>
        {ctx.handler ? <span className="text-xs text-muted">{handlerLabel(ctx.handler)}</span> : null}
        <Link className="text-xs text-accent hover:underline" to={catalogPath(ctx.code, "tasks", `${ctx.pipeline}.${ctx.task}`, "mapping")}>
          Open in catalog
        </Link>
        {ctx.attempt && ctx.attempt.attempt_number > 1 ? <span className="text-xs">Try {ctx.attempt.attempt_number}</span> : null}
      </div>
      {ctx.relatedRuns ? (
        <FactList inline>
          <Fact inline label="Triggered runs">{ctx.relatedRuns}</Fact>
        </FactList>
      ) : null}
      {design.showTimingFacts ? (
        <FactList inline>
          {ctx.start ? <Fact inline label="Started"><When iso={ctx.start} now={!ctx.end ? Math.max(ctx.now, Date.parse(ctx.start)) : ctx.now} /></Fact> : null}
          {ctx.end ? <Fact inline label="Ended"><When iso={ctx.end} /></Fact> : null}
          {ctx.start && !ctx.attempt ? <Fact inline label="Duration">{formatDuration(ctx.start, ctx.end ?? null, ctx.now)}</Fact> : null}
        </FactList>
      ) : null}
      {children}
    </div>
  );
}
