import { QueryClient, QueryClientProvider, type UseQueryResult } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { AlertOutcome } from "@/components/alert-outcome";
import type { AlertState, Explanation } from "@/lib/types";

function shown(alert: AlertState) {
  const client = new QueryClient();
  client.setQueryData(["whoami", null], { name: "owner", role: "admin", settings: { timezone: "UTC", time_display: "UTC" } });
  const explanation = { data: { alert }, isSuccess: true, isPending: false, isError: false } as unknown as UseQueryResult<Explanation>;
  return render(<QueryClientProvider client={client}><MemoryRouter>
    <AlertOutcome code="demo" pipeline="P" task="notify" explanation={explanation} />
  </MemoryRouter></QueryClientProvider>);
}

describe("alert outcome", () => {
  it("shows what an end alert sent, on which channel and from which alert run, with no log tab", () => {
    shown({ condition: false, outcome: "SENT", reason: "ALERT_ON: FAILURE", deliveries: [
      { channel: "support_team", trigger: "FAILURE", status: "SENT", created_at: "2026-12-07T10:00:00+00:00", alert_run_id: 9 },
    ] });
    expect(screen.getByText("End alert · ALERT_ON: FAILURE")).toBeTruthy();
    expect(screen.getByText("support_team")).toBeTruthy();
    expect(screen.getByText("Sent")).toBeTruthy();
    expect(screen.queryByRole("tab")).toBeNull();
  });

  it("says why a condition alert sent nothing", () => {
    shown({ condition: true, outcome: "SKIPPED", reason: "Nothing was sent: condition [load.FAILED] is not met: load.FAILED=false.", deliveries: [] });
    expect(screen.getByText(/Condition alert · Nothing was sent: condition \[load.FAILED\] is not met/)).toBeTruthy();
  });
});
