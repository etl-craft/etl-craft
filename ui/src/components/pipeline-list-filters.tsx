import { useMemo } from "react";
import { useLocation, useParams, useSearchParams } from "react-router-dom";
import { useStickyFilters } from "@/hooks";
import { Segmented } from "@/components/segmented";
import { TagFilter } from "@/components/tag-filter";
import { pausedPath, pipelinesPath, scheduledPath, uploadsPath } from "@/lib/routes";
import type { Pipeline } from "@/lib/types";

/** The Pipeline list's views as one control; search and tags carry between the filtered views. */
export function PipelineListViews() {
  const { project: code = "" } = useParams();
  const { pathname, search } = useLocation();
  const params = new URLSearchParams(search);
  const shared = new URLSearchParams();
  for (const key of ["q", "tag"]) for (const value of params.getAll(key)) shared.append(key, value);
  const suffix = shared.size ? "?" + shared : "";
  const views = [
    { id: "all", label: "All pipelines", to: pipelinesPath(code) + suffix, at: pipelinesPath(code) },
    { id: "scheduled", label: "Scheduled", to: scheduledPath(code) + suffix, at: scheduledPath(code) },
    { id: "paused", label: "Paused", to: pausedPath(code) + suffix, at: pausedPath(code) },
    { id: "uploads", label: "Uploads", to: uploadsPath(code), at: uploadsPath(code) },
  ];
  return <Segmented label="Show" value={views.find(view => view.at === pathname)?.id ?? null} options={views} />;
}

const LIST_FILTERS = ["q", "tag"] as const;

export function usePipelineListFilters(all: Pipeline[]) {
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  // Each list (pipelines, paused, scheduled) keeps its own search and tags until cleared or sign-out.
  useStickyFilters(`list.${pathname}`, LIST_FILTERS);
  const text = params.get("q") ?? "";
  const tags = useMemo(() => params.getAll("tag"), [params]);
  const known = useMemo(() => [...new Set(all.flatMap(p => p.tags))].sort(), [all]);
  const shown = useMemo(() => all.filter(p => tags.every(tag => p.tags.includes(tag)) &&
    `${p.pipeline_code} ${p.pipeline_name} ${p.description ?? ""}`.toLowerCase().includes(text.toLowerCase())), [all, tags, text]);

  function update(key: string, values: string[]) {
    const next = new URLSearchParams(params);
    next.delete(key);
    for (const value of values) next.append(key, value);
    setParams(next, { replace: true });
  }
  const controls = <div className="flex flex-wrap items-center gap-3">
    <PipelineListViews />
    <input type="search" aria-label="Find a pipeline" value={text} onChange={event => update("q", event.target.value ? [event.target.value] : [])}
      placeholder="Find by name or description" className="h-control w-72 max-w-full rounded-md border border-border-strong bg-surface px-3 text-sm" />
    <TagFilter known={known} selected={tags} onToggle={tag => update("tag", tags.includes(tag) ? tags.filter(t => t !== tag) : [...tags, tag])}
      onClear={() => update("tag", [])} />
  </div>;
  const filterEmpty = (text || tags.length) ? "No matching pipelines. Clear the search or a tag to broaden the list." : undefined;
  return { shown, tags, controls, filterEmpty };
}
