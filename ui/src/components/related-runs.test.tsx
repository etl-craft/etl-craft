import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { expect, it } from "vitest";
import { RunFacts } from "@/components/run-overview";
import type { RunView } from "@/lib/types";

const parent: RunView = {
  pipeline_code: "PARENT",
  pipeline_run_id: 10,
  run_key: "parent",
  trigger_kind: "MANUAL",
  run_date: null,
  status: "SUCCESS",
  start_date: null,
  end_date: null,
  sla_status: null,
  backfill: false,
  full_refresh: false,
  started_by: null,
  ended_by: null,
  parent_run_id: null,
  child_run_ids: [21],
  newer_metadata_available: false,
};

function Destination() {
  const { pipeline, runId } = useParams();
  return <h1>{pipeline} run #{runId}</h1>;
}

it("opens the recorded child under its own pipeline and links back to the exact parent", () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  const child = { ...parent, pipeline_code: "CHILD", pipeline_run_id: 21, child_run_ids: [], parent_run_id: 10 };
  client.setQueryData(["run-reference", "demo", "21"], child);
  client.setQueryData(["run-reference", "demo", "10"], parent);
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={["/projects/demo/runs/PARENT/10"]}>
      <Routes>
        <Route path="/projects/demo/runs/PARENT/10" element={<RunFacts code="demo" run={parent} />} />
        <Route path="/projects/demo/runs/:pipeline/:runId" element={<><Destination /><RunFacts code="demo" run={child} /></>} />
      </Routes>
    </MemoryRouter>
  </QueryClientProvider>);

  const childLink = screen.getByRole("link", { name: "CHILD #21" });
  expect(childLink.getAttribute("href")).toBe("/projects/demo/runs/CHILD/21");
  fireEvent.click(childLink);
  expect(screen.getByRole("heading", { name: "CHILD run #21" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "PARENT #10" }).getAttribute("href")).toBe("/projects/demo/runs/PARENT/10");
});
