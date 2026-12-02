import { ChevronLeft, Maximize2, Minimize2, X } from "lucide-react";
import * as React from "react";
import { SplitPane } from "@/components/split-pane";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** True inside a pane that handles Escape itself (a dialog, a menu or a text field). */
const ownsEscape = (target: EventTarget) =>
  target instanceof Element && Boolean(target.closest("input, textarea, select, dialog, [role=menu], [role=listbox]"));

/**
 * The main view (the run grid) on the left and what was selected in it on the right: the pipeline's overview, a
 * run, a task across runs or one task run. The right pane shows the `trail` (where the selection sits) and can be
 * expanded over the main view. Escape un-expands, then steps up one level. The divider's position is remembered
 * per page. Below `lg` the panes stack: with a selection (`deep`) its details come first, with Back to step up.
 */
export function Workspace({ id, initial = 0.32, main, trail, actions, children, deep, onUp, upLabel, fill }: {
  id: string; main: React.ReactNode; trail: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode;
  /** The details keep their own headings in place and scroll only their body (a task's log); stacked panes still flow. */
  fill?: boolean;
  /** The main view's share of the width at first. */ initial?: number;
  /** A selection is open, so the details are the current level. */ deep: boolean;
  /** Steps up one level; absent at the top level. */ onUp?: () => void; upLabel?: string;
}) {
  const [expanded, setExpanded] = React.useState(false);
  const expander = React.useRef<HTMLButtonElement>(null);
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
  return <SplitPane id={`workspace-${id}`} initial={initial} collapsedLeft={expanded} minimumLeft={240}
    className="min-h-0 flex-1 lg:gap-0" narrowFirst={deep ? "right" : "left"}
    left={main}
    right={<section ref={details} aria-label="Details" className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-md border border-border bg-surface">
      <header className="flex min-h-11 shrink-0 flex-wrap items-center gap-1 border-b border-border px-2 py-1">
        {deep && onUp ? <Button size="sm" variant="ghost" className="lg:hidden" onClick={onUp}><ChevronLeft className="size-4" aria-hidden />{upLabel ?? "Back"}</Button> : null}
        {/* On a phone Back names the level above and the details name the selection, so the trail would repeat them. */}
        <div className={cn("flex min-w-0 flex-1 flex-wrap items-center gap-1", deep && onUp && "max-lg:hidden")}>{trail}</div>
        {actions}
        <span className="ml-auto hidden items-center lg:flex">
          <Button ref={expander} size="icon" variant="ghost" aria-pressed={expanded} aria-label={expanded ? "Restore the details" : "Expand the details"} title={expanded ? "Restore (Esc)" : "Expand"} onClick={() => setExpanded(!expanded)}>
            {expanded ? <Minimize2 className="size-4" aria-hidden /> : <Maximize2 className="size-4" aria-hidden />}
          </Button>
          {deep && onUp ? <Button size="icon" variant="ghost" aria-label="Close the selection" title="Close (Esc)" onClick={onUp}><X className="size-4" aria-hidden /></Button> : null}
        </span>
      </header>
      <div data-scroll-area className={cn("min-h-0 flex-1 overflow-auto overscroll-contain p-4", fill && "lg:flex lg:flex-col lg:overflow-hidden")}>{children}</div>
    </section>} />;
}
