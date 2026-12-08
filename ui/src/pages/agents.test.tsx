import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import * as React from "react";
import { beforeAll, expect, it } from "vitest";
import { ToastProvider } from "@/components/toast";
import { WaitingEvidence } from "@/components/waiting-evidence";
import type { AgentAttempt, AgentRow, Explanation } from "@/lib/types";
import { Agents } from "@/pages/agents";

beforeAll(() => {
  Element.prototype.scrollIntoView = () => undefined;
});

const withClient = (node: React.ReactNode) => <QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>;

const attempt = (more: Partial<AgentAttempt>): AgentAttempt => ({
  attempt_id: 41, status: "RUNNING", slot_kind: "warehouse", started_at: "2026-11-29T00:00:00Z", pid: 123,
  project_code: "sales", pipeline_code: "ORDERS", pipeline_run_id: 42, task_code: "LOAD", attempt_number: 2,
  sampled: true, rss_bytes: 220 * 1_048_576, cpu_cores: 0.5, ...more,
});
const agent: AgentRow = {
  agent_id: 7, pool: "heavy", host: "worker-2", version: "0.9.0a1", status: "ACTIVE", heartbeat_at: "2026-11-29T00:00:10Z",
  attempts: [41, 43, 44], free_cpu: 1, free_memory_mb: 512, pending_commands: [], used: { python: 0, warehouse: 3 }, free: { python: 2, warehouse: 1 },
  running: [attempt({}), attempt({ attempt_id: 43, project_code: null, pipeline_code: null, pipeline_run_id: null, task_code: null, attempt_number: null }), attempt({ attempt_id: 44, task_code: "COMPACT", sampled: false, rss_bytes: null, cpu_cores: null })],
};

function show(deployment: "CONTROLLER" | "CONTROLLER_AGENTS", agents: AgentRow[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["agents"], { agents, pools: [], deployment });
  client.setQueryData(["action-availability", undefined, undefined, undefined], { actions: [] });
  client.setQueryData(["action-availability", undefined, undefined, { agent_id: 7 }], { actions: [] });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/agents?agent=7"]}><ToastProvider><Agents /></ToastProvider></MemoryRouter></QueryClientProvider>);
}

it("links each running attempt the reader may see, with its live sample or why there is none", () => {
  show("CONTROLLER_AGENTS", [agent]);
  const link = screen.getByRole("link", { name: "ORDERS #42 · LOAD · try 2" });
  expect(link).toHaveAttribute("href", expect.stringContaining("/projects/sales/runs/ORDERS/42/tasks/LOAD/attempts/41"));
  // The hidden attempt keeps its host-level sample; only its names are withheld.
  expect(screen.getAllByText(/220 MiB · 0\.50 CPU · sampled/)).toHaveLength(2);
  expect(screen.getByText("in a pipeline you cannot view")).toBeInTheDocument();
  expect(screen.getByText(/Not sampled/)).toBeInTheDocument();
  expect(screen.getByText("1 free · 3 used")).toBeInTheDocument();
  expect(screen.queryByText(/does not use agents/)).toBeNull();
});

it("says first that a controller deployment runs tasks without agents", () => {
  show("CONTROLLER", []);
  expect(screen.getByText(/does not use agents/)).toHaveTextContent("This deployment (Controller) runs tasks on the controller's host");
  expect(screen.getByRole("link", { name: "System health" })).toBeInTheDocument();
});

const explanation = (more: Partial<Explanation>): Explanation => ({ run_condition: "", condition_met: null, dependencies: [], retry_at: null, ...more });

it("explains each recorded blocker of a waiting task with its times", () => {
  const queued = { status: "QUEUED", queued_at: "2026-11-29T00:00:00Z", error_message: "pool heavy: no free warehouse slot" };
  render(withClient(<WaitingEvidence explanation={explanation({
    state: "queued", next_action: "pool heavy: no free warehouse slot",
    task: { attempts: [queued] } as unknown as Explanation["task"],
    standing_pause: { paused_at: "2026-11-28T23:00:00Z", actor: "ops", reason: "vendor outage", outcome: "SKIPPED", expires_at: "2026-11-30T00:00:00Z" },
    gate_waits: [{ task_id: 1, first_check_at: "2026-11-29T00:00:00Z", next_check_at: "2026-11-29T00:05:00Z", looks: 3, wait_until: null, wait_kind: "EVENT" }],
  })} />));
  const section = screen.getByRole("region", { name: "Waiting" });
  expect(section).toHaveTextContent("Placement");
  expect(section).toHaveTextContent("pool heavy: no free warehouse slot");
  expect(section.textContent?.match(/no free warehouse slot/g)).toHaveLength(1);
  expect(section).toHaveTextContent("ops: vendor outage. Downstream tasks see skipped.");
  expect(section).toHaveTextContent("Checked 3 times");
  expect(section).toHaveTextContent(/Next check/);
});

it("shows when a queued attempt aged without repeating its placement reason", () => {
  const queued = { status: "QUEUED", queued_at: "2026-11-29T00:00:00Z", error_message: "pool heavy: no free slot" };
  render(withClient(<WaitingEvidence explanation={explanation({
    state: "queued", aged_at: "2026-11-29T00:30:00Z",
    next_action: "pool heavy: no free slot It has waited 30 minutes or more, so claims take it ahead of newer work (since 00:30 UTC).",
    task: { attempts: [queued] } as unknown as Explanation["task"],
  })} />));
  const section = screen.getByRole("region", { name: "Waiting" });
  expect(section).toHaveTextContent("Aged");
  expect(section).toHaveTextContent("claims take it ahead of newer, higher-priority work");
  expect(section.textContent?.match(/no free slot/g)).toHaveLength(1);
});

it("says when a queued task has no recorded placement reason, and stays away from running tasks", () => {
  const queued = { status: "QUEUED", queued_at: "2026-11-29T00:00:00Z", error_message: null };
  const { unmount } = render(withClient(<WaitingEvidence explanation={explanation({ state: "queued", task: { attempts: [queued] } as unknown as Explanation["task"] })} />));
  expect(screen.getByText("Placement reason unavailable.")).toBeInTheDocument();
  unmount();
  render(withClient(<WaitingEvidence explanation={explanation({ state: "running" })} />));
  expect(screen.queryByRole("region", { name: "Waiting" })).toBeNull();
});
