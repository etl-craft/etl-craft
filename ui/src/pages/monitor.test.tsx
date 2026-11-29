import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { MonitorView } from "@/lib/types";
import { Monitor } from "@/pages/monitor";

const IDENTITY = { name: "reader", role: "viewer", settings: { timezone: "UTC", time_display: "UTC", page_size: 25 } };
const VIEW: MonitorView = {
  as_of: "2026-11-29T12:00:00Z",
  counts: { FAILING: 1, LATE: 0, WAITING: 0, RUNNING: 0 },
  rows: [{ bucket: "FAILING", facet: "FAILED", project_code: "p", environment_type: "PROD", pipeline_code: "ORDERS", since: "2026-11-29T11:00:00Z", pipeline_run_id: 7, run_status: "FAILED", due_at: null, occurrences: null, detail: null }],
  coverage: { window_start: "2026-11-28T12:00:00Z", missed_starts_from: "2026-11-28T12:00:00Z", complete: true },
  cursor: null,
};

vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  getJson: (path: string) => path === "/api/v1/monitor" ? Promise.reject(new Error("Engine DB request failed."))
    : path.endsWith("/whoami") ? Promise.resolve(IDENTITY) : Promise.resolve({ pipelines: [], projects: [] }),
}));

it("keeps the last successful rows and says the refresh failed", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["whoami", null], IDENTITY);
  client.setQueryData(["monitor", { project_code: "p", window_hours: "24" }], { pages: [VIEW], pageParams: [null] });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/projects/p/monitor"]}>
    <Routes><Route path="/projects/:project/monitor" element={<Monitor />} /></Routes>
  </MemoryRouter></QueryClientProvider>);
  await screen.findByText(/Refresh failed:/);
  const notice = screen.getAllByRole("alert").find((node) => node.textContent?.includes("Refresh failed"));
  expect(notice).toHaveTextContent("Refresh failed: Engine DB request failed. Showing the last successful refresh");
  expect(screen.getByRole("link", { name: "#7" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Failing · 1" })).toBeInTheDocument();
});
