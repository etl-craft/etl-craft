import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { ToastProvider } from "@/components/toast";
import { TokensTab, tokenState } from "./tokens";

const token = (id: number, kind: string, extra: object = {}) => ({
  token_id: id, name: `t${id}`, token_kind: kind, role: "service", created_at: "2026-12-01T00:00:00Z",
  created_by: "admin", expires_at: null, last_used_at: null, revoked_at: null, ...extra,
});

it("reads a token past its expiry as expired", () => {
  expect(tokenState(token(1, "ACCESS", { expires_at: "2026-12-01T01:00:00Z" }) as never, Date.parse("2026-12-02T00:00:00Z"))).toBe("EXPIRED");
  expect(tokenState(token(1, "ACCESS", { revoked_at: "2026-12-01T01:00:00Z" }) as never)).toBe("REVOKED");
  expect(tokenState(token(1, "SERVICE") as never)).toBe("ACTIVE");
});

it("hides task-attempt credentials until asked", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["whoami", null], { name: "reader", role: "admin", settings: { timezone: "UTC", time_display: "UTC", page_size: 25 } });
  client.setQueryData(["health"], { projects: [] });
  client.setQueryData(["action-availability", undefined, undefined, undefined], { actions: [] });
  client.setQueryData(["admin", "/api/v1/tokens", undefined], { tokens: [token(1, "SERVICE"), token(2, "ATTEMPT"), token(3, "ATTEMPT")] });
  render(<QueryClientProvider client={client}><MemoryRouter><ToastProvider><TokensTab /></ToastProvider></MemoryRouter></QueryClientProvider>);
  const table = await screen.findByRole("table");
  expect(within(table).getByText("t1")).toBeInTheDocument();
  expect(within(table).queryByText("t2")).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: "Show task-attempt credentials (2)" }));
  expect(await within(table).findByText("t2")).toBeInTheDocument();
});

it("opens with thousands of tokens without drawing them all or asking about each row", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["whoami", null], { name: "reader", role: "admin", settings: { timezone: "UTC", time_display: "UTC", page_size: 25 } });
  client.setQueryData(["health"], { projects: [] });
  client.setQueryData(["action-availability", undefined, undefined, undefined], { actions: [] });
  client.setQueryData(["admin", "/api/v1/tokens", undefined], { tokens: Array.from({ length: 2000 }, (_, i) => token(i + 1, "SERVICE")) });
  const asked = vi.spyOn(await import("@/lib/api"), "getJson");
  render(<QueryClientProvider client={client}><MemoryRouter><ToastProvider><TokensTab /></ToastProvider></MemoryRouter></QueryClientProvider>);
  const table = await screen.findByRole("table");
  expect(within(table).getAllByRole("row").length).toBeLessThanOrEqual(201);
  expect(asked.mock.calls.filter(([path]) => String(path).endsWith("/capabilities"))).toHaveLength(0);
});
