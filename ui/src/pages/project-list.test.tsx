import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import { ProjectList } from "@/pages/home";

const project = (code: string, failed: number) => ({ project: code, project_name: code, environment_type: "CUSTOM", environment_name: null, governance: "STRICT", failed, running: 0, sla_misses: 0, queued_tasks: 0 });

it("lists projects as one table, failing first, with the last failure to open", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  const since = "2026-12-02T00:00:00Z";
  client.setQueryData(["health"], { projects: [project("calm", 0), project("busy", 2)], window_start: since });
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC", page_size: 25 } });
  client.setQueryData(["failures", "busy", since], { entries: [
    { pipeline_code: "SI_CLIENT_BETA", pipeline_run_id: 246, run_label: "SI_CLIENT_BETA-246", status: "FAILED", start_date: "2026-12-02T15:45:00Z", end_date: "2026-12-02T15:46:00Z" },
  ], before: null });
  render(<QueryClientProvider client={client}><MemoryRouter><ProjectList /></MemoryRouter></QueryClientProvider>);
  const rows = within(await screen.findByRole("table", { name: "Projects" })).getAllByRole("row").slice(1);
  expect(within(rows[0]!).getByRole("link", { name: "busy" })).toBeInTheDocument();
  expect(within(rows[0]!).getByRole("link", { name: /SI_CLIENT_BETA/ })).toHaveAttribute("href", expect.stringContaining("/246"));
  expect(within(rows[1]!).getByRole("link", { name: "calm" })).toBeInTheDocument();
  expect(screen.queryByText("Recent failures")).toBeNull();
});
