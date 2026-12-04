import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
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

it("reports how many run columns fit its width, so a wider pane shows more runs", () => {
  const widths = new Map<string, number>([["area", 176 + 18 * 30], ["column", 176]]);
  const clientWidth = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.hasAttribute("data-scroll-area") ? widths.get("area")! : 0;
  });
  const offsetWidth = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.tagName === "TH" ? widths.get("column")! : 0;
  });
  const onFit = vi.fn();
  const client = new QueryClient();
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC" } });
  render(<QueryClientProvider client={client}><MemoryRouter>
    <RunGrid code="demo" pipeline="P" tasks={["plain"]} runs={[run(1)]} cells={[cell(1, "plain")]} onSelect={vi.fn()} onTask={vi.fn()} onFit={onFit} />
  </MemoryRouter></QueryClientProvider>);
  expect(onFit).toHaveBeenLastCalledWith(30);
  clientWidth.mockRestore();
  offsetWidth.mockRestore();
});

it("opens a fan-out task into its work items, marking an item a run did not use", () => {
  const client = new QueryClient();
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC" } });
  const fan = (id: number, items: Record<string, string>) => ({ ...cell(id, "fan", Object.keys(items).length), items });
  render(<QueryClientProvider client={client}><MemoryRouter>
    <RunGrid code="demo" pipeline="P" tasks={["fan"]} runs={[run(1), run(2)]}
      cells={[fan(1, { "0": "SUCCESS", "1": "FAILED" }), fan(2, { "0": "SUCCESS" })]} onSelect={vi.fn()} onTask={vi.fn()} />
  </MemoryRouter></QueryClientProvider>);
  expect(screen.queryByRole("rowheader", { name: "1" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show fan's work items" }));
  expect(screen.getByRole("rowheader", { name: "1" })).toBeInTheDocument();
  expect(screen.getByLabelText("fan item 1 in run 1: failed")).toBeInTheDocument();
  expect(screen.getByLabelText("fan item 1 in run 2: not used")).toBeInTheDocument();
  expect(screen.getByLabelText("fan item 0 in run 2: success")).toBeInTheDocument();
});

it("fills the oldest page with the oldest runs instead of a short remainder", async () => {
  const { gridStart } = await import("@/components/run-grid");
  // 29 runs, 20 columns: page 1 is runs 9..28, not just the nine left after the first page.
  expect(gridStart(29, 1, 20, false)).toBe(9);
  expect(gridStart(29, 0, 20, false)).toBe(0);
  // While older runs are still to load, a page starts where it would.
  expect(gridStart(29, 1, 20, true)).toBe(20);
  // Fewer runs than columns: one page from the newest.
  expect(gridStart(5, 1, 20, false)).toBe(0);
});
