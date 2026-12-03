import { RunLabel } from "@/components/run-label";
import { useQueries } from "@tanstack/react-query";
import { words } from "@/lib/labels";
import { When } from "@/components/when";
import { Navigate } from "react-router-dom";
import { AppLink as Link } from "@/components/navigation";
import { EmptyState, Loading, Notice, PageHeader } from "@/components/common";
import { DataTable, columnsOf } from "@/components/data-table";
import { EnvironmentBadge } from "@/components/environment-badge";
import { Card } from "@/components/ui/card";
import { useActiveProject, useHealth } from "@/hooks";
import { getJson, project } from "@/lib/api";
import { projectHomePath, runPath, runsPath, settingsPath } from "@/lib/routes";
import type { History, ProjectCounts } from "@/lib/types";
import { useDocumentTitle } from "@/title";
import { cn } from "@/lib/utils";

const PAGES = 6;

/** Page back through the project's runs until the window starts, so a busy project still lists its failures. */
async function failuresSince(code: string, since: string): Promise<History> {
  const entries: History["entries"] = [];
  let before: number | undefined;
  for (let page = 0; page < PAGES; page += 1) {
    const batch = await getJson<History>(`${project(code)}/history`, { all: true, limit: 100, before });
    entries.push(...batch.entries);
    const oldest = batch.entries[batch.entries.length - 1];
    const next = batch.before ?? (batch.entries.length >= 100 ? oldest?.pipeline_run_id : undefined);
    if (next === undefined || !oldest || (oldest.start_date ?? "") < since) break;
    before = next;
  }
  return { entries, before: null };
}

type ProjectRow = ProjectCounts & { lastFailure?: History["entries"][number] };

/** A count that matters when it is not zero: muted at zero, in its tone otherwise. */
function Count({ value, tone }: { value: number; tone: string }) {
  return <span className={cn("tabular-nums", value === 0 ? "text-muted" : cn("font-semibold", tone))}>{value.toLocaleString()}</span>;
}

const projectColumns = columnsOf<ProjectRow>([
  {
    id: "project",
    header: "Project",
    value: (p) => p.project,
    cell: (p) => <Link to={runsPath(p.project)} className="font-medium hover:underline">{p.project}</Link>,
  },
  {
    id: "environment",
    header: "Environment",
    value: (p) => p.environment_name ?? p.environment_type,
    cell: (p) => <EnvironmentBadge env={{ type: p.environment_type, name: p.environment_name }} />,
  },
  { id: "governance", header: "Governance", value: (p) => words(p.governance) },
  {
    id: "failed",
    header: "Failed (24 h)",
    value: (p) => p.failed,
    cell: (p) => p.failed
      ? <Link to={`${runsPath(p.project)}?status=FAILED`} className="hover:underline"><Count value={p.failed} tone="text-bad" /></Link>
      : <Count value={0} tone="text-bad" />,
  },
  { id: "running", header: "Running", value: (p) => p.running, cell: (p) => <Count value={p.running} tone="text-run" /> },
  { id: "sla", header: "SLA misses", value: (p) => p.sla_misses, cell: (p) => <Count value={p.sla_misses} tone="text-warn" /> },
  { id: "queued", header: "Queued tasks", value: (p) => p.queued_tasks, cell: (p) => <Count value={p.queued_tasks} tone="text-fg" /> },
  {
    id: "last-failure",
    header: "Last failure",
    value: (p) => p.lastFailure?.end_date ?? p.lastFailure?.start_date ?? null,
    cell: (p) => p.lastFailure ? (
      <Link to={runPath(p.project, p.lastFailure.pipeline_code, p.lastFailure.pipeline_run_id)} className="flex flex-wrap items-center gap-x-2 hover:underline">
        <span className="font-medium">{p.lastFailure.pipeline_code}</span>
        <RunLabel id={p.lastFailure.pipeline_run_id} label={p.lastFailure.run_label} />
        <span className="text-xs text-muted"><When iso={p.lastFailure.end_date ?? p.lastFailure.start_date} /></span>
      </Link>
    ) : <span className="text-muted">{p.failed ? "Loading…" : "—"}</span>,
  },
]);

/** Home opens the project in use; the list is only for choosing when no project is known. */
export function HomeEntry() {
  const { code, ready } = useActiveProject();
  if (!ready) return <Loading what="projects" />;
  return code ? <Navigate to={projectHomePath(code)} replace /> : <ProjectList choose />;
}

/** Every project the account can see, as a table, failing first; ``choose`` says why when none is open yet. */
export function ProjectList({ choose = false }: { choose?: boolean }) {
  useDocumentTitle("Projects");
  const health = useHealth();
  const projects = health.data?.projects ?? [];
  const since = health.data?.window_start ?? "";
  const failing = projects.filter((p) => p.failed > 0);
  const histories = useQueries({
    queries: failing.map((p) => ({
      queryKey: ["failures", p.project, since],
      queryFn: () => failuresSince(p.project, since),
    })),
  });
  const byProject = new Map(
    failing.map((p, index) => [
      p.project,
      (histories[index]?.data?.entries ?? []).filter((run) => run.status === "FAILED" && (run.end_date ?? run.start_date ?? "") >= since),
    ]),
  );
  const totalFailed = projects.reduce((sum, p) => sum + p.failed, 0);
  return (
    <div className="grid grid-cols-1 gap-6">
      <PageHeader
        title="Projects"
        subtitle={
          health.isError
            ? "The project list could not be read."
            : totalFailed > 0
              ? `${totalFailed} failed run${totalFailed === 1 ? "" : "s"} in the last 24 hours across ${failing.length} project${failing.length === 1 ? "" : "s"}.`
              : "Everything that ran in the last 24 hours succeeded."
        }
      />
      {health.isError ? <Notice>{(health.error as Error).message}</Notice> : null}
      {choose && projects.length > 1 ? (
        <Notice>
          Several projects are available and none is chosen. Open one, or set a default project in <Link to={settingsPath} className="underline">Personal settings</Link> so Home opens it.
        </Notice>
      ) : null}
      {health.isPending ? <Loading what="projects" /> : null}
      {health.isSuccess && projects.length ? (
        <Card>
          <DataTable
            label="Projects"
            data={projects.map((p) => ({ ...p, lastFailure: byProject.get(p.project)?.[0] }))}
            columns={projectColumns}
            rowId={(p) => p.project}
            initialSort={[{ id: "failed", desc: true }]}
            find={projects.length > 10}
          />
        </Card>
      ) : null}
      {health.isSuccess && projects.length === 0 ? <EmptyState title="No project is visible to this account." nextStep="Ask an administrator to register a project or grant you access." /> : null}
    </div>
  );
}
