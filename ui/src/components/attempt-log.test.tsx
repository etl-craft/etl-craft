import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AttemptLog } from "@/components/attempt-details";
import type { AttemptError, LogEvent, LogEventsView } from "@/lib/types";

const RAW = "whole raw log\n";
const event = (line: number, severity: LogEvent["severity"], text: string, lines = 1): LogEvent => ({
  offset: line * 100, line, lines, severity, time: null, logger: null, text, timed: false,
});
const view = (events: LogEvent[], more: Partial<LogEventsView> = {}): LogEventsView => ({
  attempt_id: 7, attempt_number: 2, window: "TAIL", events, earlier: null, later: null, end: null, expired_on: null, ...more,
});
const calls: Record<string, unknown>[] = [];
let answer: (params: Record<string, unknown>) => LogEventsView = () => view([]);
const AVAILABLE = ["/log", "/log/events"].map((path) => ({ endpoint: `/api/v1/attempts/{attempt_id}${path}`, method: "GET", available: true, reason: "" }));

vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  getText: () => Promise.resolve(RAW),
  getJson: (path: string, params: Record<string, unknown>) => {
    if (!path.endsWith("/log/events")) return Promise.resolve({ actions: AVAILABLE });
    calls.push(params);
    return Promise.resolve(answer(params));
  },
}));

beforeEach(() => { calls.length = 0; });
afterEach(() => vi.restoreAllMocks());

const REFUSED = "attempt 7: log not stored yet; retry after the upload finishes";

function show({ available = true, firstError = null }: { available?: boolean; firstError?: AttemptError | null } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["action-availability", "p", undefined, { attempt_id: 7 }], {
    actions: available ? AVAILABLE : AVAILABLE.map((action) => ({ ...action, available: false, reason: REFUSED })),
  });
  render(
    <QueryClientProvider client={client}>
      <AttemptLog code="p" attempt={{ attempt_id: 7, attempt_number: 2, status: "FAILED", first_error: firstError }} open jumpToError />
    </QueryClientProvider>,
  );
}

const ANCHOR: AttemptError = {
  event: { sequence: 1, step: null, error_class: "HandlerError", exit_code: "HANDLER", failure_class: "PERMANENT" },
  offset: 900, line: 9, state: "LIVE", text: "boom", message: null,
};

describe("AttemptLog", () => {
  it("opens the end of the log, wraps lines, and loads the earlier window on request", async () => {
    answer = (params) => params.window === "BEFORE"
      ? view([event(1, "INFO", "opening")], { earlier: null })
      : view([event(5, "UNKNOWN", "printed"), event(6, "ERROR", "failed\nTraceback (most recent call last):", 2)], { earlier: { offset: 500, line: 5 } });
    show();
    const log = await screen.findByLabelText("Attempt log");
    expect(calls[0]).toMatchObject({ window: "TAIL" });
    // The log is a table of events: each message in its cell, wrapping until told not to.
    const message = () => within(log).getByText(/^failed/);
    expect(message().closest("td")!.className).toContain("whitespace-pre-wrap");
    fireEvent.click(screen.getByLabelText("Wrap lines"));
    expect(message().closest("td")!.className).not.toContain("whitespace-pre-wrap");
    expect(screen.getByText("Showing lines 5–7")).toBeInTheDocument();
    expect(message().closest("td")).toHaveClass("text-bad");
    expect(within(log).getByText("Error")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load earlier" }));
    await waitFor(() => expect(screen.getByText("Showing lines 1–7")).toBeInTheDocument());
    expect(calls.at(-1)).toMatchObject({ window: "BEFORE", offset: 500, line: 5 });
  });

  it("filters from the start and clears the filter explicitly to open the recorded first error", async () => {
    answer = (params) => params.window === "AROUND" ? view([event(9, "ERROR", "boom")]) : view([event(3, "WARNING", "careful")]);
    show({ firstError: ANCHOR });
    await screen.findByText("boom");
    expect(calls[0]).toMatchObject({ window: "AROUND", offset: 900, line: 9 });
    fireEvent.change(screen.getByLabelText("Level"), { target: { value: "WARNING" } });
    await screen.findByText("careful");
    expect(calls.at(-1)).toMatchObject({ window: "AFTER", offset: 0, severity: ["WARNING"] });
    fireEvent.click(screen.getByRole("button", { name: "Clear filters and go to first error" }));
    await screen.findByText("boom");
    expect(calls.at(-1)).toMatchObject({ window: "AROUND", offset: 900, line: 9 });
    expect(calls.at(-1)?.severity).toBeUndefined();
    expect(screen.getByLabelText("Level")).toHaveValue("");
  });

  it("downloads the whole raw log, not only the events shown", async () => {
    answer = () => view([event(1, "INFO", "one")]);
    let blob: Blob | undefined;
    URL.createObjectURL = vi.fn((b: Blob | MediaSource) => {
      blob = b as Blob;
      return "blob:log";
    });
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    show();
    fireEvent.click(await screen.findByRole("button", { name: /Download log/ }));
    await waitFor(() => expect(blob).toBeDefined());
    expect(await blob!.text()).toBe(RAW);
  });

  it("says when the log expired instead of showing an empty log", async () => {
    answer = () => view([], { expired_on: "2026-11-20" });
    show();
    expect(await screen.findByText("Attempt 2 log expired on 2026-11-20.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Attempt log")).toBeNull();
  });

  it("keeps an unavailable log's reason in a hover annotation, not on the page", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["action-availability", "p", undefined, { attempt_id: 7 }], { actions: AVAILABLE.map((action) => ({ ...action, available: false, reason: REFUSED })) });
    render(<QueryClientProvider client={client}><AttemptLog code="p" attempt={{ attempt_id: 7, attempt_number: 2, status: "SUCCESS" }} open /></QueryClientProvider>);
    const button = await screen.findByRole("button", { name: "Show log" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    const note = document.getElementById(button.getAttribute("aria-describedby")!)!;
    expect(note).toHaveTextContent(REFUSED);
    expect(note).not.toBeVisible();
    expect(screen.queryByLabelText("Attempt log")).toBeNull();
    fireEvent.focus(button);
    expect(note).toBeVisible();
  });

  it("searches the whole log on the server and pages through matches", async () => {
    answer = (params) => params.find ? view([event(12, "INFO", "line 12")], { later: { offset: 1300, line: 13 } }) : view([event(1, "INFO", "one")]);
    show();
    await screen.findByText("one");
    fireEvent.change(screen.getByLabelText("Find in log"), { target: { value: "line 12" } });
    await screen.findByText("1+ matching events");
    expect(calls.at(-1)).toMatchObject({ window: "AFTER", find: "line 12" });
    expect(screen.getByRole("button", { name: "Load more" })).toBeInTheDocument();
  });
});

describe("log columns", () => {
  it("shows a line's message without the time, level and logger the other columns hold", async () => {
    const { messageOf, shortSource } = await import("@/components/attempt-details");
    expect(messageOf("2026-12-03T05:19:04.245Z INFO etl_craft.agent.loop: attempt claimed", "etl_craft.agent.loop")).toBe("attempt claimed");
    expect(messageOf("2026-12-03 05:19:04,245 INFO etl_craft.handlers.task_log [task_run_id=1 pipeline=P]: task succeeded", "etl_craft.handlers.task_log")).toBe("task succeeded");
    expect(messageOf("printed by the script", null)).toBe("printed by the script");
    expect(shortSource("etl_craft.handlers.business_rules")).toBe("business_rules");
  });

  it("names every recognised level in the Level column and leaves an unrecognised one empty", async () => {
    answer = () => view([event(1, "INFO", "info line"), event(2, "DEBUG", "debug line"), event(3, "WARNING", "warn line"), event(4, "ERROR", "error line"), event(5, "UNKNOWN", "printed")]);
    show();
    const rows = await screen.findAllByRole("row");
    const level = (text: string) => within(rows.find((row) => row.textContent?.includes(text))!).getAllByRole("cell")[2]!.textContent;
    expect(level("info line")).toBe("Info");
    expect(level("debug line")).toBe("Debug");
    expect(level("warn line")).toBe("Warn");
    expect(level("error line")).toBe("Error");
    expect(level("printed")).toBe("");
  });
});
