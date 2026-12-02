import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, useSearchParams } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { useStickyFilters } from "@/hooks";
import { filterKey, forgetFilters, readFilters } from "@/lib/sticky-filters";

const KEYS = ["status", "tag"] as const;
const key = filterKey("owner", "runs.demo");
function Page() {
  useStickyFilters("runs.demo", KEYS);
  const [params, setParams] = useSearchParams();
  return <><output>{params.toString()}</output><button type="button" onClick={() => setParams(new URLSearchParams(), { replace: true })}>Clear</button></>;
}

function open(at: string) {
  const client = new QueryClient();
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC" } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[at]}><Page /></MemoryRouter></QueryClientProvider>);
}

describe("sticky filters", () => {
  beforeEach(() => window.localStorage.clear());

  it("restores the filters last used on a page whose address names none", () => {
    window.localStorage.setItem(key, JSON.stringify([["status", "FAILED"], ["tag", "a"], ["tag", "b"]]));
    open("/runs");
    expect(screen.getByRole("status").textContent).toBe("status=FAILED&tag=a&tag=b");
  });

  it("lets an address that names a filter win, and remembers it", () => {
    window.localStorage.setItem(key, JSON.stringify([["status", "FAILED"]]));
    open("/runs?status=SUCCESS");
    expect(screen.getByRole("status").textContent).toBe("status=SUCCESS");
    expect(readFilters(key)).toEqual([["status", "SUCCESS"]]);
  });

  it("forgets filters cleared on the page, and every filter at sign-out", () => {
    open("/runs?tag=a");
    expect(readFilters(key)).toEqual([["tag", "a"]]);
    act(() => screen.getByRole("button", { name: "Clear" }).click());
    expect(readFilters(key)).toEqual([]);
    window.localStorage.setItem(key, JSON.stringify([["tag", "a"]]));
    window.localStorage.setItem("etl-craft.split.x", "0.3");
    forgetFilters();
    expect(window.localStorage.getItem(key)).toBeNull();
    expect(window.localStorage.getItem("etl-craft.split.x")).toBe("0.3");
  });
});
