import { describe, expect, it } from "vitest";
import { parseRunLog } from "@/components/run-log";

describe("the run log", () => {
  it("keeps every line, names unknown events in words and leaves out an absent actor", () => {
    const events = parseRunLog([
      "2026-12-03T14:39:46.375222Z RUN_STARTED              run=1 task=- actor=service:demo-host pipeline=SI_SETUP",
      "2026-12-03T14:39:47.077174Z TASK_ADMITTED            run=1 task=setup_ods actor=- attempt=1 owner=10",
      "2026-12-03T14:39:48.000000Z GATE_WAIT_OPENED         run=1 task=setup_ods actor=- upstream=SI_REFERENCE",
      "not a log line",
    ].join("\n"));
    expect(events.map((e) => [e.line, e.event, e.task, e.details])).toEqual([
      [1, "Run started", "", "actor=service:demo-host pipeline=SI_SETUP"],
      [2, "Task admitted", "setup_ods", "attempt=1 owner=10"],
      [3, "Gate wait opened", "setup_ods", "upstream=SI_REFERENCE"],
    ]);
  });
});
