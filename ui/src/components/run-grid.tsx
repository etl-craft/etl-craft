import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { statusEntries, useLegend } from "@/components/legend";
import { AppLink as Link } from "@/components/navigation";
import { StatusMark, solidClass, statusMeta } from "@/components/status";
import { kindSymbol, taskHue } from "@/components/task-symbol";
import { useNow } from "@/components/when";
import { useTimezone } from "@/hooks";
import { formatSeconds, formatTime, runDuration, runSeconds } from "@/lib/format";
import { runPath } from "@/lib/routes";
import type { GridCell, RunView } from "@/lib/types";
import { cn } from "@/lib/utils";

export const DEFAULT_RUNS = 10;

/** The grid's first run on a page: the oldest page still fills the width with the oldest runs, once every run is loaded. */
export function gridStart(total: number, page: number, wanted: number, more: boolean): number {
  const start = page * wanted;
  return more ? start : Math.max(0, Math.min(start, total - wanted));
}
/** One run's column, in pixels. */
const COLUMN = 18;

function KindIcon({ kind }: { kind: { handler: string; detail: string | null } }) {
  const symbol = kindSymbol(kind.handler, kind.detail);
  const Icon = symbol.icon;
  return <Icon aria-label={symbol.label} role="img" className="size-3.5 shrink-0 self-center" style={{ color: taskHue(kind.handler, kind.detail) }} />;
}

const itemText = (cell: GridCell) =>
  `${cell.items_total.toLocaleString("en-GB")} work item${cell.items_total === 1 ? "" : "s"}${cell.items_failed ? `, ${cell.items_failed.toLocaleString("en-GB")} failed` : ""}`;

/** The selected run's column and the selected task's row are tinted; a task in a run is where they cross. */
const picked = "bg-[color-mix(in_oklab,var(--accent)_16%,var(--surface))]";

export function RunGrid({ code, pipeline, kinds, tasks, runs, cells, extra, selected, task, onSelect, onTask, onFit, bars = true }: {
  code: string; pipeline: string; tasks: string[]; runs: RunView[]; cells: GridCell[];
  /** Each task's handler and SQL action or script kind: its icon, in its kind's hue. */
  kinds?: Record<string, { handler: string; detail: string | null }>;
  extra?: RunView; selected?: number; task?: string | null;
  onSelect: (runId: number, taskCode?: string) => void; onTask: (taskCode: string) => void; bars?: boolean;
  /** Told how many run columns fit the grid's width whenever it changes (a pane dragged, a window resized). */
  onFit?: (runs: number) => void;
}) {
  const scroll = useRef<HTMLDivElement>(null);
  const legend = useLegend(statusEntries([...runs.flatMap(run => run.pending_waits?.some(wait => wait.task_code) ? [run.status, "WAITING"] : [run.status]), ...cells.map(cell => cell.status)]));
  useLayoutEffect(() => {
    const area = scroll.current;
    if (!area) return;
    // The newest runs stay in view as the grid resizes, unless someone scrolled back to older ones. Scrolls the grid
    // makes itself, and the browser clamping the position while the pane narrows, are not someone scrolling back.
    let pinned = true;
    let settling = 0;
    const follow = () => { if (!settling) pinned = area.scrollLeft + area.clientWidth >= area.scrollWidth - 1; };
    const end = () => {
      if (!pinned) return;
      cancelAnimationFrame(settling);
      area.scrollLeft = area.scrollWidth;
      settling = requestAnimationFrame(() => { area.scrollLeft = area.scrollWidth; settling = 0; });
    };
    end();
    area.addEventListener("scroll", follow, { passive: true });
    const observer = new ResizeObserver(end);
    observer.observe(area);
    return () => { observer.disconnect(); cancelAnimationFrame(settling); area.removeEventListener("scroll", follow); };
  }, [runs.length]);
  useLayoutEffect(() => {
    const area = scroll.current;
    if (!area || !onFit) return;
    const measure = () => {
      const column = area.querySelector<HTMLElement>("thead th");
      onFit(Math.max(1, Math.floor((area.clientWidth - (column?.offsetWidth ?? 176)) / COLUMN)));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(area);
    return () => observer.disconnect();
  }, [onFit]);
  const now = useNow();
  const timezone = useTimezone();
  const byRun = useMemo(() => new Map(cells.map((cell) => [JSON.stringify([cell.pipeline_run_id, cell.task_code]), cell])), [cells]);
  // A fan-out task shows how many work items its newest run with items recorded, like a mapped task.
  const fanOut = useMemo(() => {
    const newest = new Map<string, GridCell>();
    for (const cell of cells) {
      const known = newest.get(cell.task_code);
      if (cell.items_total > 0 && (!known || cell.pipeline_run_id > known.pipeline_run_id)) newest.set(cell.task_code, cell);
    }
    return newest;
  }, [cells]);
  // A fan-out task opens into one row per work item: each run's item status, or "not used".
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const itemKeys = useMemo(() => {
    const keys = new Map<string, Set<string>>();
    for (const cell of cells) for (const key of Object.keys(cell.items ?? {})) {
      if (!keys.has(cell.task_code)) keys.set(cell.task_code, new Set());
      keys.get(cell.task_code)!.add(key);
    }
    return new Map([...keys].map(([taskCode, set]) => [taskCode, [...set].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))]));
  }, [cells]);
  const toggle = (name: string) => setOpened((now) => {
    const next = new Set(now);
    if (next.has(name)) next.delete(name); else next.add(name);
    return next;
  });
  const shown = extra ? [...runs, extra].sort((a, b) => b.pipeline_run_id - a.pipeline_run_id).reverse() : [...runs].reverse();
  const durations = shown.map((run) => run.start_date
    ? runSeconds(run, now) ?? 0 : 0);
  const longest = Math.max(0, ...durations);
  return (
    <div tabIndex={0} className="relative flex h-full min-h-0 flex-col" onKeyDown={legend.onKeyDown}>
      {/* The key sits over the duration scale's empty corner instead of taking a row of its own. */}
      <div className="absolute right-2 top-1 z-30">{legend.button}</div>
      {legend.panel}
      <div ref={scroll} className="min-h-56 flex-1 overflow-auto scroll-pt-[100px]" data-scroll-area>
      <table aria-label="Run grid" className="w-max border-separate border-spacing-0 text-xs">
        <thead className="sticky top-0 z-20 bg-surface">
          <tr>
            <th scope="col" className="sticky left-0 z-10 min-w-32 whitespace-nowrap bg-surface px-2 text-left align-bottom">
              {bars && longest > 0 ? <div aria-label="Duration scale" className="grid h-[100px] content-between text-[10px] font-normal text-muted">
                <span>{formatSeconds(longest)}</span><span>{formatSeconds(longest / 2)}</span><span>0s</span>
              </div> : null}
              <span className="block h-5">Task</span>
            </th>
            {shown.map((run, index) => {
              const id = run.pipeline_run_id;
              const title = [`#${id}`, run.run_label, run.start_date && formatTime(run.start_date, timezone), runDuration(run, now), run.waited_seconds ? `waited ${formatSeconds(run.waited_seconds)} for events` : null].filter(Boolean).join(" · ");
              return <th scope="col" key={id} className={cn("w-[18px] min-w-[18px] p-0 align-bottom", id === selected && picked)}>
                <Link to={runPath(code, pipeline, id)} title={title} aria-label={`Run ${title}`}
                  aria-current={id === selected && !task ? "true" : undefined}
                  onClick={(event) => {
                    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    onSelect(id);
                  }}
                  className={cn("flex w-full flex-col items-center justify-end focus-visible:outline-accent", bars ? "h-[100px]" : "h-5")}>
                  {/* The bar's height is the run's duration against the longest loaded run; its number, time and duration are in the hover text. */}
                  {bars ? <span className={cn("relative flex w-[14px] items-end justify-center rounded-sm", solidClass(run.status))}
                    style={{ height: Math.max(14, longest ? (durations[index] ?? 0) / longest * 100 : 0) }}>
                    <StatusMark solid status={run.status} className="size-[14px] [&_svg]:size-[10px]" />
                  </span> : <StatusMark solid status={run.status} className="size-[14px] [&_svg]:size-[10px]" />}
                </Link>
              </th>;
            })}
          </tr>
        </thead>
        <tbody>
          {tasks.flatMap((name) => [<tr key={name} className={cn("h-5", name === task && picked)}>
            <th scope="row" title={fanOut.has(name) ? `${name}: ${itemText(fanOut.get(name)!)} in run #${fanOut.get(name)!.pipeline_run_id}` : name} className={cn("sticky left-0 z-10 h-5 whitespace-nowrap border-t border-border px-2 text-left font-medium", name === task ? picked : "bg-surface")}>
              <span className="flex w-full min-w-0 items-center gap-0.5">
              {itemKeys.has(name) ? (
                <button type="button" className="shrink-0 rounded-sm text-muted hover:text-fg" aria-expanded={opened.has(name)}
                  aria-label={`${opened.has(name) ? "Hide" : "Show"} ${name}'s work items`} onClick={() => toggle(name)}>
                  {opened.has(name) ? <ChevronDown aria-hidden className="size-3.5" /> : <ChevronRight aria-hidden className="size-3.5" />}
                </button>
              ) : null}
              <button type="button" className="flex w-full min-w-0 items-baseline gap-1 text-left hover:underline"
                aria-pressed={name === task} aria-label={`Task ${name} across runs${fanOut.has(name) ? `, ${itemText(fanOut.get(name)!)}` : ""}`} onClick={() => onTask(name)}>
                {kinds?.[name] ? <KindIcon kind={kinds[name]} /> : null}
                <span>{name}</span>
                {fanOut.has(name) ? <span aria-hidden className="shrink-0 font-normal tabular-nums text-muted">[{fanOut.get(name)!.items_total}]</span> : null}
              </button>
              </span>
            </th>
            {shown.map(({ pipeline_run_id: id, pending_waits }) => {
              const cell = byRun.get(JSON.stringify([id, name]));
              const active = id === selected && name === task;
              const mark = pending_waits?.some(wait => wait.task_code === name) ? "WAITING" : cell?.status;
              const label = mark ? statusMeta(mark).label : "Not started";
              const detail = cell?.items_total ? `, ${itemText(cell)}` : "";
              return <td key={id} className={cn("h-5 w-[18px] p-0 text-center", id === selected && picked)}>
                <button type="button" aria-pressed={active} title={label + detail}
                  aria-label={`${name} in run ${id}: ${label.toLowerCase()}${detail}`}
                  className={cn("mx-auto flex size-[18px] cursor-pointer items-center justify-center rounded-sm focus-visible:outline-2 focus-visible:outline-accent", active && "outline-2 -outline-offset-2 outline-accent")}
                  onClick={() => onSelect(id, name)}>
                  {mark ? <StatusMark solid status={mark} label={`${name} in run ${id}: ${label.toLowerCase()}`} className="size-[14px] rounded-sm [&_svg]:size-[10px]" /> : <span aria-hidden className="text-muted">·</span>}
                </button>
              </td>;
            })}
          </tr>, ...(opened.has(name) ? (itemKeys.get(name) ?? []).map((key) => (
            <tr key={`${name}\u0000${key}`} className="h-5">
              <th scope="row" className="sticky left-0 z-10 h-5 whitespace-nowrap bg-surface pl-7 pr-2 text-left font-normal text-muted" title={`${name}: item ${key}`}>
                {key}
              </th>
              {shown.map(({ pipeline_run_id: id }) => {
                const cell = byRun.get(JSON.stringify([id, name]));
                const status = !cell?.items || Object.keys(cell.items).length === 0 ? null : cell.items[key] ?? "NOT_USED";
                const text = status ? statusMeta(status).label.toLowerCase() : "no items";
                return <td key={id} className={cn("h-5 w-[18px] p-0 text-center", id === selected && picked)}>
                  {status ? <StatusMark solid={status !== "NOT_USED"} status={status} label={`${name} item ${key} in run ${id}: ${text}`} className="mx-auto size-[14px] rounded-sm [&_svg]:size-[10px]" />
                    : <span aria-hidden className="text-muted">·</span>}
                </td>;
              })}
            </tr>
          )) : [])])}
        </tbody>
      </table>
      {shown.length === 0 ? <p className="p-2 text-sm text-muted">No runs yet.</p> : null}
      </div>
    </div>
  );
}

