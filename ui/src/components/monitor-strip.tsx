import { useQuery } from "@tanstack/react-query";
import { AppLink as Link } from "@/components/navigation";
import { statusMeta } from "@/components/status";
import { getJson } from "@/lib/api";
import { monitorPath } from "@/lib/routes";
import type { MonitorBucket, MonitorView } from "@/lib/types";
import { cn } from "@/lib/utils";

const CHIPS: [MonitorBucket, string, string][] = [
  ["FAILING", "Failing", "FAILED"],
  ["LATE", "Late", "MISSED_START"],
  ["WAITING", "Waiting", "WAITING"],
  ["RUNNING", "Running", "IN-PROGRESS"],
];

/** A project's failing, late, waiting and running counts, each linking to the matching Monitor view. */
export function MonitorStrip({ code }: { code: string }) {
  const feed = useQuery({
    queryKey: ["monitor-strip", code],
    queryFn: () => getJson<MonitorView>("/api/v1/monitor", { project_code: code }),
    refetchInterval: 15_000,
  });
  if (!feed.data) return null;
  return <nav aria-label="Needs attention" className="mx-4 flex flex-wrap gap-2">
    {CHIPS.map(([bucket, label, status]) => {
      const count = feed.data.counts[bucket];
      const { icon: Icon, tone } = statusMeta(status);
      const loud = count > 0 && (bucket === "FAILING" || bucket === "LATE");
      return <Link key={bucket} to={`${monitorPath(code)}?bucket=${bucket}`}
        className={cn("inline-flex h-control items-center gap-1.5 rounded-md px-3 text-[13px] font-medium shadow-raised hover:bg-surface-2",
          loud ? (tone === "bad" ? "bg-bad-bg text-bad" : "bg-warn-bg text-warn") : "bg-surface text-fg")}>
        <Icon aria-hidden className="size-4 shrink-0" />
        {label} <span className="num">{count}</span>
      </Link>;
    })}
  </nav>;
}
