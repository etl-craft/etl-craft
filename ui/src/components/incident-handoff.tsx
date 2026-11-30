import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { CopyButton } from "@/components/copy-button";
import { Disclosure, DisclosureSummary } from "@/components/dropdown";
import { AppLink as Link } from "@/components/navigation";
import { Loading, Notice } from "@/components/common";
import { isFailure } from "@/components/status";
import { getJson, project } from "@/lib/api";
import { environmentLabel, type EnvironmentInfo } from "@/lib/environment";
import { pipelinePath, runPath } from "@/lib/routes";
import type { Pipeline, RunView, TaskRunView } from "@/lib/types";

/**
 * A short, copyable incident handoff for a failed run: environment first, exact identities, failure class and recorded
 * error code, the SLA deadline and a link back to this run. It carries no row data, SQL or parameter values.
 * Collapsed, it reads nothing; opening it reads the pipeline once for its SLA.
 */
export function IncidentHandoff({ code, run, failures, env }: {
  code: string; run: RunView; failures: TaskRunView[]; env?: EnvironmentInfo;
}) {
  const [open, setOpen] = useState(false);
  return <Disclosure className="min-w-0 rounded-md border border-border p-2 text-sm" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <DisclosureSummary className="cursor-pointer font-medium">Incident handoff</DisclosureSummary>
    {open ? <HandoffBody code={code} run={run} failures={failures} env={env} /> : null}
  </Disclosure>;
}

function HandoffBody({ code, run, failures, env }: { code: string; run: RunView; failures: TaskRunView[]; env?: EnvironmentInfo }) {
  const pipeline = useQuery({
    queryKey: ["pipeline", code, run.pipeline_code],
    queryFn: () => getJson<Pipeline>(`${project(code)}/pipelines/${encodeURIComponent(run.pipeline_code)}`),
  });
  if (pipeline.isPending) return <Loading what="handoff" />;
  const text = handoffText(code, run, failures, env, pipeline.data?.sla_in_hours ?? null);
  return <div className="grid min-w-0 gap-2 pt-2">
    {pipeline.error ? <Notice>{`The SLA deadline is not shown: ${pipeline.error.message}`}</Notice> : null}
    <div className="flex items-start gap-1">
      <pre aria-label="Handoff text" className="min-w-0 flex-1 whitespace-pre-wrap break-all rounded-md bg-surface-2 p-2 text-xs">{text}</pre>
      <CopyButton text={text} label="Copy the incident handoff" done="Incident handoff copied." />
    </div>
    <nav aria-label="Incident views" className="flex flex-wrap gap-3">
      <Link className="text-accent hover:underline" to={pipelinePath(code, run.pipeline_code, "audit")}>Audit log</Link>
      <Link className="text-accent hover:underline" to={pipelinePath(code, run.pipeline_code, "overview")}>Alert deliveries</Link>
    </nav>
    <p className="m-0 text-xs text-muted">Recover, at the top of this page, previews the recovery before it changes anything.</p>
  </div>;
}

/** The handoff as plain text; exported for the unit test. */
export function handoffText(code: string, run: RunView, failures: TaskRunView[], env: EnvironmentInfo | undefined, slaHours: number | null): string {
  const lines = [
    `[${env ? environmentLabel(env) : "environment unknown"}] ${run.pipeline_code} run #${run.pipeline_run_id}${run.run_label ? ` (${run.run_label})` : ""}: ${run.status}`,
  ];
  for (const task of failures) {
    const attempt = task.attempts.findLast((item) => isFailure(item.status));
    if (!attempt) { lines.push(`Failed: ${task.task_code}`); continue; }
    const classes = [attempt.failure_class, attempt.last_error?.event.error_class, attempt.failure_code].filter(Boolean).join(", ");
    lines.push(`Failed: ${task.task_code} try ${attempt.attempt_number} (attempt ${attempt.attempt_id}, ${attempt.status})${classes ? `: ${classes}` : ""}`);
  }
  if (slaHours !== null && run.start_date) {
    const deadline = new Date(Date.parse(run.start_date) + slaHours * 3_600_000).toISOString().slice(0, 16).replace("T", " ");
    lines.push(`SLA deadline: ${deadline} UTC${run.sla_status ? ` (${run.sla_status})` : ""}`);
  }
  lines.push(`Open: ${new URL(`/ui${runPath(code, run.pipeline_code, run.pipeline_run_id)}`, window.location.origin).href}`);
  return lines.join("\n");
}
