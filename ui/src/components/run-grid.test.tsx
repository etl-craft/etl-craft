import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { RunGrid } from "@/components/run-grid";
import type { GridCell, RunView } from "@/lib/types";

const run = (id: number) => ({
  pipeline_run_id: id, pipeline_code: "P", status: "SUCCESS", start_date: "2026-12-01T10:00:00+00:00",
  end_date: "2026-12-01T10:01:00+00:00", run_label: `P-${id}`,
}) as unknown as RunView;

const cell = (id: number, task: string, items_total = 0, items_failed = 0): GridCell => ({
  task_code: task, task_run_id: id * 10, pipeline_run_id: id, status: "SUCCESS", attempt_count: 1, attempt_id: id,
  start_date: null, end_date: null, task_run_label: `${task}-${id}`, items_total, items_failed,
});

function shown(cells: GridCell[]) {
  globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;
  const client = new QueryClient();
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC" } });
  return render(<QueryClientProvider client={client}><MemoryRouter>
    <RunGrid code="demo" pipeline="P" tasks={["fan", "plain"]} runs={[run(1), run(2)]} cells={cells} onSelect={vi.fn()} onTask={vi.fn()} />
  </MemoryRouter></QueryClientProvider>);
}

describe("run grid", () => {
  it("shows a fan-out task's work items on its row and in each cell's description", () => {
    shown([cell(1, "fan", 3, 1), cell(2, "fan", 4), cell(1, "plain"), cell(2, "plain")]);
    // The row carries the newest run's item count, like a mapped task.
    expect(screen.getByRole("button", { name: "Task fan across runs, 4 work items" }).textContent).toBe("fan[4]");
    expect(screen.getByRole("button", { name: "Task plain across runs" }).textContent).toBe("plain");
    expect(screen.getByRole("button", { name: "fan in run 1: success, 3 work items, 1 failed" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "plain in run 2: success" })).toBeTruthy();
  });
});
