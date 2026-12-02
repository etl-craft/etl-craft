import { Segmented } from "@/components/segmented";
import { RunCalendar } from "@/components/run-calendar";
import { useRuns } from "@/components/runs-table";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { useQuery } from "@tanstack/react-query";
import { useParams, useSearchParams } from "react-router-dom";
import * as React from "react";
import { PageHeader, SelectField, Loading, Notice } from "@/components/common";
import { RunsPanel } from "@/components/runs-panel";
import { TagFilter } from "@/components/tag-filter";
import { Button } from "@/components/ui/button";
import { useProjectInfo, useStickyFilters } from "@/hooks";
import { getJson, project } from "@/lib/api";
import type { Pipeline } from "@/lib/types";
import { useDocumentTitle } from "@/title";

const STATUSES = ["FAILED", "IN-PROGRESS", "SUCCESS", "SKIPPED", "LOST"];

/** The run history's filters, remembered per project. */
const RUN_FILTERS = ["pipeline", "status", "tag"] as const;

export function Runs() {
  const { project: code = "" } = useParams();
  const [params, setParams] = useSearchParams();
  useStickyFilters(`runs.${code}`, RUN_FILTERS);
  const calendar = params.get("view") === "calendar";
  const pipeline = params.get("pipeline") ?? "";
  const status = params.get("status") ?? "";
  const tags = params.getAll("tag");
  const info = useProjectInfo(code);
  useDocumentTitle("Run history", code, info.project && { type: info.project.environment_type, name: info.project.environment_name });
  const pipelines = useQuery({ queryKey: ["pipelines", code], queryFn: () => getJson<{ pipelines: Pipeline[] }>(`${project(code)}/pipelines`) });

  const known = React.useMemo(() => [...new Set((pipelines.data?.pipelines ?? []).flatMap((p) => p.tags))].sort(), [pipelines.data]);
  const codes = React.useMemo(
    () => (tags.length ? new Set((pipelines.data?.pipelines ?? []).filter((p) => tags.every((t) => p.tags.includes(t))).map((p) => p.pipeline_code)) : undefined),
    [pipelines.data, tags],
  );
  const toggleTag = (tag: string) => {
    const next = new URLSearchParams(params);
    const kept = tags.filter((t) => t !== tag);
    next.delete("tag");
    for (const t of tags.includes(tag) ? kept : [...tags, tag]) next.append("tag", t);
    setParams(next, { replace: true });
  };
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  return (
    <div className="grid grid-cols-1 gap-4">
      <PageHeader title="Run history" />
      <Segmented label="History view" className="justify-self-start" value={calendar ? "calendar" : "list"} options={[{id:"list",label:"List"}, {id:"calendar",label:"Calendar"}]} onSelect={value => set("view", value === "calendar" ? value : "")} />
      <div className="runs-filters flex flex-wrap items-center gap-3">
        <SelectField compact label={calendar ? "History pipeline" : "Pipeline"} value={pipeline} onChange={(value) => set("pipeline", value)}>
          <option value="">All pipelines</option>
          {(pipelines.data?.pipelines ?? []).map((p) => (
            <option key={p.pipeline_code} value={p.pipeline_code}>
              {p.pipeline_code}
            </option>
          ))}
        </SelectField>
        <SelectField compact label="Status" value={status} onChange={(value) => set("status", value)}>
          <option value="">Any status</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s === "IN-PROGRESS" ? "Running" : s.charAt(0) + s.slice(1).toLowerCase()}
            </option>
          ))}
        </SelectField>
        {pipeline || status || tags.length ? (
          <Button variant="ghost" onClick={() => setParams(calendar ? { view: "calendar" } : {}, { replace: true })}>
            Clear filters
          </Button>
        ) : null}
        <TagFilter known={known} selected={tags} onToggle={toggleTag} onClear={() => set("tag", "")} />
      </div>
      {calendar ? <HistoryCalendar code={code} pipeline={pipeline} status={status} codes={codes} /> :
        <RunsPanel code={code} pipeline={pipeline || undefined} status={status || undefined} codes={codes} />}

    </div>
  );
}

function HistoryCalendar({ code, pipeline, status, codes }: { code: string; pipeline: string; status: string; codes?: ReadonlySet<string> }) {
  const { runs, all } = useRuns(code, pipeline || undefined);
  const shown = all.filter(run => (!status || run.status === status) && (!codes || codes.has(run.pipeline_code)));
  return <Card><CardHeader><CardTitle>Run history by day</CardTitle></CardHeader>
    <div className="grid gap-3 p-4">
      <p className="text-xs text-muted">Historical outcomes, including manual runs; this is not a forecast. Showing {shown.length} loaded runs.</p>
      {runs.isPending ? <Loading what="run history" /> : runs.isError ? <Notice>{runs.error.message}</Notice> : <RunCalendar runs={shown} />}
      {runs.hasNextPage && <Button disabled={runs.isFetchingNextPage} onClick={() => void runs.fetchNextPage()}>{runs.isFetchingNextPage ? "Loading earlier runs…" : "Load earlier runs"}</Button>}
    </div>
  </Card>;
}
