import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { handoffText, IncidentHandoff } from "@/components/incident-handoff";
import type { RunView, TaskRunView } from "@/lib/types";

const run = {
  pipeline_code: "SALES", pipeline_run_id: 42, run_label: "SALES-2026-11-30 06:00:00-42", status: "FAILED",
  start_date: "2026-11-30T06:00:00Z", sla_status: "BREACHED",
} as RunView;
const failed = {
  task_code: "load",
  status: "FAILED",
  attempts: [{
    attempt_id: 77, attempt_number: 2, status: "FAILED", failure_class: "PERMANENT", failure_code: "42P01",
    error_message: "relation missing near SELECT secret_column", last_error: { event: { error_class: "WarehouseError" } },
  }],
} as unknown as TaskRunView;

it("hands off the exact run with environment first and no error text, SQL or data", () => {
  const text = handoffText("demo", run, [failed], { type: "PROD", name: null }, 2.5);
  expect(text.split("\n")).toEqual([
    "[PRODUCTION] SALES run #42 (SALES-2026-11-30 06:00:00-42): FAILED",
    "Failed: load try 2 (attempt 77, FAILED): PERMANENT, WarehouseError, 42P01",
    "SLA deadline: 2026-11-30 08:30 UTC (BREACHED)",
    `Open: ${window.location.origin}/ui/projects/demo/runs/SALES/42`,
  ]);
  expect(text).not.toContain("secret_column");
});

it("reads nothing until it is opened, then links to the audit log and alert deliveries", () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const query = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  query.setQueryData(["pipeline", "demo", "SALES"], { sla_in_hours: null });
  render(<MemoryRouter><QueryClientProvider client={query}>
    <IncidentHandoff code="demo" run={run} failures={[failed]} env={{ type: "DEV", name: "team" }} />
  </QueryClientProvider></MemoryRouter>);
  expect(screen.queryByLabelText("Handoff text")).toBeNull();
  // jsdom opens <details> on a summary click without firing "toggle", so open it as a browser would.
  const details = screen.getByText("Incident handoff").closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  expect(screen.getByLabelText("Handoff text")).toHaveTextContent("[DEV · team] SALES run #42");
  expect(screen.getByRole("link", { name: "Audit log" })).toHaveAttribute("href", "/projects/demo/pipelines/SALES?tab=audit");
  expect(screen.getByRole("link", { name: "Alert deliveries" })).toHaveAttribute("href", "/projects/demo/pipelines/SALES?tab=overview");
  expect(fetch).not.toHaveBeenCalled();
  fetch.mockRestore();
});
