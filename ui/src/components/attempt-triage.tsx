import { useActionReason } from "@/components/action-reason";
import { cn } from "@/lib/utils";
import { Fact, FactList } from "@/components/common";
import { Table, Td, Th } from "@/components/ui/table";
import { isFailure } from "@/components/status";
import { formatSeconds } from "@/lib/format";
import type { AttemptView, LogCursor, MetricMedian } from "@/lib/types";

const number = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
/** A count in full with thousands separators (1,234,567), never abbreviated. */
export const exactCount = (value: number): string => number.format(value);
export const memory = (bytes: number) => `${number.format(bytes / 1_048_576)} MiB`;
export const cores = (value: number) => `${new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 }).format(value)} cores`;
export const interval = (start?: string | null, end?: string | null) =>
  start && end ? Math.max(0, (Date.parse(end) - Date.parse(start)) / 1000) : null;
export const executionSeconds = (attempt: Pick<AttemptView, "started_at" | "ended_at" | "status">, now: string) =>
  interval(attempt.started_at, attempt.ended_at ?? (attempt.status === "RUNNING" ? now : null));
export const perSecond = (value: number | null | undefined, duration: number | null) =>
  value != null && duration != null && duration > 0 ? value / duration : null;

export function MedianMark({ value, sample, format }: { value: number; sample?: MetricMedian; format: (value: number) => string }) {
  const median = sample?.median;
  const mark = median != null && median > 0 ? value > 3 * median ? "▲" : value < median / 3 ? "▼" : null : null;
  const tooltip = useActionReason(mark && median ? `${new Intl.NumberFormat("en-GB", { maximumSignificantDigits: 3 }).format(value / median)}× median` : undefined);
  return <span className="inline-flex flex-wrap items-baseline gap-x-1 tabular-nums">
    <span>{format(value)}</span>
    {mark ? <button type="button" className="hit-target relative text-warn" {...tooltip.anchor} onClick={tooltip.show} aria-label={mark === "▲" ? "Above three times the median" : "Below one third of the median"}>{mark}</button> : null}
    {sample ? <small className="whitespace-nowrap text-muted">med {median == null ? "—" : format(median)}, n={sample.sample_size}</small> : null}
    {tooltip.annotation}
  </span>;
}

type Count = { key: string; label: string; value: number | null | undefined; part?: boolean; hint: string };

/** The counts an attempt's action reports, its parts indented under Read, and the rows Read leaves unaccounted. */
export function attemptCounts(attempt: AttemptView, action?: string): { rows: Count[]; gap: number | null } {
  const merge = action === "SCD1_MERGE" || action === "SCD2_MERGE";
  const known = (...values: (number | null | undefined)[]) => values.every(value => value != null);
  const { source_count: read, reject_count: rejected, duplicate_count: duplicates, insert_count: inserted, update_count: updated } = attempt;
  const accounted = merge ? null : (attempt.rows_written ?? 0) + (rejected ?? 0);
  const unchanged = merge && known(read, inserted, updated)
    ? read! - (rejected ?? 0) - (duplicates ?? 0) - inserted! - updated! : null;
  const rows: Count[] = [
    { key: "source_count", label: "Read", value: read, hint: "Rows the task's source returned" },
    { key: "reject_count", label: "Rejected", value: rejected, part: true, hint: "Rows that failed a REJECT rule, set aside in the target's rejects table" },
    { key: "duplicate_count", label: "Duplicates", value: duplicates, part: true, hint: "Extra copies of a key, dropped by MERGE_DEDUPE_ORDER" },
    ...merge ? [
      { key: "insert_count", label: "Inserted", value: inserted, part: true, hint: "New keys" },
      { key: "update_count", label: "Updated", value: updated, part: true, hint: "Keys whose compared values changed" },
      { key: "unchanged", label: "Unchanged", value: unchanged != null && unchanged >= 0 ? unchanged : null, part: true, hint: "Keys identical to what is stored; nothing written" },
    ] : [],
    ...action === "SCD2_MERGE" ? [{ key: "deactivated", label: "Deactivated", value: updated, hint: "Previous versions closed: one per updated key" }] : [],
    { key: "delete_count", label: "Deleted", value: attempt.delete_count, hint: "Rows deleted or flagged deleted" },
    { key: "rows_written", label: "Written", value: attempt.rows_written, hint: action === "SCD2_MERGE" ? "Every row written: inserted, updated and deactivated" : merge ? "Inserted plus updated" : "Rows written to the target" },
  ];
  const gap = merge
    ? unchanged != null && unchanged < 0 ? unchanged : null
    : read != null && attempt.rows_written != null && attempt.delete_count == null && accounted !== read ? read - accounted! : null;
  return { rows: rows.filter(row => row.value != null), gap };
}

export function AttemptMetrics({ attempt, action, now, onTimings, onRejects }: {
  attempt: AttemptView; action?: string; now: number; onTimings?: () => void; onRejects?: () => void;
}) {
  const duration = executionSeconds(attempt, new Date(now).toISOString());
  const { rows, gap } = attemptCounts(attempt, action);
  const ruleCounts = attempt.load_rule_counts ?? [];
  const facts = [
    ...rows.map(row => ({ ...row, format: exactCount })),
    { key: "queue_seconds", label: "Queue time", value: interval(attempt.queued_at, attempt.started_at), format: formatSeconds, part: false, hint: "From queued to started" },
    { key: "duration_seconds", label: "Execution time", value: duration, format: formatSeconds, part: false, hint: "From started to ended" },
    { key: "rows_per_second", label: "Rows a second", value: perSecond(attempt.source_count, duration), format: exactCount, part: false, hint: "Read divided by execution time" },
    { key: "peak_rss_bytes", label: "Peak memory", value: attempt.peak_rss_bytes, format: memory, part: false, hint: "Largest resident memory of the task process" },
    { key: "average_cores", label: "CPU", value: perSecond(attempt.cpu_seconds, interval(attempt.started_at, attempt.ended_at)), format: cores, part: false, hint: "CPU seconds divided by execution seconds" },
  ].filter(({ value }) => value != null);
  if (!facts.length && !ruleCounts.length) return null;
  const counted = new Set(rows.map(row => row.key));
  const list = (items: typeof facts) => items.map(({ key, label, value, format, hint }) => value == null ? null :
    <Fact key={key} label={label} hint={hint}>{key === "reject_count" && value > 0 && onRejects
      ? <button type="button" className="text-accent hover:underline" aria-label={`Reject breakdown for ${format(value)} rows`} onClick={onRejects}>{format(value)}</button>
      : format(value)}</Fact>);
  const strip = "flex flex-wrap gap-x-5 gap-y-2";
  const counts = facts.filter(({ key }) => counted.has(key)), ran = facts.filter(({ key }) => !counted.has(key));
  // One line that wraps: the counts, then (after a divider) how the try ran.
  return <section aria-label="Metrics" className="grid min-w-0 gap-2 rounded-md border border-border bg-surface-2 px-3 py-2">
    {facts.length ? <div className={strip}>
      {counts.length ? <FactList className={strip}>{list(counts)}</FactList> : null}
      {ran.length ? <FactList className={cn(strip, counts.length && "border-l border-border pl-5")}>{list(ran)}</FactList> : null}
    </div> : null}
    {ruleCounts.length ? <div className="grid gap-1 border-t border-border pt-2">
      <h3 className="m-0 text-xs font-medium text-muted">Load rules</h3>
      <Table unwrapped aria-label="Load rule counts" className="stacked-table text-xs">
        <thead>
          <tr>
            <Th scope="col">Problem</Th>
            <Th scope="col">Column</Th>
            <Th scope="col">Action</Th>
            <Th scope="col" className="text-right">Rows</Th>
          </tr>
        </thead>
        <tbody>
          {ruleCounts.map(item => <tr key={`${item.problem}:${item.column_name}:${item.action}`}>
            <Td data-label="Problem">{item.problem}</Td>
            <Td data-label="Column">{item.column_name}</Td>
            <Td data-label="Action">{item.action}</Td>
            <Td data-label="Rows" className="sm:text-right tabular-nums">{exactCount(item.row_count)}</Td>
          </tr>)}
        </tbody>
      </Table>
    </div> : null}
    {gap != null ? <p role="note" className="text-xs text-warn">⚠ Counts do not add up: {exactCount(Math.abs(gap))} row(s) of Read are {gap > 0 ? "unaccounted for" : "counted twice"}.</p> : null}
    {onTimings ? <button type="button" className="w-fit text-left text-xs text-accent hover:underline" onClick={onTimings}>Step timings in log</button> : null}
  </section>;
}

type FailureAttempt = Pick<AttemptView, "attempt_number" | "status" | "failure_code" | "first_error" | "last_error" | "error_message"> & { exit_name?: string | null };

export function FailureSummary({ attempt, onLine, compact = false }: {
  attempt: FailureAttempt; onLine?: (at: LogCursor) => void; compact?: boolean;
}) {
  if (!isFailure(attempt.status)) return null;
  const code = attempt.last_error?.event.exit_code ?? attempt.first_error?.event.exit_code ?? attempt.exit_name;
  const codes = <>{code ? <span>ExitCode {code}</span> : null}{attempt.failure_code ? <span>Native code {attempt.failure_code}</span> : null}</>;
  if (compact) return codes;
  const errors = [attempt.first_error, attempt.last_error];
  const fields = [
    { label: "Step", values: errors.map(error => error?.event.step) },
    { label: "Error class", values: errors.map(error => error?.event.error_class) },
    { label: "ExitCode", values: errors.map(error => error?.event.exit_code ?? attempt.exit_name) },
    { label: "Native code", values: errors.map(() => attempt.failure_code) },
    { label: "Failure class", values: errors.map(error => error?.event.failure_class) },
    { label: "Message", values: errors.map((error, index) => error?.text ?? (index === 0 ? attempt.error_message?.split("\n")[0] : null)) },
    { label: "Log", values: errors.map((error, index) => {
      if (!error) return `${index === 0 ? "First" : "Last"} error was not recorded for try ${attempt.attempt_number}.`;
      const line = error.state === "LIVE" || error.state === "ARCHIVED" ? error.line : null;
      const at = line != null && error.offset != null ? { offset: error.offset, line } : null;
      return <>
        {error.state === "ARCHIVED" ? <span className="block">Archived log</span> : null}
        {error.message}
        {at && onLine ? <button type="button" className="text-left text-accent hover:underline" aria-label={`Go to line ${at.line} for ${index === 0 ? "first" : "last"} error`} onClick={() => onLine(at)}>Go to line {at.line}</button> : null}
      </>;
    }) },
  ];
  return <section aria-label="Failure summary" className="grid gap-2 rounded-md border border-bad bg-surface p-2">
    <strong className="text-sm text-bad">× Failure summary</strong>
    <Table unwrapped aria-label="First and last error" className="stacked-table evidence-table table-fixed">
      <colgroup><col className="w-1/4" /><col /><col /></colgroup>
      <thead><tr><Th scope="col">Field</Th><Th scope="col">First error</Th><Th scope="col">Last error</Th></tr></thead>
      <tbody>{fields.filter(({ values }) => values.some(value => value != null)).map(({ label, values }) => <tr key={label}>
        <th scope="row" className="text-left font-medium">{label}</th>
        <Td data-label="First error">{values[0] ?? "—"}</Td>
        <Td data-label="Last error">{values[1] ?? "—"}</Td>
      </tr>)}</tbody>
    </Table>
  </section>;
}
