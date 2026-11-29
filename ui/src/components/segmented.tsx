import * as React from "react";
import { AppLink } from "@/components/navigation";
import { cn } from "@/lib/utils";

export interface SegmentOption {
  id: string;
  label: React.ReactNode;
  title?: string;
  /** An address makes the segment a link, so the choice is bookmarkable and the current one is aria-current. */
  to?: string;
}

/**
 * One choice among a few, as a single control: one border, one height (the shared control height), and the
 * chosen segment marked by weight, fill and aria-pressed (aria-current for links). Every toggle of this kind in
 * the interface is this one.
 */
export function Segmented({ label, value, options, onSelect, className }: { label: string; value: string | null; options: SegmentOption[]; onSelect?: (id: string) => void; className?: string }) {
  const segment = (chosen: boolean) => cn("flex cursor-pointer items-center gap-1.5 rounded-sm px-3", chosen ? "bg-surface font-medium text-fg ring-1 ring-border-strong" : "text-muted hover:text-fg");
  return (
    <div role="group" aria-label={label} data-control="" className={cn("inline-flex h-control items-stretch gap-0.5 rounded-md border border-border-strong bg-surface-2 p-0.5 text-[13px]", className)}>
      {options.map((option) => option.to !== undefined ? (
        <AppLink key={option.id} to={option.to} title={option.title} aria-current={value === option.id ? "page" : undefined} className={segment(value === option.id)}>
          {option.label}
        </AppLink>
      ) : (
        <button
          key={option.id}
          type="button"
          aria-pressed={value === option.id}
          title={option.title}
          onClick={() => onSelect?.(option.id)}
          className={segment(value === option.id)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
