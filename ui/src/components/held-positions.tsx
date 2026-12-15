import { columnsOf, DataTable } from "@/components/data-table";
import { statusMeta } from "@/components/status";
import { When } from "@/components/when";
import type { HeldPosition, RunView } from "@/lib/types";

const KIND = { OFFSET: "Offset", EVENT_KEY: "Event key", EVENT_FILE: "Event file" } as const;

/** What a COMMIT_POSITIONS=RUN run holds, and whether the next run reads that range again. */
export function HeldPositions({ run }: { run: RunView }) {
  const rows = run.held_positions ?? [];
  if (!rows.length || !run.positions_state) return null;
  const notCommitted = run.positions_state === "NOT_COMMITTED";
  const text = {
    HELD: ["Source positions held until the run succeeds",
      "They commit when the run ends Success or Skipped. If it fails or is cancelled, the next run reads the same range again."],
    COMMITTED: ["Source positions committed", "The run's successful ending committed them."],
    NOT_COMMITTED: ["Source positions not committed",
      `The run ended ${statusMeta(run.status).label}, so these positions were not committed and the next run reads the same range again. Recovering this run first finishes its own batch; once a later run has read the range, recovery is refused.`],
  }[run.positions_state];
  return <section aria-label="Held source positions" className={`grid gap-2 rounded-md border p-3 ${notCommitted ? "border-warn bg-warn-bg" : "bg-surface"}`}>
    <h2 className={`m-0 text-sm font-semibold ${notCommitted ? "text-warn" : ""}`}>{text[0]}</h2>
    <p className="m-0 text-sm">{text[1]}</p>
    <DataTable label="Held source positions" data={rows} columns={columnsOf<HeldPosition>([
      { id: "task", header: "Task", value: (row) => row.task_code },
      { id: "kind", header: "Kind", value: (row) => row.offset_type ? `${KIND[row.kind]} (${row.offset_type})` : KIND[row.kind] },
      { id: "value", header: "Value", value: (row) => row.value, cell: (row) => row.value === null ? "—" : <code className="break-all">{row.value}</code> },
      { id: "held", header: "Held", value: (row) => row.held_at, cell: (row) => <When iso={row.held_at} /> },
    ])} />
  </section>;
}
