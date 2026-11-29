import { X } from "lucide-react";
import * as React from "react";
import { useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";

/**
 * The record selected in a list, kept in the address under `key` so a link or Back returns to it. The setter
 * keeps one identity, so table columns built with it are not rebuilt (an open row menu stays open on refresh).
 */
export function useSelectedRecord(key: string): [string | null, (value: string | null) => void] {
  const [params, setParams] = useSearchParams();
  const latest = React.useRef(setParams);
  React.useLayoutEffect(() => { latest.current = setParams; });
  const set = React.useCallback((value: string | null) => latest.current((current) => {
    const next = new URLSearchParams(current);
    if (value === null) next.delete(key);
    else next.set(key, value);
    return next;
  }, { replace: true }), [key]);
  return [params.get(key), set];
}

/** A list's selected record, shown below the list with what it holds and the controls that act on it. */
export function SelectedRecord({ title, onClose, actions, children }: { title: string; onClose: () => void; actions?: React.ReactNode; children: React.ReactNode }) {
  return <Card aria-label={title} role="region" className="min-w-0">
    <CardHeader>
      <CardTitle className="min-w-0 break-all">{title}</CardTitle>
      <div className="flex flex-wrap items-center gap-2">
        {actions}
        <Button size="icon" variant="ghost" aria-label={`Close ${title}`} onClick={onClose}><X className="size-4" aria-hidden /></Button>
      </div>
    </CardHeader>
    <div className="grid gap-3 p-4 text-sm">{children}</div>
  </Card>;
}
