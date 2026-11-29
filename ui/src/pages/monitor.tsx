import { useQuery } from "@tanstack/react-query";
import { createColumnHelper } from "@tanstack/react-table";
import * as React from "react";
import { useParams } from "react-router-dom";
import { EmptyState, Loading, Notice, PageHeader } from "@/components/common";
import { DataTable } from "@/components/data-table";
import { LegendView, statusEntries } from "@/components/legend";
import { AppLink as Link } from "@/components/navigation";
import { RecentRuns } from "@/components/pipeline-parts";
import { RunsTable, useRuns } from "@/components/runs-table";
import { isFailure, StatusBadge } from "@/components/status";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { When } from "@/components/when";
import { useProjectInfo } from "@/hooks";
import { getJson, project } from "@/lib/api";
import { pipelinePath, runPath, scheduledPath } from "@/lib/routes";
import type { Pipeline, RecentRun } from "@/lib/types";
import { useDocumentTitle } from "@/title";

type Failing = Pipeline & { newest: RecentRun };
const columns = createColumnHelper<Failing>();
const ACTIVE = { run_status: ["QUEUED", "IN-PROGRESS"] };

/** What needs attention now: runs in flight, pipelines whose newest run failed, schedules that will not start. */
export function Monitor() {
  const { project: code = "" } = useParams();
  const info = useProjectInfo(code);
  useDocumentTitle("Monitor", code, info.project && { type: info.project.environment_type, name: info.project.environment_name });
  const list = useQuery({ queryKey: ["pipelines", code], queryFn: () => getJson<{ pipelines: Pipeline[] }>(`${project(code)}/pipelines`), refetchInterval: 15_000 });
  const active = useRuns(code, undefined, ACTIVE);
  const pipelines = list.data?.pipelines ?? [];
  // A failure that a later run of the same pipeline replaced is history, not attention.
  const failing: Failing[] = pipelines
    .map(p => ({ ...p, newest: [...p.recent_runs].sort((a, b) => b.pipeline_run_id - a.pipeline_run_id)[0] }))
    .filter((p): p is Failing => isFailure(p.newest?.status));
  const stalled = pipelines.filter(p => p.run_schedule && !p.next_run).length;
  const failingColumns = React.useMemo(() => [
    columns.accessor("pipeline_code", { header: "Pipeline", cell: c => <Link className="font-medium text-accent hover:underline" to={pipelinePath(code, c.getValue())}>{c.getValue()}</Link> }),
    columns.display({ id: "run", header: "Newest run", cell: c => <Link className="num text-accent hover:underline" to={runPath(code, c.row.original.pipeline_code, c.row.original.newest.pipeline_run_id)}>#{c.row.original.newest.pipeline_run_id}</Link> }),
    columns.display({ id: "status", header: "Status", cell: c => <StatusBadge status={c.row.original.newest.status} /> }),
    columns.display({ id: "ended", header: "Ended", cell: c => <When iso={c.row.original.newest.end_date ?? c.row.original.newest.start_date} /> }),
    columns.display({ id: "recent", header: "Recent runs", cell: c => <RecentRuns project={code} pipeline={c.row.original} /> }),
  ], [code]);
  return <div className="grid grid-cols-1 gap-5">
    <PageHeader title="Monitor" subtitle={`What needs attention now in ${code}`} />
    {list.isError ? <Notice>{(list.error as Error).message}</Notice> : null}
    {stalled ? <Notice warn>{stalled === 1 ? "1 scheduled pipeline will not start." : `${stalled} scheduled pipelines will not start.`} <Link className="text-accent hover:underline" to={scheduledPath(code)}>See why in Scheduled</Link></Notice> : null}
    <Card><CardHeader><CardTitle>Active runs</CardTitle></CardHeader>
      {active.runs.isPending ? <Loading what="active runs" /> : active.all.length ? <RunsTable code={code} filters={ACTIVE} /> :
        <p className="m-0 p-4 text-sm text-muted">Nothing is running or queued.</p>}
    </Card>
    <Card><CardHeader><CardTitle>Newest run failed · {failing.length}</CardTitle></CardHeader>
      {list.isPending ? <Loading what="pipelines" /> :
        <LegendView entries={statusEntries(failing.flatMap(p => p.recent_runs.map(r => r.status)))}><DataTable stacked label="Newest run failed" data={failing} rowId={p => p.pipeline_code} columns={failingColumns}
          empty={<EmptyState title="No pipeline's newest run failed." nextStep="Earlier failures are in Run history." />} /></LegendView>}
    </Card>
  </div>;
}
