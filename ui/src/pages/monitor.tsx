import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createColumnHelper } from "@tanstack/react-table";
import * as React from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { EmptyState, Fact, FactList, Loading, Notice, PageHeader, SelectField } from "@/components/common";
import { DataTable } from "@/components/data-table";
import { EnvironmentBadge } from "@/components/environment-badge";
import { AppLink as Link } from "@/components/navigation";
import { RecentRuns } from "@/components/pipeline-parts";
import { Segmented } from "@/components/segmented";
import { SelectedRecord, useSelectedRecord } from "@/components/selected-record";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { When } from "@/components/when";
import { useProjectInfo, useStickyFilters } from "@/hooks";
import { getJson, project } from "@/lib/api";
import { pipelinePath, runPath, scheduledPath } from "@/lib/routes";
import type { MonitorBucket, MonitorRow, MonitorView, Pipeline, SchedulePreview } from "@/lib/types";
import { useDocumentTitle } from "@/title";

const BUCKETS: [MonitorBucket, string][] = [["FAILING", "Failing"], ["LATE", "Late"], ["WAITING", "Waiting"], ["RUNNING", "Running"]];
const WINDOWS: [string, string][] = [["24", "Last 24 hours"], ["72", "Last 3 days"], ["168", "Last 7 days"]];
const SCHEDULED = new Set(["MISSED_START", "QUEUED_LATE", "COVERAGE_UNAVAILABLE"]);
const REASON: Record<string, string> = {
  FAILED: "The latest whole run failed",
  QUEUED_LATE: "Scheduled run still queued after its start time",
  SLA_OVERDUE: "Running past its SLA",
  SLA_BREACHED: "Ended after its SLA",
  QUEUED: "Waiting to be admitted",
  RUNNING: "Running",
};
const columns = createColumnHelper<MonitorRow>();
const rowKey = (row: MonitorRow) => `${row.project_code}.${row.pipeline_code}.${row.pipeline_run_id ?? ""}.${row.facet}`;
const badge = (row: MonitorRow) => <StatusBadge status={row.facet === "RUNNING" ? "IN-PROGRESS" : row.facet} />;

const MONITOR_FILTERS = ["scope", "bucket", "window"] as const;

/** Failing, late, waiting and running work, in this project or across every project the reader can see. */
export function Monitor() {
  const { project: code = "" } = useParams();
  const info = useProjectInfo(code);
  useDocumentTitle("Monitor", code, info.project && { type: info.project.environment_type, name: info.project.environment_name });
  const [params, setParams] = useSearchParams();
  useStickyFilters(`monitor.${code}`, MONITOR_FILTERS);
  const everywhere = params.get("scope") === "all";
  const bucket = BUCKETS.find(([id]) => id === params.get("bucket"))?.[0] ?? null;
  const hours = WINDOWS.find(([id]) => id === params.get("window"))?.[0] ?? "24";
  const [picked, pick] = useSelectedRecord("row");
  const set = (key: string, value: string | null) => setParams((current) => {
    const next = new URLSearchParams(current);
    if (value) next.set(key, value);
    else next.delete(key);
    next.delete("row");
    return next;
  }, { replace: true });
  const filters = { project_code: everywhere ? undefined : code, bucket: bucket ?? undefined, window_hours: hours };
  const feed = useInfiniteQuery({
    queryKey: ["monitor", filters],
    queryFn: ({ pageParam }) => getJson<MonitorView>("/api/v1/monitor", { ...filters, cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.cursor,
    refetchInterval: 15_000,
  });
  const list = useQuery({ queryKey: ["pipelines", code], queryFn: () => getJson<{ pipelines: Pipeline[] }>(`${project(code)}/pipelines`), refetchInterval: 15_000, enabled: !everywhere });
  const pipelines = React.useMemo(() => new Map((list.data?.pipelines ?? []).map((p) => [p.pipeline_code, p])), [list.data]);
  const stalled = everywhere ? 0 : [...pipelines.values()].filter((p) => p.run_schedule && !p.next_run).length;
  const first = feed.data?.pages[0];
  const rows = React.useMemo(() => feed.data?.pages.flatMap((page) => page.rows) ?? [], [feed.data]);
  const chosen = rows.find((row) => rowKey(row) === picked);
  const tableColumns = React.useMemo(() => [
    columns.display({ id: "state", header: "State", cell: (c) => badge(c.row.original) }),
    ...(everywhere ? [columns.accessor("project_code", { header: "Project", cell: (c) => <span className="flex flex-wrap items-center gap-1.5">{c.getValue()}<EnvironmentBadge env={{ type: c.row.original.environment_type, name: null }} /></span> })] : []),
    columns.accessor("pipeline_code", { header: "Pipeline", cell: (c) => <button type="button" className="break-all text-left font-medium text-accent hover:underline" aria-label={`Show ${c.getValue()}${c.row.original.pipeline_run_id ? ` run #${c.row.original.pipeline_run_id}` : ""}`} onClick={() => pick(rowKey(c.row.original))}>{c.getValue()}</button> }),
    columns.display({ id: "run", header: "Run", cell: (c) => c.row.original.pipeline_run_id ? <Link className="num text-accent hover:underline" to={runPath(c.row.original.project_code, c.row.original.pipeline_code, c.row.original.pipeline_run_id)}>#{c.row.original.pipeline_run_id}</Link> : <span className="text-muted">No run</span> }),
    columns.display({ id: "reason", header: "Reason", cell: (c) => <span className="whitespace-normal break-words">{c.row.original.detail ?? REASON[c.row.original.facet] ?? c.row.original.facet}</span> }),
    columns.accessor("since", { header: "Since", cell: (c) => <When iso={c.getValue()} /> }),
    ...(everywhere ? [] : [columns.display({ id: "recent", header: "Recent runs", cell: (c) => { const found = pipelines.get(c.row.original.pipeline_code); return found ? <RecentRuns project={code} pipeline={found} /> : null; } })]),
  ], [everywhere, pick, pipelines, code]);
  const label = everywhere ? "all projects you can view" : code;
  return <div className="grid grid-cols-1 gap-5">
    <PageHeader title="Monitor" subtitle={`Failing, late, waiting and running work in ${label}`}
      actions={<div className="flex flex-wrap items-center justify-end gap-2">
        <Segmented label="Scope" value={everywhere ? "all" : "project"} options={[{ id: "project", label: "This project" }, { id: "all", label: "All projects" }]} onSelect={(id) => set("scope", id === "all" ? "all" : null)} />
        <SelectField compact label="Window" value={hours} onChange={(value) => set("window", value === "24" ? null : value)}>
          {WINDOWS.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
        </SelectField>
      </div>} />
    {stalled ? <Notice warn>{stalled === 1 ? "1 scheduled pipeline will not start." : `${stalled} scheduled pipelines will not start.`} <Link className="text-accent hover:underline" to={scheduledPath(code)}>See why in Scheduled</Link></Notice> : null}
    {feed.isError ? <Notice>{feed.data ? <>Refresh failed: {feed.error.message} Showing the last successful refresh, <When iso={new Date(feed.dataUpdatedAt).toISOString()} />.</> : feed.error.message}</Notice> : null}
    {first && !first.coverage.complete ? <Notice warn>Missed starts are checked from <When iso={first.coverage.missed_starts_from} />: the window holds more scheduled ticks than one read covers. Choose a shorter window for the rest.</Notice> : null}
    <Card>
      <CardHeader>
        <Segmented className="max-w-full overflow-x-auto [&>*]:shrink-0 [&>*]:whitespace-nowrap" label="Bucket" value={bucket ?? "ALL"} options={[{ id: "ALL", label: "All" }, ...BUCKETS.map(([id, text]) => ({ id, label: first ? `${text} · ${first.counts[id]}` : text }))]} onSelect={(id) => set("bucket", id === "ALL" ? null : id)} />
      </CardHeader>
      {feed.isPending ? <Loading what="the monitor" /> : <DataTable stacked label="Monitor" data={rows} rowId={rowKey} columns={tableColumns} highlight={(row) => rowKey(row) === picked}
        empty={feed.isSuccess ? <EmptyState title={bucket ? `Nothing is ${BUCKETS.find(([id]) => id === bucket)?.[1].toLowerCase()}.` : "Nothing needs attention, and nothing is running."} nextStep="Earlier runs are in Run history." /> : undefined} />}
      {feed.hasNextPage ? <div className="p-3"><Button size="sm" disabled={feed.isFetchingNextPage} onClick={() => void feed.fetchNextPage()}>More results</Button></div> : null}
    </Card>
    {picked && feed.isSuccess && !chosen ? <Notice>This row is no longer in the monitor. Choose another row above.</Notice> : null}
    {chosen ? <MonitorDetail row={chosen} onClose={() => pick(null)} /> : null}
  </div>;
}

/** The selected row's reason, its run, and for a scheduled start the schedule's next occurrences. */
function MonitorDetail({ row, onClose }: { row: MonitorRow; onClose: () => void }) {
  return <SelectedRecord title={`${row.pipeline_code}${row.pipeline_run_id ? ` run #${row.pipeline_run_id}` : ""}`} onClose={onClose}
    actions={row.pipeline_run_id ? <Link className="text-sm text-accent hover:underline" to={runPath(row.project_code, row.pipeline_code, row.pipeline_run_id)}>Open run</Link> : <Link className="text-sm text-accent hover:underline" to={pipelinePath(row.project_code, row.pipeline_code)}>Open pipeline</Link>}>
    <FactList inline>
      <Fact inline label="State">{badge(row)}</Fact>
      <Fact inline label="Project"><span className="flex items-center gap-1.5">{row.project_code}<EnvironmentBadge env={{ type: row.environment_type, name: null }} /></span></Fact>
      <Fact inline label="Since"><When iso={row.since} /></Fact>
      {row.due_at ? <Fact inline label={row.facet === "MISSED_START" ? "Latest due" : "Due"}><When iso={row.due_at} /></Fact> : null}
      {row.occurrences ? <Fact inline label="Missed starts">{row.occurrences}</Fact> : null}
    </FactList>
    <p className="m-0 text-muted">{row.detail ?? REASON[row.facet] ?? row.facet}</p>
    {SCHEDULED.has(row.facet) ? <ScheduleEvidence code={row.project_code} pipeline={row.pipeline_code} /> : null}
  </SelectedRecord>;
}

/** A schedule's next occurrences in its own zone, with the calendar, pause and start condition that apply. */
function ScheduleEvidence({ code, pipeline }: { code: string; pipeline: string }) {
  const preview = useQuery({ queryKey: ["schedule-preview", code, pipeline], queryFn: () => getJson<SchedulePreview>(`${project(code)}/schedule-preview`, { pipeline_code: pipeline }) });
  if (preview.isPending) return <Loading what="the schedule" />;
  if (preview.isError) return <Notice>{preview.error.message}</Notice>;
  const found = preview.data;
  return <section aria-label="Next occurrences" className="grid gap-2">
    <h3 className="font-medium">Next occurrences</h3>
    <FactList inline>
      <Fact inline label="Schedule"><code>{found.run_schedule ?? "None"}</code></Fact>
      {found.timezone ? <Fact inline label="Time zone">{found.timezone}</Fact> : null}
      {found.start_condition ? <Fact inline label="Start condition"><code className="break-all">{found.start_condition}</code></Fact> : null}
    </FactList>
    {found.paused ? <Notice warn>Paused by {found.paused.paused_by} since <When iso={found.paused.paused_at} />: {found.paused.reason}. No occurrence starts until it is resumed.</Notice> : null}
    {found.problem ? <Notice>{found.problem}</Notice> : null}
    {found.occurrences.length ? <ul className="m-0 grid list-none gap-1 p-0">
      {found.occurrences.map((o) => <li key={o.at} className="flex flex-wrap items-baseline gap-x-3">
        <span className="num">{o.local.slice(0, 16).replace("T", " ")}</span>
        <span className="text-xs text-muted">run date {o.run_date}</span>
        {o.skipped ? <span className="text-xs text-warn">Skipped: {o.skipped}</span> : null}
      </li>)}
    </ul> : !found.problem ? <p className="m-0 text-muted">This pipeline has no schedule.</p> : null}
    <Link className="w-fit text-sm text-accent hover:underline" to={scheduledPath(code, pipeline)}>Open in Scheduled</Link>
  </section>;
}
