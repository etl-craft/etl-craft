import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as mount, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { HeldPositions } from "@/components/held-positions";
import type { HeldPosition, RunView } from "@/lib/types";

const held: HeldPosition[] = [
  { task_code: "land", kind: "OFFSET", value: "10", offset_type: "NUMBER", held_at: "2026-12-14T03:10:00Z" },
  { task_code: "objects", kind: "EVENT_FILE", value: "s3://landing/k1.json", offset_type: null, held_at: "2026-12-14T03:11:00Z" },
];

const render = (ui: ReactElement) => mount(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

const run = (status: string, positions_state: RunView["positions_state"], rows = held) =>
  ({ pipeline_code: "GAMMA", pipeline_run_id: 487, status, held_positions: rows, positions_state }) as RunView;

it("shows an active run's positions as held until the run succeeds", () => {
  render(<HeldPositions run={run("IN-PROGRESS", "HELD")} />);
  const panel = screen.getByRole("region", { name: "Held source positions" });
  expect(within(panel).getByRole("heading")).toHaveTextContent("Source positions held until the run succeeds");
  expect(within(panel).getByText("Offset (NUMBER)")).toBeInTheDocument();
  expect(within(panel).getByText("s3://landing/k1.json")).toBeInTheDocument();
});

it("says a failed run's positions were not committed and the next run reads the range again", () => {
  render(<HeldPositions run={run("FAILED", "NOT_COMMITTED")} />);
  const panel = screen.getByRole("region", { name: "Held source positions" });
  expect(within(panel).getByRole("heading")).toHaveTextContent("Source positions not committed");
  expect(panel).toHaveTextContent("so these positions were not committed and the next run reads the same range again");
  expect(panel).toHaveClass("border-warn");
});

it("says a successful run committed its positions", () => {
  render(<HeldPositions run={run("SUCCESS", "COMMITTED")} />);
  expect(screen.getByRole("heading")).toHaveTextContent("Source positions committed");
});

it("shows nothing for a run that holds no positions", () => {
  const { container } = render(<HeldPositions run={run("FAILED", null, [])} />);
  expect(container).toBeEmptyDOMElement();
});
