import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { UseQueryResult } from "@tanstack/react-query";
import { HANDLER_DESIGNS, panelDesign, TaskPanelTemplate, type TaskPanelContext } from "@/components/task-panels";
import type { Explanation, RunView } from "@/lib/types";

function makeCtx(overrides: Partial<TaskPanelContext> = {}): TaskPanelContext {
  const run: RunView = {
    pipeline_run_id: 42,
    pipeline_id: 1,
    pipeline_code: "P",
    status: "SUCCESS",
    start_date: "2026-12-20T10:00:00Z",
    end_date: "2026-12-20T10:01:00Z",
    run_date: "2026-12-20",
    trigger_kind: "MANUAL",
    run_key: "manual:1",
    active_seconds: 60,
  };
  const explanation = {
    data: { task: { status: "SUCCESS", attempts: [] } },
    isSuccess: true,
    isPending: false,
    isError: false,
  } as unknown as UseQueryResult<Explanation>;
  return {
    code: "demo",
    pipeline: "P",
    run,
    task: "load_dim",
    handler: "SQL",
    explanation,
    attempts: [],
    failed: false,
    start: "2026-12-20T10:00:00Z",
    end: "2026-12-20T10:01:00Z",
    now: Date.parse("2026-12-20T10:02:00Z"),
    waiting: false,
    relatedRuns: null,
    ...overrides,
  };
}

describe("task panel designs by handler (S7.BT)", () => {
  it.each([
    ["SQL", ["logs", "source", "details", "attempts"], true, true],
    ["SQL_SCRIPT", ["logs", "source", "details", "attempts"], true, false],
    ["PYTHON", ["logs", "source", "details", "attempts"], false, false],
    ["FILE_VALIDATION", ["logs", "source", "details", "attempts"], false, false],
    ["BUSINESS_RULES", ["logs", "details", "attempts"], false, false],
    ["ERASURE", ["logs", "details", "attempts"], false, false],
    ["EVENT_WAIT", ["details", "logs", "attempts"], false, false],
    ["RUN_PIPELINE", ["details", "logs", "attempts"], false, false],
    ["ALERT", [], false, false],
  ])("%s declares only the views it needs", (handler, expectedIds, timings, rejects) => {
    const design = panelDesign(handler);
    const ctx = makeCtx({ handler });
    expect(design.tabs(ctx).map((t) => t.id)).toEqual(expectedIds);
    expect(design.showTimingsLink).toBe(timings);
    expect(design.showRejects).toBe(rejects);
  });

  it("PYTHON includes Work items tab only when items_total > 0", () => {
    const design = HANDLER_DESIGNS.PYTHON!;
    const withItems = makeCtx({ handler: "PYTHON", cell: { items_total: 12 } as TaskPanelContext["cell"] });
    expect(design.tabs(withItems).map((t) => t.id)).toContain("items");
  });

  it("ALERT shows its delivery outcome badge and omits timing facts and tabs", () => {
    const explanation = {
      data: {
        task: { status: "SUCCESS", attempts: [] },
        alert: { outcome: "SENT", channel: "EMAIL", recipients: ["ops@example.com"], deliveries: [] },
      },
      isSuccess: true,
      isPending: false,
      isError: false,
    } as unknown as UseQueryResult<Explanation>;
    const ctx = makeCtx({ handler: "ALERT", task: "notify_ops", explanation });
    const design = panelDesign("ALERT");
    expect(design.showTimingFacts).toBe(false);
    expect(design.showAttempts).toBe(false);
    expect(design.tabs(ctx)).toEqual([]);
    render(
      <MemoryRouter>
        <TaskPanelTemplate ctx={ctx} design={design}>
          <div data-testid="alert-body">Sent</div>
        </TaskPanelTemplate>
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { name: "notify_ops" })).toBeTruthy();
    expect(screen.getByText("Run #42")).toBeTruthy();
    expect(screen.getByText("Open in catalog")).toBeTruthy();
    expect(screen.queryByText("Started")).toBeNull();
    expect(screen.getByTestId("alert-body")).toBeTruthy();
  });

  it("EVENT_WAIT primary status shows WAITING when a pending wait exists", () => {
    const design = panelDesign("EVENT_WAIT");
    const ctx = makeCtx({ handler: "EVENT_WAIT", waiting: true });
    expect(design.primaryStatus(ctx)).toEqual({ status: "WAITING" });
    expect(design.defaultTab).toBe("details");
  });
});
