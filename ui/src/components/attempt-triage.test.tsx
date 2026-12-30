import { fireEvent, render, screen } from "@testing-library/react";
import { AttemptMetrics, FailureSummary, MedianMark } from "@/components/attempt-triage";
import type { AttemptError, AttemptView } from "@/lib/types";

const anchor: AttemptError = {
  event: { sequence: 1, step: "Merge", error_class: "IntegrityError", exit_code: "SQL_GUARD", failure_class: "PERMANENT" },
  offset: 10, line: 4, state: "LIVE", text: "Duplicate key", message: null,
};
/** The value shown under a metric's label, or null when the metric is absent. */
function metric(label: string) {
  const term = [...screen.getByRole("region", { name: "Metrics" }).querySelectorAll("dt")].find(dt => dt.textContent === label);
  return term?.nextElementSibling?.textContent ?? null;
}

const attempt = {
  attempt_number: 2, status: "FAILED", failure_code: "23505", first_error: anchor,
  last_error: anchor, source_count: 1200, reject_count: 0, rows_written: null,
  started_at: "2026-11-01T00:00:03Z", queued_at: "2026-11-01T00:00:00Z",
  ended_at: "2026-11-01T00:00:05Z", peak_rss_bytes: null, cpu_seconds: 1,
} as AttemptView;

it.each(["RUNNING", "SUCCESS"])("keeps failure fields out of a %s try", status => {
  render(<FailureSummary attempt={{...attempt, status}} />);
  expect(screen.queryByText("23505", { exact: false })).toBeNull();
  expect(screen.queryByRole("region", { name: "Failure summary" })).toBeNull();
});

it.each([
  ["ARCHIVED", null, "Archived log"],
  ["EXPIRED", "Attempt 2 log expired on 2026-11-02", "expired on"],
  ["READ_FAILED", "Attempt 2 log could not be read.", "could not be read"],
  ["MISSING", "Location not recorded for attempt 2.", "Location not recorded"],
] as const)("reports %s without guessing an anchor", (state, message, label) => {
  const jump = vi.fn();
  render(<FailureSummary attempt={{ ...attempt, first_error: {...anchor, state, message}, last_error: null }} onLine={jump} />);
  expect(screen.getByText(label, {exact: false})).toBeInTheDocument();
  expect(screen.getByText("Last error was not recorded for try 2.")).toBeInTheDocument();
  expect(screen.getByRole("row", { name: /Native code 23505 23505/ })).toBeInTheDocument();
  const link = screen.queryByRole("button", { name: /Go to line 4/ });
  if (state === "ARCHIVED") {
    fireEvent.click(link!);
    expect(jump).toHaveBeenCalledWith({ offset: 10, line: 4 });
  } else expect(link).toBeNull();
});

it("distinguishes absent from zero and derives throughput, queue time and CPU", () => {
  render(<AttemptMetrics attempt={attempt} now={0} />);
  expect(metric("Read")).toBe("1,200");
  expect(screen.queryByText("Median")).toBeNull();
  expect(screen.queryByText("Target rows")).toBeNull();
  expect(screen.getByText("0")).toBeInTheDocument();
  expect(screen.getByText("600")).toBeInTheDocument();
  expect(screen.getByText("3s")).toBeInTheDocument();
  expect(screen.getByText("0.5 cores")).toBeInTheDocument();
  expect(screen.queryByText("Written")).toBeNull();
  expect(screen.queryByText("Peak memory")).toBeNull();
});

it("omits unknown throughput and metrics for a Python task without counts", () => {
  render(<AttemptMetrics attempt={{...attempt, source_count: null, reject_count: null, cpu_seconds: null}} now={0} />);
  expect(screen.queryByText("Rows a second")).toBeNull();
  expect(screen.queryByText("Read")).toBeNull();
  expect(screen.queryByText("Rejected")).toBeNull();
});

it.each([[3, 9, null], [3, 1, null], [0, 10, null], [3, 10, "▲"], [3, 0, "▼"]])(
  "uses strict thresholds for median %s and value %s", (median, value, glyph) => {
    render(<MedianMark value={value} sample={{median, sample_size: 12}} format={String} />);
    if (glyph) {
      const mark = screen.getByRole("button");
      expect(mark).toHaveTextContent(glyph);
      fireEvent.focus(mark);
      expect(screen.getByRole("tooltip")).toHaveTextContent("× median");
    } else expect(screen.queryByRole("button")).toBeNull();
  },
);

const merged = {
  ...attempt, status: "SUCCESS", source_count: 1000, reject_count: 0, duplicate_count: 60,
  insert_count: 0, update_count: 302, delete_count: null, rows_written: 604,
} as AttemptView;

it("lists an SCD2 merge's parts under Read so they add up, with the closed versions", () => {
  render(<AttemptMetrics attempt={merged} action="SCD2_MERGE" now={0} />);
  for (const [label, value] of [["Read", "1,000"], ["Duplicates", "60"], ["Inserted", "0"], ["Updated", "302"],
    ["Unchanged", "638"], ["Deactivated", "302"], ["Written", "604"]] as const)
    expect(metric(label)).toBe(value);
  expect(screen.queryByRole("note")).toBeNull();
});

it("shows no Deactivated row for an SCD1 merge", () => {
  render(<AttemptMetrics attempt={merged} action="SCD1_MERGE" now={0} />);
  expect(metric("Unchanged")).toBe("638");
  expect(screen.queryByText("Deactivated")).toBeNull();
});

it("flags merge counts that exceed what was read", () => {
  render(<AttemptMetrics attempt={{ ...merged, insert_count: 700 }} action="SCD2_MERGE" now={0} />);
  expect(screen.getByRole("note")).toHaveTextContent("62 row(s) of Read are counted twice");
  expect(screen.queryByText("Unchanged")).toBeNull();
});

it("shows read, rejected and written for an append, and flags rows it lost", () => {
  const append = { ...attempt, status: "SUCCESS", source_count: 10, reject_count: 1, insert_count: 9, rows_written: 9 } as AttemptView;
  const { unmount } = render(<AttemptMetrics attempt={append} action="APPEND_TABLE" now={0} />);
  expect(metric("Written")).toBe("9");
  expect(screen.queryByText("Inserted")).toBeNull();
  expect(screen.queryByRole("note")).toBeNull();
  unmount();
  render(<AttemptMetrics attempt={{ ...append, rows_written: 8 }} action="APPEND_TABLE" now={0} />);
  expect(screen.getByRole("note")).toHaveTextContent("1 row(s) of Read are unaccounted for");
});

it("lists per-attempt load rule counts with commas including TRIM and SET_NULL, and hides when empty", () => {
  const { unmount } = render(<AttemptMetrics attempt={{ ...attempt, load_rule_counts: [] }} now={0} />);
  expect(screen.queryByRole("table", { name: "Load rule counts" })).toBeNull();
  unmount();
  render(
    <AttemptMetrics
      attempt={{
        ...attempt,
        load_rule_counts: [
          { problem: "BAD_DATE", column_name: "order_date", action: "REJECT", row_count: 1234 },
          { problem: "TEXT_TOO_LONG", column_name: "city", action: "TRIM", row_count: 56 },
          { problem: "BAD_NUMBER", column_name: "amount", action: "SET_NULL", row_count: 7 },
        ],
      }}
      now={0}
    />,
  );
  const table = screen.getByRole("table", { name: "Load rule counts" });
  expect(table).toHaveTextContent("BAD_DATE");
  expect(table).toHaveTextContent("order_date");
  expect(table).toHaveTextContent("REJECT");
  expect(table).toHaveTextContent("1,234");
  expect(table).toHaveTextContent("TRIM");
  expect(table).toHaveTextContent("56");
  expect(table).toHaveTextContent("SET_NULL");
});
