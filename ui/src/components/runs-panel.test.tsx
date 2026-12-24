import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, describe, expect, it } from "vitest";
import { RunFacts } from "@/components/run-overview";
import { RunsPanel } from "@/components/runs-panel";
import type { RunView } from "@/lib/types";

const run = (id: number, pipeline: string, extra: Partial<RunView> = {}): RunView => ({
  pipeline_code: pipeline,
  pipeline_run_id: id,
  run_label: `${pipeline}-2026-11-07 02:27:37-${id}`,
  run_key: `manual:${id}`,
  trigger_kind: "MANUAL",
  run_date: "2026-11-07",
  scheduled_for: null,
  status: "SUCCESS",
  start_date: "2026-11-07T02:27:37+00:00",
  end_date: "2026-11-07T02:30:30+00:00",
  active_seconds: null,
  sla_status: null,
  backfill: false,
  full_refresh: false,
  started_by: "demo",
  ended_by: "demo",
  parent_run_id: null,
  child_run_ids: [],
  newer_metadata_available: false,
  ...extra,
});

function panel(
  pipeline: string | undefined,
  highlight?: number,
  codes?: ReadonlySet<string>,
  entries: RunView[] = [run(6, "REF"), run(5, "SETUP")],
) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  client.setQueryData(["runs", "demo", pipeline ?? "", "", "", "", ""], {
    pages: [{ entries, before: null }],
    pageParams: [undefined],
  });
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "absolute" } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RunsPanel code="demo" pipeline={pipeline} highlight={highlight} codes={codes} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("the shared runs layout", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = () => undefined;
  });

  it("names each run's string identifier on its number, not in a column of its own", () => {
    panel(undefined);
    expect(screen.getByRole("link", { name: "#6" }).getAttribute("title")).toBe("REF-2026-11-07 02:27:37-6");
    expect(screen.getByRole("link", { name: "#5" }).getAttribute("title")).toBe("SETUP-2026-11-07 02:27:37-5");
    expect(screen.queryByRole("columnheader", { name: /Identifier/ })).toBeNull();
  });

  it("opens the run page from both lists", () => {
    const { unmount } = panel(undefined);
    expect(screen.getByRole("link", { name: "#6" }).getAttribute("href")).toBe("/projects/demo/runs/REF/6");
    unmount();
    panel("REF");
    expect(screen.getByRole("link", { name: "#6" }).getAttribute("href")).toBe("/projects/demo/runs/REF/6");
  });

  it("marks the highlighted run and no other", () => {
    panel("REF", 5);
    const marked = screen.getAllByRole("row").filter((row) => row.getAttribute("aria-current") === "true");
    expect(marked).toHaveLength(1);
    expect(within(marked[0] as HTMLElement).getByText("#5")).toBeTruthy();
  });

  it("lists only the runs of pipelines that carry the selected tags", () => {
    panel(undefined, undefined, new Set(["REF"]));
    expect(screen.getByRole("link", { name: "#6" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "#5" })).toBeNull();
  });

  it("shows active duration instead of wall-clock span and scheduled tick date+time vs manual date-only", () => {
    const scheduled = run(9, "REF", {
      trigger_kind: "SCHEDULE",
      run_key: "schedule:2026-11-07T06:00:00+00:00",
      run_date: "2026-11-07",
      scheduled_for: "2026-11-07T06:00:00+00:00",
      start_date: "2026-11-07T06:15:05+00:00",
      end_date: "2026-11-07T11:56:05+00:00",
      active_seconds: 125,
    });
    const manual = run(8, "REF", {
      trigger_kind: "MANUAL",
      run_key: "manual:8",
      run_date: "2026-11-07",
      scheduled_for: null,
      active_seconds: 45,
    });
    const { unmount } = panel("REF", undefined, undefined, [scheduled, manual]);
    const rows = screen.getAllByRole("row");
    const schedRow = rows.find((row) => within(row).queryByText("#9")) as HTMLElement;
    const manualRow = rows.find((row) => within(row).queryByText("#8")) as HTMLElement;
    expect(within(schedRow).getByText("2m 05s")).toBeTruthy();
    expect(within(schedRow).queryByText(/5h 41m/)).toBeNull();
    expect(within(schedRow).getByText(/06:00/)).toBeTruthy();
    expect(within(manualRow).getByText("45s")).toBeTruthy();
    expect(within(manualRow).getByText("2026-11-07")).toBeTruthy();
    unmount();

    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "absolute" } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <RunFacts code="demo" run={scheduled} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByText(/06:00/)).toBeTruthy();
    expect(screen.getByText("2m 05s")).toBeTruthy();
    expect(screen.getByText("5h 41m")).toBeTruthy();
  });
});
