import { Disclosure, DisclosureSummary } from "@/components/dropdown";
import { AttemptMetrics } from "@/components/attempt-triage";
import { useInfiniteQuery } from "@tanstack/react-query";
import { When, useNow } from "@/components/when";
import { Download } from "lucide-react";
import * as React from "react";
import { Fact, FactList, Loading, Notice, SelectField } from "@/components/common";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { unavailableAction, useActionAvailability } from "@/hooks";
import { ApiError, getJson, getText, project } from "@/lib/api";
import { downloadFile } from "@/lib/download";
import { cn } from "@/lib/utils";
import { words } from "@/lib/labels";
import type { AttemptError, AttemptView, LogCursor, LogEventsView, LogSeverity } from "@/lib/types";

const evidence = (kind: string | null, actor: string | null, reason: string | null) =>
  kind ? [words(kind), actor, reason].filter(Boolean).join(" · ") : null;
export const LIVE = new Set(["QUEUED", "CLAIMED", "RUNNING"]);
const LEVELS: [string, string][] = [["", "All levels"], ["ERROR", "Errors"], ["WARNING", "Warnings"], ["INFO", "Info"], ["DEBUG", "Debug"], ["UNKNOWN", "Unknown"]];
const SEVERITY_CLASS: Partial<Record<LogSeverity, string>> = { ERROR: "text-bad", WARNING: "text-warn" };
/** Each line's level as its column shows it; a line with no recognised level leaves the cell empty. */
const LEVEL_LABEL: Partial<Record<LogSeverity, string>> = { ERROR: "Error", WARNING: "Warn", INFO: "Info", DEBUG: "Debug" };
type Window = Pick<LogEventsView, "window"> & LogCursor;
const TAIL: Window = { window: "TAIL", offset: 0, line: 1 };
/** Where a log opens instead of its end: a recorded position, or its step timings. */
export type LogJump = { at: LogCursor } | "timings";

/** A line link is the event's cursor, so opening it reads one window around that line. */
function linkedCursor(attemptId: number): LogCursor | null {
  const match = new RegExp(`^#attempt-${attemptId}-at-(\\d+)-(\\d+)$`).exec(window.location.hash);
  return match ? { offset: Number(match[1]), line: Number(match[2]) } : null;
}

function recordedError(error: AttemptError | null | undefined): LogCursor | null {
  const located = error && (error.state === "LIVE" || error.state === "ARCHIVED");
  return located && error.offset != null && error.line != null ? { offset: error.offset, line: error.line } : null;
}

/**
 * An attempt's log as events, one window at a time: its end by default, a recorded position when opened from one,
 * and matching events from the start while a filter is set. Earlier and later windows load on request.
 */
/** Whether at least a few lines of `element` are on screen. */
const showing = (element: Element) => {
  const box = element.getBoundingClientRect();
  return box.top < window.innerHeight - 48 && box.bottom > 48;
};

export function AttemptLog({ code, attempt, open = false, embedded = false, jumpToError = false, revealError = false, jump }: {
  code: string; attempt: Pick<AttemptView, "attempt_id" | "attempt_number" | "status"> & { first_error?: AttemptError | null };
  open?: boolean; embedded?: boolean; jumpToError?: boolean; revealError?: boolean; jump?: LogJump;
}) {
  const id = attempt.attempt_id;
  const [shown, setShown] = React.useState(open);
  const availability = useActionAvailability(code, undefined, true, { attempt_id: id });
  const logReason = unavailableAction(availability, "/attempts/{attempt_id}/log/events", "GET") ?? unavailableAction(availability, "/attempts/{attempt_id}/log", "GET");
  const visible = shown && (!logReason || (embedded && availability.isSuccess));
  const recorded = recordedError(attempt.first_error);
  const opened = jump && jump !== "timings" ? jump.at : linkedCursor(id) ?? (jumpToError ? recorded : null);
  const [start, setStart] = React.useState<Window>(opened ? { window: "AROUND", ...opened } : TAIL);
  const [focusAt, setFocusAt] = React.useState<LogCursor | null>(opened);
  const [level, setLevel] = React.useState("");
  const [timed, setTimed] = React.useState(jump === "timings");
  const [find, setFind] = React.useState("");
  const [needle, setNeedle] = React.useState("");
  React.useEffect(() => {
    const timer = setTimeout(() => setNeedle(find.trim()), 300);
    return () => clearTimeout(timer);
  }, [find]);
  const filtered = Boolean(level || needle || timed);
  // A filter reads forward from the log's start; without one the log opens at its end or at the chosen position.
  const first: Window = filtered && start.window === "TAIL" ? { window: "AFTER", offset: 0, line: 1 } : start;
  const filters = { severity: level ? [level] : undefined, find: needle || undefined, timed: timed || undefined };
  const live = LIVE.has(attempt.status);
  const [follow, setFollow] = React.useState(!opened && live);
  const [wrap, setWrap] = React.useState(true);
  const log = useInfiniteQuery({
    queryKey: ["log-events", code, id, attempt.status, first, filters],
    queryFn: ({ pageParam }) => getJson<LogEventsView>(`${project(code)}/attempts/${id}/log/events`, { ...pageParam, ...filters }),
    initialPageParam: first,
    getNextPageParam: (page): Window | undefined => (page.later ? { window: "AFTER", ...page.later } : undefined),
    getPreviousPageParam: (page): Window | undefined => (page.earlier ? { window: "BEFORE", ...page.earlier } : undefined),
    enabled: visible,
    refetchInterval: live && follow && !filtered ? 3_000 : false,
  });
  const pages = log.data?.pages ?? [];
  const events = pages.flatMap((page) => page.events);
  const expired = pages[0]?.expired_on;
  const [match, setMatch] = React.useState<number | null>(null);
  const box = React.useRef<HTMLDivElement>(null);
  const scrollTo = React.useCallback((offset: number) => {
    const node = box.current?.querySelector(`[data-offset="${offset}"]`);
    if (!box.current || !node) return false;
    box.current.scrollTop += node.getBoundingClientRect().top - box.current.getBoundingClientRect().top - box.current.clientHeight / 2;
    return true;
  }, []);
  function refilter(change: () => void) {
    change();
    setStart(TAIL);
    setFocusAt(null);
    setMatch(null);
  }
  function openFirstError() {
    setFollow(false);
    setMatch(null);
    if (!recorded) {
      refilter(() => { setLevel("ERROR"); setFind(""); setNeedle(""); setTimed(false); });
      return;
    }
    setLevel(""); setFind(""); setNeedle(""); setTimed(false);
    setStart({ window: "AROUND", ...recorded });
    setFocusAt(recorded);
  }
  function moveMatch(direction: number) {
    const index = events.findIndex((event) => event.offset === match);
    const next = events.at((index < 0 ? (direction > 0 ? 0 : -1) : index + direction + events.length) % events.length);
    if (!next) return;
    setMatch(next.offset);
    scrollTo(next.offset);
  }
  React.useEffect(() => {
    if (follow && box.current && !filtered) box.current.scrollTop = box.current.scrollHeight;
  }, [follow, log.data, filtered]);
  // A chosen try or failure brings its log into view once, with or without a recorded error position.
  const revealed = React.useRef(false);
  React.useEffect(() => {
    if (!log.isSuccess) return;
    if (focusAt && !scrollTo(focusAt.offset)) return;
    if (focusAt && (jump || linkedCursor(id))) box.current?.focus();
    // Only a log that is out of sight is scrolled to: one already showing stays put, so the task's heading and
    // tabs above it stay in view.
    else if (revealError && !revealed.current && box.current && !showing(box.current))
      box.current.scrollIntoView({ block: "nearest" });
    revealed.current = true;
  }, [focusAt, log.isSuccess, scrollTo, jump, revealError, id]);
  const errorLabel = filtered && recorded ? "Clear filters and go to first error" : "First error";
  // The Source filter narrows the events already read, by the part of the engine that wrote them.
  const [source, setSource] = React.useState("");
  const sources = React.useMemo(() => [...new Set(events.map((event) => event.logger).filter((name): name is string => !!name))].sort(), [events]);
  const rows = source ? events.filter((event) => event.logger === source) : events;
  const firstEvent = events[0];
  const lastEvent = events.at(-1);
  const range = firstEvent && lastEvent ? `lines ${firstEvent.line}–${lastEvent.line + lastEvent.lines - 1}` : "";
  const scanned = pages.at(-1)?.later?.line;
  return (
    <div className={cn("grid gap-2", embedded && "lg:flex lg:min-h-0 lg:flex-1 lg:flex-col lg:[&>*:not(pre)]:shrink-0")}>
      <div className="flex flex-wrap items-center gap-3">
        {embedded && !logReason ? null : (
          <Button size="sm" className="w-fit" unavailableReason={logReason} onClick={() => setShown(!shown)} aria-expanded={visible}>
            {visible ? "Hide log" : "Show log"}
          </Button>
        )}
        {visible && log.isSuccess && !expired ? (
          <>
            <input type="search" aria-label="Find in log" placeholder="Find in log" value={find} onChange={(event) => { const value = event.target.value; refilter(() => setFind(value)); }} className="h-control w-44 rounded-md border border-border-strong bg-surface px-2 text-xs" />
            {needle ? <>
              <span className="text-xs text-muted">{events.length}{log.hasNextPage ? "+" : ""} matching {events.length === 1 && !log.hasNextPage ? "event" : "events"}</span>
              <Button size="sm" disabled={!events.length} onClick={() => moveMatch(-1)}>Previous match</Button>
              <Button size="sm" disabled={!events.length} onClick={() => moveMatch(1)}>Next match</Button>
            </> : null}
            <SelectField compact label="Level" value={level} onChange={(value) => refilter(() => setLevel(value))}>
              {LEVELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </SelectField>
            {sources.length > 1 ? (
              <SelectField compact label="Source" value={source} onChange={setSource}>
                <option value="">All sources</option>
                {sources.map((name) => <option key={name} value={name}>{shortSource(name)}</option>)}
              </SelectField>
            ) : null}
            <label className="flex items-center gap-1.5 text-xs text-muted">
              <input type="checkbox" checked={timed} onChange={(event) => { const value = event.target.checked; refilter(() => setTimed(value)); }} /> Step timings
            </label>
            <Button size="sm" disabled={!recorded && level === "ERROR" && !needle && !timed} onClick={openFirstError}>{errorLabel}</Button>
            <Button size="sm" onClick={() => void getText(`${project(code)}/attempts/${id}/log`).then((text) => downloadFile(`attempt-${id}.log`, text, "text/plain;charset=utf-8"))}>
              <Download className="size-4" aria-hidden /> Download log
            </Button>
            <label className="flex items-center gap-1.5 text-xs text-muted">
              <input type="checkbox" checked={wrap} onChange={(event) => setWrap(event.target.checked)} /> Wrap lines
            </label>
            {live ? <label className="flex items-center gap-1.5 text-xs text-muted">
              <input type="checkbox" checked={follow} onChange={(event) => setFollow(event.target.checked)} /> Follow
            </label> : null}
          </>
        ) : null}
      </div>
      {visible && log.isPending ? <Loading what="log" /> : null}
      {visible && log.isError ? live && log.error instanceof ApiError && log.error.status === 404
        ? <p className="text-sm text-muted">Waiting for the first stored log.</p>
        : <div className="grid justify-items-start gap-2"><Notice>Attempt {attempt.attempt_number} log could not be read: {log.error.message}</Notice><Button size="sm" onClick={() => void log.refetch()}>Retry</Button></div> : null}
      {visible && expired ? <p className="m-0 text-sm text-muted">Attempt {attempt.attempt_number} log expired on {expired}.</p> : null}
      {visible && log.isSuccess && !expired ? (
        <>
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
            {log.hasPreviousPage ? <Button size="sm" disabled={log.isFetchingPreviousPage} onClick={() => void log.fetchPreviousPage()}>Load earlier</Button> : null}
            <span>{!events.length ? (filtered ? (log.hasNextPage ? `No matching events through line ${scanned ? scanned - 1 : 1} yet.` : "No matching events.") : "The log is empty.")
              : filtered ? `${events.length} matching ${events.length === 1 ? "event" : "events"}, ${range}` : `Showing ${range}`}</span>
          </div>
          {events.length ? <div ref={box} tabIndex={0} role="region" aria-label="Attempt log" className={cn("rounded-sm border border-border bg-surface-2 text-xs", "max-h-96 overflow-auto overscroll-contain", embedded && "lg:max-h-none lg:min-h-0 lg:flex-1")}>
            <table className={cn("w-full border-separate border-spacing-0 font-mono leading-5", wrap ? "table-fixed" : "w-max")}>
              <thead className="sticky top-0 z-10 bg-surface-2 text-left font-sans text-[11px] text-muted">
                <tr>{COLUMNS.map(([name, width]) => <th key={name} scope="col" className={cn("border-b border-border px-2 py-1 font-medium", width)}>{name}</th>)}</tr>
              </thead>
              <tbody>
                {rows.map((event) => {
                  const [first = "", ...more] = event.text.split("\n");
                  return (
                    <tr key={event.offset} data-offset={event.offset} id={`attempt-${id}-line-${event.line}`} className={cn("align-top", (match === event.offset || focusAt?.offset === event.offset) && "bg-surface")}>
                      <td className="px-2 text-muted" title={event.time ?? undefined}><a className="hover:underline" href={`#attempt-${id}-at-${event.offset}-${event.line}`} aria-label={`Line ${event.line}`}>{event.line}</a></td>
                      <td className="px-2 text-muted max-sm:hidden" title={event.time ?? undefined}>{clockOf(event.time)}</td>
                      <td className="px-2">{LEVEL_LABEL[event.severity] ? <span className={cn("rounded-sm px-1 font-sans font-medium", SEVERITY_CLASS[event.severity] ?? "text-muted")}>{LEVEL_LABEL[event.severity]}</span> : null}</td>
                      <td className="truncate px-2 text-muted max-sm:hidden" title={event.logger ?? undefined}>{event.logger ? shortSource(event.logger) : ""}</td>
                      <td className={cn("px-2", wrap ? "whitespace-pre-wrap break-words" : "whitespace-pre", SEVERITY_CLASS[event.severity])}>{[messageOf(first, event.logger), ...more].join("\n") || " "}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div> : null}
          {log.hasNextPage ? <Button size="sm" className="w-fit" disabled={log.isFetchingNextPage} onClick={() => void log.fetchNextPage()}>Load more</Button> : null}
        </>
      ) : null}
    </div>
  );
}

/** The log table's columns and widths; a phone keeps line, level and message (a line's time is its hover text). */
const COLUMNS: [string, string][] = [
  ["Line", "w-14"], ["Time", "w-28 max-sm:hidden"], ["Level", "w-16"], ["Source", "w-32 max-sm:hidden"], ["Message", ""],
];

/** The part of the engine a log line came from, without the package path: "etl_craft.handlers.task_log" is "task_log". */
export const shortSource = (logger: string) => logger.split(".").at(-1) ?? logger;

/** A line's time of day to the millisecond; the date is the attempt's. */
const clockOf = (time: string | null) => time?.match(/\d\d:\d\d:\d\d[.,]\d{3}/)?.[0]?.replace(",", ".") ?? "";

/** A line's message: its text after the time, level and logger the other columns show. */
export const messageOf = (line: string, logger: string | null) => {
  if (!logger) return line;
  const at = line.indexOf(logger);
  if (at < 0) return line;
  return line.slice(at + logger.length).replace(/^(\s*\[[^\]]*\])?:?\s?/, "");
};

/** Raw failure diagnostics belong behind the same disclosure on lists and attempt pages. */
export function FailureDetails({ failure, children }: { failure: { failure_class: string | null; failure_source?: string | null; failure_code?: string | null }; children?: React.ReactNode }) {
  return <Disclosure className="text-[13px]">
    <DisclosureSummary className="w-fit cursor-pointer text-xs font-medium text-muted hover:text-fg">Process details</DisclosureSummary>
    <FactList className="mt-3 gap-3 sm:grid-cols-3">
      {failure.failure_class && failure.failure_class !== "UNKNOWN" ? <Fact label="Failure classification">{failure.failure_class}</Fact> : null}
      {failure.failure_source ? <Fact label="Failure source">{failure.failure_source}</Fact> : null}
      {failure.failure_code ? <Fact label="Failure code">{failure.failure_code}</Fact> : null}
    </FactList>
    {children}
  </Disclosure>;
}

/** Everything recorded about one attempt: who ran it, when, what it wrote, how it ended, and its log. */
export function AttemptDetails({ code, attempt, heading, showLog = false, hideLog = false }: { code: string; attempt: AttemptView; heading?: React.ReactNode; showLog?: boolean; hideLog?: boolean }) {
  const now = useNow();
  const failed = ["FAILED", "TIMED_OUT", "LOST", "ABORTED"].includes(attempt.status);
  return (
    <section className="grid gap-3" aria-label={`Attempt ${attempt.attempt_number}`}>
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="m-0 text-sm font-semibold">{heading ?? `Attempt ${attempt.attempt_number}`}</h3>
        <StatusBadge status={attempt.status} />
      </div>
      {failed && attempt.error_message ? <Notice mono>{attempt.error_message}</Notice> : null}
      <FactList className="gap-3 sm:grid-cols-4 lg:grid-cols-4">
        {attempt.started_at ? <Fact label="Started"><When iso={attempt.started_at} now={Math.max(now, Date.parse(attempt.started_at))} /></Fact> : null}
        {attempt.ended_at ? <Fact label="Ended"><When iso={attempt.ended_at} /></Fact> : null}
        {attempt.watermark_to ? (
          <Fact label="Watermark">
            <span className="break-all">{attempt.watermark_from ?? "start"} → {attempt.watermark_to}</span>
          </Fact>
        ) : null}
      </FactList>
      {hideLog ? null : <AttemptMetrics attempt={attempt} now={now} />}
      {failed ? <FailureDetails failure={attempt}>
        <FactList className="mt-3 gap-3 sm:grid-cols-4 lg:grid-cols-4">
          <Fact label="Attempt id">{attempt.attempt_id}</Fact>
          {attempt.queued_at ? <Fact label="Queued"><When iso={attempt.queued_at} /></Fact> : null}
          {attempt.owner_id ? <Fact label="Agent">{attempt.owner_id}</Fact> : null}
          {attempt.host ? <Fact label="Host"><span className="break-all">{attempt.host}{attempt.pid ? ` · PID ${attempt.pid}` : ""}</span></Fact> : null}
          {attempt.exit_code !== null ? <Fact label="Exit code">{attempt.exit_code}</Fact> : null}
          {attempt.retry_on ? <Fact label="Retries on">{words(attempt.retry_on).toLowerCase()}</Fact> : null}
          {attempt.process_evidence_kind ? <Fact label="How the process ended">{evidence(attempt.process_evidence_kind, attempt.process_evidence_actor, attempt.process_evidence_reason)}</Fact> : null}
          {attempt.query_evidence_kind ? <Fact label="How the query ended">{evidence(attempt.query_evidence_kind, attempt.query_evidence_actor, attempt.query_evidence_reason)}</Fact> : null}
        </FactList>
      </FailureDetails> : null}
      {hideLog ? null : attempt.log_path || LIVE.has(attempt.status) ? <AttemptLog code={code} attempt={attempt} open={showLog} /> : <p className="m-0 text-[13px] text-muted">No log was recorded for this attempt.</p>}
    </section>
  );
}
