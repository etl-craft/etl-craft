import * as React from "react";
import { When } from "@/components/when";
import { words } from "@/lib/labels";
import type { Explanation, GateWait } from "@/lib/types";

/** Explanation states in which the task has not started for a recorded reason. */
const WAITING = new Set(["queued", "paused", "retry scheduled", "waiting on an event", "waiting on a gate", "waiting on child", "blocked by failure", "unsatisfiable", "not run"]);
const GATE: Record<GateWait["wait_kind"], string> = { DEPENDENCY: "Dependency gate", EVENT: "Event", PIPELINE_RUN: "Child pipeline run" };

interface Blocker { label: string; detail: React.ReactNode; since?: string | null; next?: string | null; deadline?: string | null }

/**
 * Why a task in a run has not started: each recorded blocker with when it began and, where recorded, its next
 * check and deadline. The run's own state stays in the header; this is the task's wait.
 */
export function WaitingEvidence({ explanation }: { explanation: Explanation }) {
  const { state, next_action: next, gate_waits: gates = [], standing_pause: pause, retry_at: retry, pipeline, task } = explanation;
  if (!state || !WAITING.has(state)) return null;
  const last = task?.attempts.at(-1);
  const queued = last?.status === "QUEUED" ? last : undefined;
  const blockers: Blocker[] = [];
  if (pipeline?.paused) blockers.push({ label: "Pipeline paused", since: pipeline.paused.paused_at, detail: `${pipeline.paused.paused_by}: ${pipeline.paused.reason}` });
  if (pause) blockers.push({ label: "Task paused", since: pause.paused_at, deadline: pause.expires_at, detail: `${pause.actor}: ${pause.reason}. Downstream tasks see ${words(pause.outcome).toLowerCase()}.` });
  if (retry) blockers.push({ label: "Retry delay", detail: <>Retry at <When iso={retry} /></> });
  if (queued) blockers.push({ label: "Placement", since: queued.queued_at, detail: queued.error_message || "Placement reason unavailable." });
  if (queued && explanation.aged_at) blockers.push({ label: "Aged", since: explanation.aged_at, detail: "Waited 30 minutes or more: claims take it ahead of newer, higher-priority work." });
  for (const gate of gates.filter((item) => item.next_check_at)) {
    blockers.push({ label: GATE[gate.wait_kind], since: gate.first_check_at, next: gate.next_check_at, deadline: gate.wait_until, detail: <>Checked {gate.looks} {gate.looks === 1 ? "time" : "times"}{gate.probe_error ? <span className="block text-warn">{gate.probe_error}</span> : null}</> });
  }
  return <section aria-label="Waiting" className="grid gap-2 rounded-md border border-border bg-surface p-2 text-[13px]">
    <strong className="text-sm"><span aria-hidden>◷ </span>{state[0]?.toUpperCase()}{state.slice(1)}</strong>
    {blockers.length ? <dl className="m-0 grid gap-2">
      {blockers.map((blocker) => <div key={blocker.label} className="grid gap-0.5">
        <dt className="font-medium">{blocker.label}</dt>
        <dd className="m-0 min-w-0 break-words">
          <span className="block">{blocker.detail}</span>
          <span className="block text-xs text-muted">
            {[
              blocker.since ? <React.Fragment key="since">Since <When iso={blocker.since} /></React.Fragment> : null,
              blocker.next ? <React.Fragment key="next">Next check <When iso={blocker.next} /></React.Fragment> : null,
              blocker.deadline ? <React.Fragment key="deadline">Until <When iso={blocker.deadline} /></React.Fragment> : null,
            ].filter(Boolean).flatMap((part, index) => (index ? [" · ", part] : [part]))}
          </span>
        </dd>
      </div>)}
    </dl> : null}
    {next && !(queued?.error_message && next.startsWith(queued.error_message)) && !gates.some(gate => gate.probe_error === next) ? <p className="m-0 text-muted">{next}</p> : null}
  </section>;
}
