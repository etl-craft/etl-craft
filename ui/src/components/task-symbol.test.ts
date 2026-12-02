import { describe, expect, it } from "vitest";
import { kindSymbol, tagHue, taskHue } from "@/components/task-symbol";
import { environmentHue } from "@/lib/environment";

describe("kind accents", () => {
  it("names each task kind and gives it the hue of what it does", () => {
    expect(kindSymbol("SQL", "append_table").label).toBe("Append");
    expect(kindSymbol("PYTHON", "INGESTION").label).toBe("Python ingestion");
    expect(taskHue("PYTHON", "INGESTION")).toBe("var(--mark-in)");
    expect(taskHue("EVENT_WAIT")).toBe("var(--mark-in)");
    expect(taskHue("SQL", "SCD2_MERGE")).toBe("var(--mark-mid)");
    expect(taskHue("BUSINESS_RULES")).toBe("var(--mark-filter)");
    expect(taskHue("ALERT")).toBe("var(--mark-out)");
  });

  it("keeps a tag's hue the same everywhere and spreads tags across hues", () => {
    expect(tagHue("client:alpha")).toBe(tagHue("client:alpha"));
    const hues = new Set(["client:alpha", "client:beta", "client:gamma", "kind:ingestion", "kind:dm", "finance"].map(tagHue));
    expect(hues.size).toBeGreaterThan(2);
  });

  it("gives non-production environments a hue and leaves production and custom ones to their own rules", () => {
    expect(environmentHue({ type: "DEV", name: null })).toBe("var(--mark-mid)");
    expect(environmentHue({ type: "PROD", name: null })).toBeNull();
    expect(environmentHue({ type: "CUSTOM", name: "lab" })).toBeNull();
  });
});
