import type { UseQueryResult } from "@tanstack/react-query";
import { Loading, Notice } from "@/components/common";
import { Disclosure, DisclosureSummary } from "@/components/dropdown";
import { RunLabel } from "@/components/run-label";
import { StatusBadge } from "@/components/status";
import { TaskDefinitionPanel } from "@/components/task-definition-panel";
import { When } from "@/components/when";
import { words } from "@/lib/labels";
import { runPath } from "@/lib/routes";
import type { AlertState, Explanation } from "@/lib/types";

/** The run status each alert outcome is drawn with, and the word it reads as. */
export const ALERT_OUTCOME: Record<AlertState["outcome"], { status: string; label: string }> = {
  SENT: { status: "SUCCESS", label: "Sent" },
  FAILED: { status: "FAILED", label: "Not delivered" },
  SENDING: { status: "IN-PROGRESS", label: "Sending" },
  SKIPPED: { status: "SKIPPED", label: "Skipped" },
  WAITING: { status: "PENDING", label: "Waiting" },
};

/** An alert task has no log or source worth reading: show what it sent for this run, and why. */
export function AlertOutcome({ code, pipeline, task, explanation }: {
  code: string; pipeline: string; task: string; explanation: UseQueryResult<Explanation>;
}) {
  const alert = explanation.data?.alert;
  return <div className="grid content-start gap-3">
    {explanation.isError ? <Notice>{explanation.error.message}</Notice> : null}
    {explanation.isPending ? <Loading what="alert status" /> : null}
    {alert ? <section aria-label="Alert status" className="grid gap-2">
      <p className="m-0 text-sm">{alert.condition ? "Condition alert" : "End alert"} · {alert.reason}</p>
      {alert.deliveries.length ? <ol className="m-0 grid list-none gap-1.5 p-0 text-sm">
        {alert.deliveries.map((step, index) => <li key={index} className="flex flex-wrap items-center gap-2">
          <StatusBadge quiet status={step.status === "SENT" ? "SUCCESS" : step.status === "FAILED" ? "FAILED" : "QUEUED"} label={words(step.status)} />
          <span>{step.channel}</span>
          <span className="text-muted">{words(step.trigger)}</span>
          <When iso={step.created_at} />
          {step.alert_run_id ? <RunLabel compact id={step.alert_run_id} to={runPath(code, pipeline, step.alert_run_id)} /> : null}
        </li>)}
      </ol> : null}
    </section> : null}
    <Disclosure>
      <DisclosureSummary>Task definition and history</DisclosureSummary>
      <TaskDefinitionPanel code={code} pipeline={pipeline} task={task} />
    </Disclosure>
  </div>;
}
