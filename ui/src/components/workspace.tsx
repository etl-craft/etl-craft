import { ChevronLeft, ChevronsDown, ChevronsUp, Maximize2, Minimize2, X } from "lucide-react";
import * as React from "react";
import { SplitPane } from "@/components/split-pane";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const KEY = "etl-craft.workspace-collapsed.";

function remembered(id: string): boolean {
  try {
    return window.localStorage.getItem(KEY + id) === "1";
  } catch {
    return false; // blocked storage only means the choice is not remembered
  }
}

/** True inside a pane that handles Escape itself (a dialog, a menu or a text field). */
const ownsEscape = (target: EventTarget) =>
  target instanceof Element && Boolean(target.closest("input, textarea, select, dialog, [role=menu], [role=listbox]"));

/**
 * The main view across the available width, with what was selected in it below. The lower section shows the
 * `trail` (where the selection sits), can be expanded over the main view, collapsed to its header, or closed.
 * Escape un-expands, then steps up one level. Below `lg` the panes stack: with a selection (`deep`) its details
 * come first, with Back to step up, and the main view follows (a run's Gantt needs the run selected).
 */
export function Workspace({ id, level, initial = 0.62, main, trail, actions, children, deep, onUp, upLabel, fill }: {
  id: string; main: React.ReactNode; trail: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode;
  /** The details keep their own headings in place and scroll only their body (a task's log); stacked panes still flow. */
  fill?: boolean;
  /** Each level (pipeline, run, task) remembers its own height; `initial` is the main view's share at first. */
  level: string; initial?: number;
  /** A selection is open, so the details are the current level. */ deep: boolean;
  /** Steps up one level; absent at the top level. */ onUp?: () => void; upLabel?: string;
}) {
  const [expanded, setExpanded] = React.useState(false);
  const [collapsed, setCollapsed] = React.useState(() => remembered(id));
  const expander = React.useRef<HTMLButtonElement>(null);
  const collapse = (value: boolean) => {
    setCollapsed(value);
    if (value) setExpanded(false);
    try {
      window.localStorage.setItem(KEY + id, value ? "1" : "0");
    } catch {
      // the choice lasts for this page only
    }
  };
  // A new selection opens the details again: choosing something is asking to see it.
  const [seen, setSeen] = React.useState(deep);
  if (deep !== seen) {
    setSeen(deep);
    if (deep && collapsed) collapse(false);
  }
  const details = React.useRef<HTMLElement>(null);
  const escape = React.useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== "Escape" || event.defaultPrevented || !event.target || ownsEscape(event.target)) return;
    // Focus on the page around the details (after a click on plain text) counts as being in them.
    const target = event.target as Node;
    if (!details.current || !(details.current.contains(target) || target.contains(details.current))) return;
    if (expanded) {
      setExpanded(false);
      expander.current?.focus();
    } else if (onUp) onUp();
    else return;
    event.preventDefault();
  });
  React.useEffect(() => {
    const listen = (event: KeyboardEvent) => escape(event);
    document.addEventListener("keydown", listen);
    return () => document.removeEventListener("keydown", listen);
  }, []);
  return <SplitPane vertical id={`workspace-${id}-${level}`} initial={initial} collapsedLeft={expanded} collapsedRight={collapsed}
    className="min-h-0 flex-1" narrowFirst={deep ? "right" : "left"}
    left={main}
    right={<section ref={details} aria-label="Details" className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border border-border bg-surface">
      <header className="flex min-h-11 shrink-0 flex-wrap items-center gap-1 border-b border-border px-2 py-1">
        {deep && onUp ? <Button size="sm" variant="ghost" className="lg:hidden" onClick={onUp}><ChevronLeft className="size-4" aria-hidden />{upLabel ?? "Back"}</Button> : null}
        {/* On a phone Back names the level above and the details name the selection, so the trail would repeat them. */}
        <div className={cn("flex min-w-0 flex-1 flex-wrap items-center gap-1", deep && onUp && "max-lg:hidden")}>{trail}</div>
        {actions}
        <span className="ml-auto hidden items-center lg:flex">
          {!collapsed ? <Button ref={expander} size="icon" variant="ghost" aria-pressed={expanded} aria-label={expanded ? "Restore the details" : "Expand the details"} title={expanded ? "Restore (Esc)" : "Expand"} onClick={() => setExpanded(!expanded)}>
            {expanded ? <Minimize2 className="size-4" aria-hidden /> : <Maximize2 className="size-4" aria-hidden />}
          </Button> : null}
          <Button size="icon" variant="ghost" aria-label={collapsed ? "Show the details" : "Collapse the details"} title={collapsed ? "Show" : "Collapse"} onClick={() => collapse(!collapsed)}>
            {collapsed ? <ChevronsUp className="size-4" aria-hidden /> : <ChevronsDown className="size-4" aria-hidden />}
          </Button>
          {deep && onUp ? <Button size="icon" variant="ghost" aria-label="Close the selection" title="Close (Esc)" onClick={onUp}><X className="size-4" aria-hidden /></Button> : null}
        </span>
      </header>
      <div data-scroll-area className={cn("min-h-0 flex-1 overflow-auto overscroll-contain p-4", fill && "lg:flex lg:flex-col lg:overflow-hidden", collapsed && "lg:hidden")}>{children}</div>
    </section>} />;
}
