import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, postJson } from "@/lib/api";
import { impact, isOpenGap, type CatalogDoc, type CatalogGap } from "@/lib/catalog";
import { describeCron, elapsedSeconds, formatSeconds, relative, runSeconds } from "@/lib/format";

describe("a schedule in words", () => {
  it("describes the common shapes and leaves the rest to the expression", () => {
    expect(describeCron("*/15 * * * *")).toBe("Every 15 minutes");
    expect(describeCron("*/15 0-1,3-23 * * *")).toBe("Every 15 minutes, except hour 02");
    expect(describeCron("0 */6 * * *")).toBe("Every 6 hours");
    expect(describeCron("0 2 * * *")).toBe("Daily at 02:00");
    expect(describeCron("0 * * * *")).toBe("Every hour");
    expect(describeCron("0 9 * * 1")).toBeNull(); // a weekday needs the expression itself
    expect(describeCron(null)).toBeNull();
  });
});

describe("a time from now", () => {
  it("says how far, in the nearest unit, in either direction", () => {
    const now = Date.parse("2026-11-07T12:00:00Z");
    expect(relative("2026-11-07T14:14:00Z", now)).toBe("in 2 h");
    expect(relative("2026-11-07T11:57:00Z", now)).toBe("3 min ago");
    expect(relative("2026-11-04T12:00:00Z", now)).toBe("3 d ago");
    expect(relative(null, now)).toBe("—");
  });
});

describe("the catalog's gaps and impact", () => {
  it("does not call a match, an unchecked or an undeclared comparison an open gap", () => {
    const gap = (state: string) => ({ state }) as CatalogGap;
    expect(["Matched", "Unchecked", "Not declared", "Expected before first deployment"].some((s) => isOpenGap(gap(s)))).toBe(false);
    expect(["Type mismatch", "Deployed only", "Lineage gap"].every((s) => isOpenGap(gap(s)))).toBe(true);
  });

  it("lists what is upstream and downstream with the steps and the task that makes the first one", () => {
    const doc = { table_edges: [{ source: "a", target: "b", task: "P.t1" }, { source: "b", target: "c", task: "P.t2" }, { source: "c", target: "d", task: "P.t3" }] } as unknown as CatalogDoc;
    const rows = impact(doc, "b", 4);
    expect(rows).toEqual([
      { table: "a", direction: "Upstream", steps: 1, task: "P.t1" },
      { table: "c", direction: "Downstream", steps: 1, task: "P.t2" },
      { table: "d", direction: "Downstream", steps: 2, task: "P.t3" },
    ]);
    expect(impact(doc, "b", 1, "down").map((r) => r.table)).toEqual(["c"]);
  });
});

describe("run addresses and durations", () => {
  it("writes every duration the same way", () => {
    expect(formatSeconds(45)).toBe("45s");
    expect(formatSeconds(126)).toBe("2m 06s");
    expect(formatSeconds(3900)).toBe("1h 05m");
  });
});

it("encodes complete run labels in workspace and nested run addresses", async () => {
  const { runPath, runBase, pipelineRunPath } = await import("@/lib/routes");
  const label = "SALES-2026-11-10 06:28:20-3";
  expect(runPath("default", "SALES", label, "load/orders")).toBe(runBase("default", "SALES", label) + "?task=load%2Forders");
  expect(pipelineRunPath("default", "SALES", label)).toContain("?run=" + encodeURIComponent(label));
  expect(runBase("default", "SALES", label)).toContain("/" + encodeURIComponent(label));
});

describe("a refusal that asks for confirmation", () => {
  afterEach(() => vi.unstubAllGlobals());
  const answer = (status: number, body: unknown) => vi.stubGlobal("fetch", async () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

  it("carries the targets the server asks to be confirmed", async () => {
    answer(428, { error: "ConfirmationRequiredError", message: "These targets would be emptied.", exit_code: 31, targets: ["mart.orders", 7, "mart.facts"] });
    const error = await postJson("/runs", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(428);
    expect((error as ApiError).targets).toEqual(["mart.orders", "mart.facts"]);
  });

  it("has no targets on any other failure", async () => {
    answer(409, { error: "RunStateError", message: "Another run is active." });
    const error = (await postJson("/runs", {}).catch((e: unknown) => e)) as ApiError;
    expect(error.targets).toEqual([]);
  });
});


describe("run durations", () => {
  it("count the time attempts ran, while elapsed keeps the clock span", () => {
    const run = { start_date: "2026-12-07T06:00:00Z", end_date: "2026-12-07T11:41:00Z", active_seconds: 100 };
    expect(runSeconds(run)).toBe(100);
    expect(elapsedSeconds(run)).toBe(20_460);
    expect(runSeconds({ start_date: run.start_date, end_date: run.end_date, waited_seconds: 60 })).toBe(20_400);
  });
});
