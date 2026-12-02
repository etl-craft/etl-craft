import { createColumnHelper } from "@tanstack/react-table";
import { useQuery } from "@tanstack/react-query";
import * as React from "react";
import { ActionButton } from "@/components/action-button";
import { EmptyState, Loading, Notice, SelectField } from "@/components/common";
import { DataTable } from "@/components/data-table";
import { StatusBadge } from "@/components/status";
import { When } from "@/components/when";
import { formatDuration } from "@/lib/format";
import { getJson, project } from "@/lib/api";
import type { ItemRecord, Items as ItemsView } from "@/lib/types";

const columns = createColumnHelper<ItemRecord>();
const result = (r: { message?: string }) => r.message ?? "Request recorded.";

export const itemPath = (pipeline: string, runId: string, task: string) => `/pipelines/${encodeURIComponent(pipeline)}/runs/${runId}/tasks/${encodeURIComponent(task)}/items`;
export function useItems(code: string, pipeline: string, runId: string, task: string) {
  return useQuery({ queryKey: ["items", code, pipeline, runId, task], queryFn: () => getJson<ItemsView>(project(code) + itemPath(pipeline, runId, task)), refetchInterval: 10_000 });
}

function ItemActions({ code, pipeline, runId, task, item }: { code: string; pipeline: string; runId: string; task: string; item: ItemRecord }) {
  const items = useItems(code, pipeline, runId, task);
  const [status, setStatus] = React.useState("SUCCESS");
  const base = itemPath(pipeline, runId, task);
  const scope = `task ${task} in run ${runId}`;
  const reason = (action: string, key: string) => {
    const answer = items.data?.availability.find(a => a.action === action && a.item_key === key);
    return answer?.available ? undefined : answer?.reason ?? "Item availability is unavailable.";
  };
  const act = (action: "RERUN" | "CANCEL" | "MARK", effect: string) => (
    <ActionButton<{ message?: string }>
      code={code}
      label={action === "MARK" ? "Mark as" : action.charAt(0) + action.slice(1).toLowerCase()}
      title={`${action.charAt(0) + action.slice(1).toLowerCase()} item ${item.key}`}
      effect={`${effect} (item ${item.key} of ${scope})`}
      endpoint={`${base}/controls`}
      unavailableReason={reason(action, item.key)}
      body={(reason) => ({ action, item_key: item.key, reason, ...(action === "MARK" ? { status } : {}) })}
      describe={result}
      fields={
        action === "MARK" ? (
          <SelectField label="Mark as" value={status} onChange={setStatus}>
            {["SUCCESS", "FAILED", "SKIPPED"].map((s) => <option key={s}>{s}</option>)}
          </SelectField>
        ) : undefined
      }
      size="sm"
    />
  );
  return <span className="flex flex-nowrap gap-1">
    {act("RERUN", "Runs this item again.")}
    {act("CANCEL", "Asks the running attempt to stop this item; acknowledged when execution ends.")}
    {act("MARK", "Records the chosen status for this item.")}
  </span>;
}

/**
 * A fan-out task run's work items: one row per item with its status, rows and error, the per-item controls, and
 * one action to rerun every failed item. The Items page and the task panel's Work items tab both show this.
 */
export function WorkItems({ code, pipeline, runId, task }: { code: string; pipeline: string; runId: string; task: string }) {
  const base = itemPath(pipeline, runId, task);
  const items = useItems(code, pipeline, runId, task);
  const scope = `task ${task} in run ${runId}`;
  const progress = items.data?.progress;
  const capabilities = React.useMemo(() => new Map((items.data?.availability ?? []).map((a) => [JSON.stringify([a.action, a.item_key]), a])), [items.data]);
  const reason = React.useCallback((action: string, key: string | null) => {
    const answer = capabilities.get(JSON.stringify([action, key]));
    return answer?.available ? undefined : answer?.reason ?? "Item availability is unavailable.";
  }, [capabilities]);
  const tableColumns = React.useMemo(() => [
    columns.accessor("key", { header: "Item", cell: (c) => <span className="font-mono text-xs">{c.getValue()}</span> }),
    columns.accessor("status", { header: "Status", minSize: 120, cell: (c) => <StatusBadge quiet status={c.getValue()} /> }),
    columns.accessor("row_count", { header: "Rows", cell: (c) => { const v = c.getValue(); return <span className="num whitespace-nowrap">{v == null ? "Not measured" : v.toLocaleString("en-GB")}</span>; } }),
    columns.accessor("started", { header: "Started", cell: (c) => <span className="whitespace-nowrap"><When iso={c.getValue()} /></span> }),
    columns.display({ id: "duration", header: "Duration", cell: (c) => <span className="num whitespace-nowrap">{c.row.original.started ? formatDuration(c.row.original.started, c.row.original.ended ?? null) : "—"}</span> }),
    columns.accessor("error", { header: "Error", cell: (c) => <span className="break-words text-bad">{c.getValue() ?? ""}</span> }),
    columns.display({
      id: "act",
      header: "Actions",
      // Rerun, Cancel and Mark as stay readable however narrow the pane gets; the table scrolls instead.
      size: 260,
      minSize: 260,
      cell: (c) => <ItemActions key={c.row.original.key} code={code} pipeline={pipeline} runId={runId} task={task} item={c.row.original} />,
    }),
  ], [code, pipeline, runId, task]);
  return <div className="grid gap-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="m-0 text-sm text-muted">{progress ? `${progress.done.toLocaleString("en-GB")} of ${progress.total.toLocaleString("en-GB")} items done, ${progress.failed.toLocaleString("en-GB")} failed, ${progress.skipped.toLocaleString("en-GB")} skipped` : null}</p>
      <ActionButton<{ message?: string }>
        code={code}
        label="Rerun failed items"
        unavailableReason={reason("RERUN", null)}
        title={`Rerun the ${progress?.failed ?? 0} failed items`}
        effect={`Runs every failed item of ${scope} again; items that succeeded are kept.`}
        endpoint={`${base}/controls`}
        body={(reason) => ({ action: "RERUN", all_failed: true, reason })}
        describe={result}
        size="sm"
      />
    </div>
    {items.isError ? <Notice>{(items.error as Error).message}</Notice> : null}
    {items.isPending ? <Loading what="items" /> : null}
    <DataTable
      label="Items"
      data={items.data?.records ?? []}
      empty={items.isSuccess ? <EmptyState title="This task run recorded no items." nextStep="An ingestion task publishes items through its scripting helper." /> : undefined}
      columns={tableColumns}
    />
  </div>;
}
