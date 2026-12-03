import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Loading, Notice, SelectField } from "@/components/common";
import { columnsOf, DataTable } from "@/components/data-table";
import { When } from "@/components/when";
import { getText, project } from "@/lib/api";
import { words } from "@/lib/labels";
import type { RunView } from "@/lib/types";

const LABELS: Record<string, string> = {
  RUN_STARTED: "Run started", RUN_ENDED: "Run ended",
  TASK_QUEUED: "Task queued", TASK_ADMITTED: "Task admitted", TASK_STARTED: "Task started",
  TASK_RETRY_DUE: "Task retried", TASK_ENDED: "Task ended", TASK_LOST: "Task lost",
  CONTROL_REQUESTED: "Control requested", CONTROL_ACKNOWLEDGED: "Control acknowledged",
  CONTROL_COMPLETED: "Control completed", INTERVENTION: "Operator intervention",
};

export interface RunEvent { line: number; at: string; event: string; task: string; details: string }

/** The run log's lines as events: every line the log holds, an unknown kind named in words. */
export function parseRunLog(text: string): RunEvent[] {
  return text.split("\n").flatMap((line, index) => {
    const match = /^(\S+)\s+(\w+)\s+run=\d+ task=(\S+)\s?(.*)$/.exec(line);
    if (!match) return [];
    const [, at, code, task, rest] = match;
    return [{
      line: index + 1, at: at!, event: LABELS[code!] ?? words(code!), task: task === "-" ? "" : task!,
      details: rest!.replace(/(^|\s)actor=-(?=\s|$)/, "").trim(),
    }];
  });
}

const columns = columnsOf<RunEvent>([
  { id: "line", header: "Line", value: (e) => e.line, size: 64 },
  { id: "at", header: "Time", value: (e) => e.at, cell: (e) => <When iso={e.at} />, size: 150 },
  { id: "event", header: "Event", value: (e) => e.event, size: 170 },
  { id: "task", header: "Task", value: (e) => e.task, size: 220 },
  { id: "details", header: "Details", value: (e) => e.details },
]);

const live = (run: RunView) => !run.end_date && ["QUEUED", "IN-PROGRESS"].includes(run.status) ? 5_000 : false;

/** A pipeline run's own log (starts, queues, endings, controls) as a table to sort, filter and search. */
export function RunLog({ code, run }: { code: string; run: RunView }) {
  const [task, setTask] = useState("");
  const [event, setEvent] = useState("");
  const log = useQuery({
    queryKey: ["run-events", code, run.pipeline_run_id, run.end_date],
    queryFn: () => getText(`${project(code)}/run-log`, { pipeline_code: run.pipeline_code, run_id: run.pipeline_run_id }),
    refetchInterval: live(run),
  });
  if (log.error) return <Notice>{log.error.message}</Notice>;
  if (log.isPending) return <Loading what="run log" />;
  const events = parseRunLog(log.data);
  const options = (values: string[]) => [...new Set(values.filter(Boolean))].sort();
  return <div className="grid gap-3">
    <div className="flex flex-wrap items-center gap-3">
      <SelectField compact label="Task" value={task} onChange={setTask}><option value="">All tasks</option>{options(events.map((e) => e.task)).map((name) => <option key={name}>{name}</option>)}</SelectField>
      <SelectField compact label="Event" value={event} onChange={setEvent}><option value="">All events</option>{options(events.map((e) => e.event)).map((name) => <option key={name}>{name}</option>)}</SelectField>
    </div>
    <DataTable label="Run log" data={events.filter((e) => (!task || e.task === task) && (!event || e.event === event))}
      columns={columns} rowId={(e) => String(e.line)} initialSort={[{ id: "line", desc: false }]} find multiline
      empty="The run log has no events yet." />
  </div>;
}
