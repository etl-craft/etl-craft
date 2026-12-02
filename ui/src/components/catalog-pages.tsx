import { ColumnSources } from "@/components/column-sources";
import { TaskSource } from "@/components/run-overview";
import {TableLineage} from "@/components/table-lineage";
import { flowGraph, flowLocation, runsWhen } from "@/lib/catalog-flow";
import { RunLabel } from "@/components/run-label";
import { gapRemedy } from "@/lib/catalog";
import { useQuery } from "@tanstack/react-query";
import { Table2, Workflow, ListChecks, TriangleAlert } from "lucide-react";
import * as React from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { AppLink as Link } from "@/components/navigation";
import { EmptyState, Fact, FactList, Loading, Notice, SelectField } from "@/components/common";
import { RunGraph } from "@/components/lazy-run-graph";
import { StatusBadge } from "@/components/status";
import { Tabs } from "@/components/tabs";
import { CopyButton } from "@/components/copy-button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { columnsOf, DataTable } from "@/components/data-table";
import { When } from "@/components/when";
import { unavailableAction, useActionAvailability } from "@/hooks";
import { getJson, project } from "@/lib/api";
import { impact, isOpenGap, pipelineGraph, typeOf, type CatalogColumn, type CatalogDoc, type ImpactRow, type CatalogRun, type CatalogTable, type CatalogTask } from "@/lib/catalog";
import { describeCron, formatDuration } from "@/lib/format";
import { handlerLabel } from "@/lib/labels";
import { catalogPath, pipelinePath, runPath, runsPath, taskPath } from "@/lib/routes";
import type { TablePreview } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Disclosure, DisclosureSummary } from "@/components/dropdown";

const TaskMapping = React.lazy(() => import("@/components/task-mapping").then(module => ({default: module.TaskMapping})));

const CATALOG_TABS = {
  pipelines: [{id:"overview",label:"Overview"},{id:"lineage",label:"Graph"}],
  tasks: [{id:"overview",label:"Overview"},{id:"mapping",label:"Mapping"},{id:"source",label:"SQL / script"},{id:"lineage",label:"Column sources"},{id:"runs",label:"Runs"}],
  tables: [{id:"overview",label:"Overview"},{id:"data",label:"Data"},{id:"lineage",label:"Lineage diagram"},{id:"columns",label:"Column sources"},{id:"definition",label:"Definition"},{id:"history",label:"History"},{id:"quality",label:"Quality"}],
};

const link = "text-accent hover:underline";

function Crumbs({ code, trail }: { code: string; trail: { label: string; to?: string }[] }) {
  return (
    <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-[13px] text-muted">
      <Link className={link} to={catalogPath(code)}>
        Catalog
      </Link>
      {trail.map((t) => (
        <React.Fragment key={t.label}>
          <span aria-hidden>›</span>
          {t.to ? (
            <Link className={link} to={t.to}>
              {t.label}
            </Link>
          ) : (
            <span>{t.label}</span>
          )}
        </React.Fragment>
      ))}
    </nav>
  );
}

const upperFirst = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

function Title({ icon: Icon, name, copy, children }: { icon: typeof Table2; name: string; copy?: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="grid size-8 place-items-center rounded-md bg-surface-2 text-muted">
        <Icon aria-hidden className="size-4" />
      </span>
      <h1 className="m-0 text-xl font-semibold">{name}</h1>
      {copy ? <CopyButton text={copy} label={`Copy ${copy}`} done="Name copied." /> : null}
      {children}
    </div>
  );
}

function Section({ title, aside, fill, className, children }: { title: string; aside?: React.ReactNode; fill?: boolean; className?: string; children: React.ReactNode }) {
  return (
    <Card className={cn(fill && "flex min-h-0 flex-1 flex-col", className)}>
      <CardHeader className="shrink-0">
        <CardTitle>{title}</CardTitle>
        {aside}
      </CardHeader>
      <div data-scroll-area={fill ? "" : undefined} className={cn(fill ? "min-h-0 flex-1 overflow-auto" : "overflow-x-auto p-4")}>{children}</div>
    </Card>
  );
}

/** An object's page: its breadcrumb, title and tabs stay put, and its body scrolls under them (`fit`: the body arranges itself to the window instead). */
function ObjectPage({ header, tab, fit, children }: { header: React.ReactNode; tab?: string; fit?: boolean; children: React.ReactNode }) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="grid shrink-0 gap-3 px-4 pt-4">{header}</div>
      <div id={tab ? "tabpanel" : undefined} role={tab ? "tabpanel" : undefined} aria-labelledby={tab ? `tab-${tab}` : undefined} data-scroll-area className={cn("min-h-0 min-w-0 flex-1 p-4", fit ? "flex flex-col overflow-auto @3xl:overflow-hidden" : "overflow-auto")}>{children}</div>
    </div>
  );
}

const Links = ({ code, labels, kind }: { code: string; labels: string[]; kind: "tasks" | "tables" }) =>
  labels.length ? (
    <span className="flex min-w-0 flex-wrap gap-x-3 gap-y-0.5 break-all">
      {labels.map((label) => (
        <Link key={label} className={link} to={catalogPath(code, kind, label)}>
          {label}
        </Link>
      ))}
    </span>
  ) : (
    <span className="text-muted">None</span>
  );

/** What a run row says: its state and when it ran. */
function RunsTable({ code, pipeline, runs, task }: { code: string; pipeline: string; runs: CatalogRun[]; task?: boolean }) {
  if (!runs.length) return <EmptyState title="No runs recorded in the last build." nextStep="Run the pipeline, then rebuild the catalog." />;
  return (
    <DataTable
      label="Recent runs"
      data={runs}
      initialSort={[{ id: "run", desc: true }]}
      columns={columnsOf<CatalogRun>([
        { id: "run", header: "Run", value: (r) => r.pipeline_run_id, size: 90, cell: (r) => <RunLabel id={r.pipeline_run_id} label={r.run_label} to={runPath(code, pipeline, r.pipeline_run_id)} /> },
        { id: "status", header: "Status", value: (r) => r.status, size: 130, cell: (r) => <StatusBadge quiet status={r.status} /> },
        { id: "started", header: "Started", value: (r) => r.start, size: 190, cell: (r) => <When iso={r.start} /> },
        { id: "duration", header: "Duration", value: (r) => (r.start && r.end ? new Date(r.end).getTime() - new Date(r.start).getTime() : null), size: 110, cell: (r) => formatDuration(r.start, r.end) },
        ...(task ? [{ id: "task-run", header: "Task run", value: (r: CatalogRun) => r.task_run_id ?? null, cell: (r: CatalogRun) => r.task_run_id ? <RunLabel id={r.task_run_id} label={r.task_run_label} /> : "—" }, { id: "written", header: "Written", value: (r: CatalogRun) => (r.insert_count ?? 0) + (r.update_count ?? 0) + (r.delete_count ?? 0), size: 120, cell: (r: CatalogRun) => [["+", r.insert_count], ["~", r.update_count], ["−", r.delete_count]].filter(([, n]) => n).map(([sign, n]) => `${sign}${n}`).join(" ") || "—" }] : []),
      ])}
    />
  );
}

/** The catalog's front page: what it holds and what needs attention. */
export function CatalogHome({ code, doc }: { code: string; doc: CatalogDoc }) {
  const tables = doc.tables.filter((t) => !t.external);
  const columns = tables.reduce((n, t) => n + t.columns.length, 0);
  const undocumented = doc.tasks.filter((t) => !t.documentation).length;
  const unwritten = tables.filter((t) => t.writers.length === 0);
  const open = doc.gaps.filter(isOpenGap);
  const tile = (label: string, value: number | string) => (
    <div data-card className="grid gap-1 rounded-sm border border-border bg-surface p-3">
      <span className="text-xs text-muted">{label}</span>
      <span className="text-2xl font-semibold">{value}</span>
    </div>
  );
  return (
    <div className="grid min-w-0 grid-cols-1 gap-4 p-4">
      <Title icon={Table2} name={`${doc.project} catalog`} />
      <p className="m-0 text-[13px] text-muted">
        Built <When iso={doc.generated_at} />
        {doc.compared_at ? <>; compared with the warehouse <When iso={doc.compared_at} /></> : "; the warehouse was not compared"}. Rebuild it after metadata changes.
      </p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {tile("Pipelines", doc.pipelines.length)}
        {tile("Tasks", doc.tasks.length)}
        {tile("Tables", tables.length)}
        {tile("Columns", columns)}
        {tile("Rules", doc.rules.length)}
        <Link to={catalogPath(code, "gaps")} className="rounded-lg hover:ring-2 hover:ring-accent">
          {tile("Open gaps", open.length)}
        </Link>
      </div>
      <Section title="Needs attention">
        <ul className="m-0 grid list-none gap-1 p-0 text-[13px]">
          <li>{undocumented} task{undocumented === 1 ? "" : "s"} without documentation</li>
          <li>{unwritten.length} table{unwritten.length === 1 ? "" : "s"} no task writes{unwritten.length ? `: ${unwritten.slice(0, 6).map((t) => t.name).join(", ")}${unwritten.length > 6 ? "…" : ""}` : ""}</li>
        </ul>
      </Section>
    </div>
  );
}

/** A pipeline: what it does, its tasks, how they connect, and its latest runs. */
export function PipelineObject({ code, doc, name, tab, onTab }: { code: string; doc: CatalogDoc; name: string; tab: string; onTab: (tab: string) => void }) {
  const navigate = useNavigate();
  const pipeline = doc.pipelines.find((p) => p.code === name);
  const [focused, setFocused] = React.useState<string | null>(null);
  const [overlay, setOverlay] = React.useState(false);
  if (!pipeline) return <Notice className="m-4">No pipeline {name} in this catalog build.</Notice>;
  if(tab==="runs")return <Navigate replace to={runsPath(code,pipeline.code)}/>;
  const graph = flowGraph(doc, pipeline, pipelineGraph(doc, pipeline));
  // Tasks in the order they run, as the grid lists them, not alphabetically.
  const order = new Map(graph.waves.flat().map((label, i) => [label, i]));
  const at = (t: CatalogTask) => order.get(t.label) ?? order.get(t.code) ?? Number.MAX_SAFE_INTEGER;
  const tasks = doc.tasks.filter((t) => t.pipeline === pipeline.code).sort((a, b) => at(a) - at(b) || a.code.localeCompare(b.code));
  const tabs = CATALOG_TABS.pipelines;
  const on = tabs.some((t) => t.id === tab) ? tab : "overview";
  return (
    <ObjectPage tab={on} fit={on==="lineage"} header={
      <>
      <Crumbs code={code} trail={[{ label: "Pipelines" }, { label: pipeline.code }]} />
      <Title icon={Workflow} name={pipeline.code} copy={pipeline.code}>
        <Link className={`ml-auto text-sm ${link}`} to={pipelinePath(code, pipeline.code)}>
          Open in the pipeline workspace
        </Link>
        <Link className={`text-sm ${link}`} to={runsPath(code,pipeline.code)}>Open pipeline runs</Link>
      </Title>
      <Tabs tabs={tabs} value={on} onChange={onTab} />
      </>
    }>
      {on === "overview" ? (
        <div className="grid gap-4 @3xl:grid-cols-[minmax(0,1fr)_15rem]">
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <Section title="Description">
              <p className="m-0 whitespace-pre-wrap text-[13px]">{pipeline.description || <span className="text-muted">No description. Set DESCRIPTION on the pipeline.</span>}</p>
            </Section>
            <Section title={`Tasks (${tasks.length})`}>
              <DataTable
                label="Tasks"
                empty="No tasks recorded."
                nextStep="Add tasks in the project config files, then rebuild the catalog."
                data={tasks}
                columns={columnsOf<CatalogTask>([
                  { id: "task", header: "Task", value: (t) => t.code, size: 240, cell: (t) => <Link className={`font-medium ${link}`} to={catalogPath(code, "tasks", t.label)}>{t.code}</Link> },
                  { id: "handler", header: "Handler", value: (t) => handlerLabel(t.handler), size: 120 },
                  { id: "reads", header: "Reads", value: (t) => t.sources.join(" "), size: 260, cell: (t) => (t.sources.length ? <Links code={code} labels={t.sources} kind="tables" /> : <span className="text-muted">—</span>) },
                  { id: "writes", header: "Writes", value: (t) => t.target ?? "", size: 240, cell: (t) => (t.target ? <Links code={code} labels={[t.target]} kind="tables" /> : <span className="text-muted">—</span>) },
                ])}
              />
            </Section>
          </div>
          <aside aria-label="About this pipeline" className="grid min-w-0 content-start gap-3">
            <h2 className="m-0 text-sm font-semibold">About this pipeline</h2>
            <FactList className="grid-cols-1 sm:grid-cols-1 lg:grid-cols-1">
              {pipeline.runs[0] ? (
                <Fact label="Last run">
                  <span className="inline-flex flex-wrap items-center gap-1.5">
                    <StatusBadge status={pipeline.runs[0].status} /> <When iso={pipeline.runs[0].start} />
                  </span>
                </Fact>
              ) : null}
              {pipeline.start_condition ? <Fact label="Starts when"><code className="break-all" translate="no">{pipeline.start_condition}</code></Fact> : null}
              <Fact label="Schedule">{pipeline.schedule ? <span title={pipeline.schedule}>{describeCron(pipeline.schedule) ?? <code className="font-mono">{pipeline.schedule}</code>}</span> : "Not scheduled"}</Fact>
              <Fact label="Refresh">{pipeline.refresh_type.toLowerCase()}</Fact>
              {pipeline.sla_in_hours ? <Fact label="SLA">{pipeline.sla_in_hours} h</Fact> : null}
              {pipeline.tags.length ? (
                <Fact label="Tags">
                  <span className="flex flex-wrap gap-1">
                    {pipeline.tags.map((tag) => (
                      <span key={tag} className="rounded-sm bg-idle-bg px-1.5 py-0.5 text-xs text-idle">
                        {tag}
                      </span>
                    ))}
                  </span>
                </Fact>
              ) : null}
              {pipeline.paused ? <Fact label="Paused">{`${pipeline.paused.paused_by}: ${pipeline.paused.reason}`}</Fact> : null}
              {pipeline.depends_on.length ? <Fact label="Waits for">{pipeline.depends_on.map(([p]) => p).join(", ")}</Fact> : null}
              {pipeline.depended_on_by.length ? <Fact label="Waited on by">{pipeline.depended_on_by.join(", ")}</Fact> : null}
            </FactList>
          </aside>
        </div>
      ) : on === "lineage" ? (
        <div data-card className="grid gap-3 rounded-sm border border-border @3xl:flex @3xl:min-h-0 @3xl:flex-1 @3xl:flex-col">

          <div className="min-h-80 overflow-hidden @3xl:min-h-0 @3xl:flex-1"><RunGraph catalogDetails={node=>{const destination=flowLocation(code,pipeline.code,node);return destination ? catalogPath(destination.project,destination.kind,destination.name):null;}} definition={{ tasks, edges: doc.definition_edges,overlay,onOverlay:()=>setOverlay(!overlay),schedule:pipeline.schedule }} fill plain={!overlay} graph={graph} statuses={overlay ? Object.fromEntries(tasks.map(t => [t.code, t.runs.find(run => run.pipeline_run_id === pipeline.runs[0]?.pipeline_run_id)?.status ?? ""])) : {}} focused={focused} onFocus={setFocused} onOpen={(task) => { const destination = flowLocation(code, pipeline.code, task); if (destination) navigate(catalogPath(destination.project,destination.kind,destination.name)); else setFocused(task); }} /></div>
          <Disclosure><DisclosureSummary>Flow as text</DisclosureSummary><ul>{tasks.map(task => <li key={task.label}>{runsWhen(task)} Target: {task.target ?? "none"}. {task.lineage.state}.</li>)}</ul></Disclosure>
          {focused ? <aside onKeyDown={event=>{if(event.key==="Escape")setFocused(null);}} aria-label="Task definition" className="border border-border bg-surface p-3 text-sm">{focused.startsWith("Schedule: ") ? <p>{focused}. Auto-restart: {pipeline.auto_restart_condition.toLowerCase().replaceAll("_"," ")}. SLA: {pipeline.sla_in_hours ? `${pipeline.sla_in_hours} hours` : "not set"}.</p> : null}{tasks.filter(t => t.code === focused || t.label === focused).map(t => <div key={t.label}><p>{runsWhen(t)}</p><p>{t.target}{t.target_active_flag === "N" ? " · target inactive" : ""} · {t.lineage.state}</p><Link to={catalogPath(code, "tasks", t.label) + "?tab=mapping"}>Open mapping</Link></div>)}</aside> : null}
        </div>
      ) : null}
    </ObjectPage>
  );
}

/** A task: what it does, what it reads and writes, how its columns are made, its rules and runs. */
export function TaskObject({ code, doc, name, tab, onTab }: { code: string; doc: CatalogDoc; name: string; tab: string; onTab: (tab: string) => void }) {
  const task = doc.tasks.find((t) => t.label === name);
  if (!task) return <Notice className="m-4">No task {name} in this catalog build.</Notice>;
  const rules = doc.rules.filter((r) => r.task === task.label);
  const edges = doc.column_edges.filter((e) => e.task === task.label);
  const tabs = CATALOG_TABS.tasks;
  const on = tabs.some((t) => t.id === tab) ? tab : "overview";
  return (
    <ObjectPage tab={on} fit={on==="mapping"} header={
      <>
      <Crumbs code={code} trail={[{ label: task.pipeline, to: catalogPath(code, "pipelines", task.pipeline) }, { label: task.code }]} />
      <Title icon={ListChecks} name={task.code} copy={task.label}>
        <Link className={`ml-auto text-sm ${link}`} to={taskPath(code, task.pipeline, task.code)}>
          Open the task's history
        </Link>
      </Title>
      <Tabs tabs={tabs} value={on} onChange={onTab} />
      </>
    }>
      {on === "overview" ? (
        <div className="grid gap-4 @3xl:grid-cols-[minmax(0,1fr)_15rem]">
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <Section title="Description">
              <p className="m-0 whitespace-pre-wrap text-[13px]">{task.documentation || <span className="text-muted">No documentation. Set the task's DOCUMENTATION parameter.</span>}</p>
            </Section>
            <Section title="Reads and writes">
              <FactList className="sm:grid-cols-2 lg:grid-cols-2">
                <Fact label="Reads">
                  <Links code={code} labels={task.sources} kind="tables" />
                </Fact>
                <Fact label="Writes">
                  <Links code={code} labels={task.target ? [task.target] : []} kind="tables" />
                </Fact>
                <Fact label="Waits for">
                  <Links code={code} labels={task.upstream.map(([label]) => label)} kind="tasks" />
                </Fact>
                <Fact label="Waited on by">
                  <Links code={code} labels={task.downstream.map(([label]) => label)} kind="tasks" />
                </Fact>
              </FactList>
              {task.lineage.reason ? <p role="note" className="mt-3 text-sm text-muted">ⓘ {task.lineage.reason}</p> : null}
            </Section>
            {rules.length ? (
              <Section title="Rules">
                <ul className="m-0 grid list-none gap-1 p-0 text-[13px]">
                  {rules.map((r) => (
                    <li key={r.id}>
                      <span className="font-medium">{r.name}</span> <span className="text-muted">{r.type.toLowerCase()} on {r.table}</span>
                    </li>
                  ))}
                </ul>
              </Section>
            ) : null}
          </div>
          <aside aria-label="About this task" className="grid min-w-0 content-start gap-3">
            <h2 className="m-0 text-sm font-semibold">About this task</h2>
            <FactList className="grid-cols-1 sm:grid-cols-1 lg:grid-cols-1">
              <Fact label="Pipeline">{task.pipeline}</Fact>
              <Fact label="Handler">{handlerLabel(task.handler)}</Fact>
              <Fact label="Runs when">{task.run_condition || "Pipeline is admitted"}</Fact>
              <Fact label="Fail pipeline if failed">{task.fail_pipeline_if_failed ?? "Y"}</Fact>
              <Fact label="Fail pipeline if not run">{task.fail_pipeline_if_not_run ?? "N"}</Fact>
              <Fact label="Script">{task.script ?? "None"}</Fact>
              <Fact label="Documentation">{task.documentation_version ? `version ${task.documentation_version}` : "Not versioned"}</Fact>
            </FactList>
          </aside>
        </div>
      ) : on === "mapping" ? <React.Suspense fallback={<div className="min-h-[36rem]"><Loading what="task mapping" /></div>}><TaskMapping key={task.label} doc={doc} task={task} /></React.Suspense> : on === "source" ? (
        <Section title="SQL / script">
          {task.source_problem ? <Notice info>{task.source_problem}</Notice> : task.runs[0]
            ? <TaskSource code={code} pipeline={task.pipeline} runId={task.runs[0].pipeline_run_id} task={task.code} />
            : <p className="m-0 text-sm text-muted">{task.code} has not run yet; its source shows here as deployed for its first run.</p>}
        </Section>
      ) : on === "lineage" ? (
        <Section title="Column sources" aside={<span className="text-xs text-muted">{edges.length} traced</span>}>
          <ColumnSources code={code} doc={doc} edges={edges} tasks={[task]} />
        </Section>
      ) : (
        <Section title="Recent runs">
          <RunsTable code={code} pipeline={task.pipeline} runs={task.runs} task />
        </Section>
      )}
    </ObjectPage>
  );
}

/** The description of a table: what the tasks that write it say they do. */
function describe(doc: CatalogDoc, table: CatalogTable): CatalogTask[] {
  return table.writers.map((label) => doc.tasks.find((t) => t.label === label)).filter((t): t is CatalogTask => Boolean(t));
}

/** The first rows of the table, read from the warehouse when the tab opens. */
function TableData({ code, table }: { code: string; table: string }) {
  const rows = useQuery({ queryKey: ["table-preview", code, table], queryFn: () => getJson<TablePreview>(`${project(code)}/table-preview`, { table, limit: 100 }), retry: false, staleTime: 30_000 });
  if (rows.isPending) return <Loading what="the rows" />;
  if (rows.isError) return <Notice>{(rows.error as Error).message}</Notice>;
  const { columns, rows: data, more, limit } = rows.data;
  return (
    <div className="grid min-w-0 gap-2">
      <p className="m-0 text-xs text-muted">
        {data.length ? `${more ? `The first ${limit} rows` : `${data.length} row${data.length === 1 ? "" : "s"}`}, read from the warehouse now. Long values are cut.` : "The table has no rows."}
      </p>
      {data.length ? (
        <div data-card className="max-h-[calc(100dvh-22rem)] overflow-auto rounded-sm border border-border">
          <DataTable
            label="Rows"
            data={data}
            columns={columnsOf<(string | null)[]>(columns.map((name, index) => ({ id: `${index}:${name}`, header: name, value: (row) => row[index] ?? null, size: 170, cell: (row) => (row[index] === null ? <span className="text-muted">null</span> : <span className="font-mono text-xs">{row[index]}</span>) })))}
          />
        </div>
      ) : null}
    </div>
  );
}

/** A table, as a data explorer shows it: description, columns with their types, then lineage, history and quality. */
export function TableObject({ code, doc, name, tab, onTab }: { code: string; doc: CatalogDoc; name: string; tab: string; onTab: (tab: string) => void }) {
  const [filter, setFilter] = React.useState("");
  const [column, setColumn] = React.useState("");
  const [writer, setWriter] = React.useState("");
  const [depth, setDepth] = React.useState("2");
  const [asList, setAsList] = React.useState(false);
  const [showAll, setShowAll] = React.useState(false);
  const [now] = React.useState(() => Date.now());
  const [direction, setDirection] = React.useState<"both" | "up" | "down">("both");
  const availability = useActionAvailability(code, undefined, !!name, { preview_table: name });
  const table = doc.tables.find((t) => t.name === name);
  if (!table) return <Notice className="m-4">No table {name} in this catalog build.</Notice>;
  const liveScript = [table.ddl, table.grants?.join("\n")].filter(Boolean).join("\n\n");
  const writers = describe(doc, table);
  const rules = doc.rules.filter((r) => table.rules.includes(r.id));
  const gaps = doc.gaps.filter((g) => g.table === table.name && (showAll || isOpenGap(g)));
  const dataReason = unavailableAction(availability, "/table-preview", "GET");
  const tabs = CATALOG_TABS.tables.map((entry) => entry.id === "data" ? { ...entry, unavailableReason: dataReason } : entry);
  const on = tabs.some((entry) => entry.id === tab && !("unavailableReason" in entry && entry.unavailableReason)) ? tab : "overview";
  const shown = table.columns.filter((c) => !filter || `${c.name} ${c.documentation ?? ""} ${c.comment ?? ""} ${typeOf(c)}`.toLowerCase().includes(filter.toLowerCase()));
  const hasType = table.columns.some((c) => Boolean(c.warehouse_type ?? c.data_type));
  const hasDeclared = table.columns.some((c) => Boolean(c.declared_type));
  const edges = doc.column_edges.filter((e) => e.target_object === table.name && (!column || e.target_column === column) && (!writer || e.task===writer));
  const everyRun = writers.flatMap((w) => w.runs.map((r) => ({ ...r, pipeline: w.pipeline })));
  const lastWrite = everyRun.filter((r) => r.end).sort((a, b) => (b.end ?? "").localeCompare(a.end ?? ""))[0];
  const lastRun = everyRun.sort((a, b) => (b.start ?? "").localeCompare(a.start ?? ""))[0];
  const runLink = (r: { pipeline: string; pipeline_run_id: number }) => runPath(code, r.pipeline, r.pipeline_run_id);
  const toTab = (id: string, label: string, children: React.ReactNode) => (
    <button type="button" className="cursor-pointer text-accent hover:underline" title={`Open ${label}`} onClick={() => onTab(id)}>
      {children}
    </button>
  );
  const failingRules = rules.filter((r) => r.observations[0]?.passed === "N").length;
  const openGaps = doc.gaps.filter((g) => g.table === table.name && isOpenGap(g)).length;
  const history = writers.flatMap((w) => w.runs.map((r) => ({ ...r, task: w.label, pipeline: w.pipeline }))).sort((a, b) => (b.start ?? "").localeCompare(a.start ?? "")).slice(0, 30);
  return (
    <ObjectPage tab={on} fit={on === "overview" || on === "lineage"} header={
      <>
      <Crumbs code={code} trail={[{ label: table.schema || "schema" }, { label: table.table }]} />
      <Title icon={Table2} name={table.table} copy={table.name} />
      <FactList inline>
        <Fact inline label="Last written">
          {lastWrite?.end ? (
            <Link className="text-accent hover:underline" to={runLink(lastWrite)} title={`Open run ${lastWrite.pipeline_run_id} · ${lastWrite.run_label ?? ""} of ${lastWrite.pipeline}`}>
              <When iso={lastWrite.end} now={now} />
            </Link>
          ) : (
            "no run recorded"
          )}
        </Fact>
        {lastRun ? (
          <Fact inline label="Last write">
            <Link to={runLink(lastRun)} title={`Open run ${lastRun.pipeline_run_id} of ${lastRun.pipeline}`}>
              <StatusBadge status={lastRun.status} />
              <RunLabel id={lastRun.pipeline_run_id} label={lastRun.run_label} />
            </Link>
          </Fact>
        ) : null}
        <Fact inline label="Rules">
          {rules.length ? toTab("quality", "the rule results", failingRules ? `${failingRules} failing of ${rules.length}` : `${rules.length} passing`) : "no checks"}
        </Fact>
        <Fact inline label="Open gaps">
          {openGaps ? toTab("quality", "the gaps", openGaps) : "none"}
        </Fact>
      </FactList>
      <Tabs tabs={tabs} value={on} onChange={onTab} />
      </>
    }>
      {on === "overview" ? (
        <div className="grid min-h-0 gap-4 @3xl:flex-1 @3xl:grid-cols-[minmax(0,1fr)_15rem] @3xl:grid-rows-[minmax(0,1fr)]">
          <div className="flex min-h-0 min-w-0 flex-col gap-4">
            <Section title="Description" className="shrink-0">
              {table.documentation || table.warehouse_comment ? (
                <div className="grid max-h-28 gap-2 overflow-auto text-[13px]">
                  <p className="m-0 whitespace-pre-wrap">{table.documentation || table.warehouse_comment}</p>
                  {table.documentation ? null : <p className="m-0 text-xs text-muted">From the warehouse comment; tables.csv has no documentation for this table.</p>}
                </div>
              ) : writers.length ? (
                <div className="grid max-h-28 gap-2 overflow-auto text-[13px]">
                  <p className="m-0 whitespace-pre-wrap">{writers.find((w) => w.documentation)?.documentation || <span className="text-muted">{writers[0]!.label} has no documentation.</span>}</p>
                  {writers.some((w) => w.documentation) ? <p className="m-0 text-xs text-muted">From the writing task; add DOCUMENTATION to this table in tables.csv to describe the table itself.</p> : null}
                  {writers.length > 1 ? <p className="m-0 text-xs text-muted">Written by {writers.length} tasks; each is listed under About this table.</p> : null}
                </div>
              ) : (
                <EmptyState title="No task writes this table, so nothing describes it." nextStep="Declare a writing task and its documentation in the project config files, then rebuild the catalog." />
              )}
            </Section>
            <Section fill className="max-h-96 @3xl:max-h-none" title={`Columns (${table.columns.length})`} aside={<input type="search" aria-label="Filter columns" placeholder="Filter columns…" value={filter} onChange={(event) => setFilter(event.target.value)} className="h-control w-48 rounded-md border border-border-strong bg-surface px-2 text-[13px]" />}>
              {shown.length ? (
                <DataTable
                  label="Columns"
                  data={shown}
                  columns={columnsOf<CatalogColumn>([
                    { id: "column", header: "Column", value: (c) => c.name, size: 200, cell: (c) => <span className="font-mono text-xs font-medium">{c.name}{c.engine_managed ? <span className="ml-1.5 rounded-sm bg-idle-bg px-1 text-[10px] text-idle">engine</span> : null}</span> },
                    { id: "documentation", header: "Documentation", value: (c) => c.documentation || c.comment || "", size: 280, cell: (c) => c.documentation ? <span className="whitespace-pre-wrap">{c.documentation}</span> : c.comment ? <span className="text-muted">{c.comment} <span className="text-xs">(warehouse comment)</span></span> : null },
                    // A column with nothing in any row is left out; the note below says how to fill it.
                    ...(hasType ? [{ id: "type", header: "Type", value: (c: CatalogColumn) => typeOf(c), size: 200, cell: (c: CatalogColumn) => <span className="font-mono text-xs">{typeOf(c)}</span> }] : []),
                    ...(hasDeclared ? [{ id: "declared", header: "Declared", value: (c: CatalogColumn) => c.declared_type ?? "", size: 200, cell: (c: CatalogColumn) => <span className={c.declared_type && c.warehouse_type && c.declared_type.toLowerCase() !== c.warehouse_type.toLowerCase() ? "font-mono text-xs text-warn" : "font-mono text-xs text-muted"}>{c.declared_type ?? "—"}</span> }] : []),
                    { id: "nullable", header: "Nullable", value: (c) => c.warehouse_nullable ?? c.declared_nullable ?? "", size: 100, cell: (c) => <span className="text-muted">{c.warehouse_nullable ?? c.declared_nullable ?? "—"}</span> },
                  ])}
                />
              ) : (
                <EmptyState title={table.columns.length ? "No column matches." : "No columns are declared or reported for this table."} nextStep={table.columns.length ? "Clear the column filter to see the declared columns." : "Declare table columns in the project config files, then rebuild the catalog."} />
              )}
              {shown.length && (!hasType || !hasDeclared) ? (
                <p className="m-0 mt-2 text-xs text-muted">
                  {!hasType ? "Types appear once the catalog is checked against the warehouse. " : ""}
                  {!hasDeclared ? "Declared types appear once the table's columns are declared in the project's config files." : ""}
                </p>
              ) : null}
            </Section>
          </div>
          <aside aria-label="About this table" className="grid min-h-0 min-w-0 content-start gap-3 overflow-auto">
            <h2 className="m-0 text-sm font-semibold">About this table</h2>
            <FactList className="grid-cols-1 sm:grid-cols-1 lg:grid-cols-1">
              <Fact label="Schema">{table.schema || "—"}</Fact>
              <Fact label="Type">{(table.warehouse_kind ?? table.declared_kind ?? "table").toLowerCase()}</Fact>
              <Fact label="Data source">{doc.warehouse ?? "Not compared"}</Fact>
              <Fact label="In warehouse">{table.warehouse_checked ? (table.in_warehouse ? "Yes" : "Not found") : "Not checked"}</Fact>
              <Fact label="Written by">
                <Links code={code} labels={table.writers} kind="tasks" />
              </Fact>
              <Fact label="Read by">
                <Links code={code} labels={table.readers} kind="tasks" />
              </Fact>
            </FactList>
          </aside>
        </div>
      ) : on === "data" ? (
        <TableData code={code} table={table.name} />
      ) : on === "lineage" ? (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
          <div className="flex shrink-0 flex-wrap items-center gap-3">
            <SelectField compact label="Direction" value={direction} onChange={(v) => setDirection(v as typeof direction)}>
              <option value="both">Upstream and downstream</option>
              <option value="up">Upstream only</option>
              <option value="down">Downstream only</option>
            </SelectField>
            <SelectField compact label="Depth" value={depth} onChange={setDepth}>
              {["1", "2", "3", "4"].map((d) => (
                <option key={d} value={d}>
                  {d} step{d === "1" ? "" : "s"}
                </option>
              ))}
            </SelectField>
            <div role="group" aria-label="Lineage view" className="inline-flex rounded-md border border-border p-0.5 text-sm">
              {([false, true] as const).map((list) => (
                <button key={String(list)} type="button" aria-pressed={asList === list} onClick={() => setAsList(list)} className={cn("cursor-pointer rounded-sm px-2.5 py-1", asList === list ? "bg-fg/10 font-medium text-fg" : "text-muted hover:text-fg")}>
                  {list ? "List" : "Graph"}
                </button>
              ))}
            </div>
            <span className="pb-1 text-xs text-muted">{asList ? "Every table that feeds this one, or is fed by it." : "Expand a table to follow its columns."}</span>
          </div>
          {asList ? (
            <DataTable
              label="Upstream and downstream tables"
              data={impact(doc, table.name, Number(depth), direction)}
              empty="No table feeds this one or is fed by it."
              nextStep="Declare task sources and targets in the project config files, then rebuild the catalog."
              columns={columnsOf<ImpactRow>([
                { id: "direction", header: "Direction", value: (r) => r.direction, size: 130 },
                { id: "table", header: "Table", value: (r) => r.table, size: 300, cell: (r) => <Link className={link} to={catalogPath(code, "tables", r.table)}>{r.table}</Link> },
                { id: "steps", header: "Steps away", value: (r) => r.steps, size: 120 },
                { id: "task", header: "Through task", value: (r) => r.task, size: 300, cell: (r) => <Link className={link} to={catalogPath(code, "tasks", r.task)}>{r.task}</Link> },
              ])}
            />
          ) : (
            <div data-card className="flex min-h-72 flex-1 flex-col overflow-hidden rounded-sm border border-border @3xl:min-h-0">
              <TableLineage key={table.name} doc={doc} name={table.name} depth={Number(depth)} direction={direction}/>
            </div>
          )}
        </div>
      ) : on === "columns" ? (
        <Section
          title="Column sources"
          aside={<div className="flex min-w-0 max-w-full flex-wrap items-center gap-3 [&_label]:max-w-full [&_select]:max-w-full">
            {writers.length>1?<SelectField compact label="Writing task" value={writer} onChange={setWriter}><option value="">All writing tasks</option>{writers.map(task=><option key={task.label} value={task.label}>{task.label}</option>)}</SelectField>:null}
            <SelectField compact label="Column" value={column} onChange={setColumn}>
              <option value="">All columns</option>
              {table.columns.map((c) => (
                <option key={c.name} value={c.name}>
                  {c.name}
                </option>
              ))}
            </SelectField>
          </div>}
        >
          <ColumnSources code={code} doc={doc} edges={edges} tasks={writers.filter(task=>!writer||task.label===writer)} target={table.name} column={column} />
        </Section>
      ) : on === "definition" ? (
        <Section title="Live definition">
          {table.ddl ? (
            <div className="relative">
              <pre tabIndex={0} aria-label={`Live definition of ${table.name}`} className="m-0 max-h-[32rem] overflow-auto whitespace-pre-wrap break-words rounded-sm border border-border bg-surface-2 p-3 pr-11 font-mono text-xs text-fg">{liveScript}</pre>
              <CopyButton text={liveScript} label={table.grants?.length ? "Copy the live definition and grants" : "Copy the live definition"} done={table.grants?.length ? "Definition and grants copied." : "Definition copied."} className="absolute right-1.5 top-1.5 bg-surface-2" />
            </div>
          ) : (
            <Notice info>{table.ddl_problem ?? `${table.name}: rebuild the catalog to read its live definition.`}</Notice>
          )}
          {table.ddl ? (
            <p className="m-0 mt-2 text-xs text-muted">
              As the warehouse returned it when the catalog was built, manual changes included; not generated from the table contract.
              {table.grants?.length ? null : ` ${table.grants ? "The warehouse lists no grants on this table." : table.grants_problem ? `${upperFirst(table.grants_problem.replace(`${table.name}: `, ""))}.` : ""}`}
            </p>
          ) : null}
        </Section>
      ) : on === "history" ? (
        <Section title="Recent writes">
          {writers.some((w) => w.runs.length === 0) ? <p className="mt-0 text-xs text-muted">No run is recorded for {writers.filter((w) => w.runs.length === 0).map((w) => w.label).join(", ")}.</p> : null}
          {history.length ? (
            <DataTable
              label="Recent writes"
              data={history}
              columns={columnsOf<(typeof history)[number]>([
                { id: "task", header: "Task", value: (r) => r.task, size: 280, cell: (r) => <Link className={link} to={catalogPath(code, "tasks", r.task)}>{r.task}</Link> },
                { id: "run", header: "Run", value: (r) => r.pipeline_run_id, size: 90, cell: (r) => <RunLabel id={r.pipeline_run_id} label={r.run_label} to={runPath(code, r.pipeline, r.pipeline_run_id)} /> },
                { id: "status", header: "Status", value: (r) => r.status, size: 130, cell: (r) => <StatusBadge quiet status={r.status} /> },
                { id: "started", header: "Started", value: (r) => r.start, size: 190, cell: (r) => <When iso={r.start} /> },
                { id: "duration", header: "Duration", value: (r) => (r.start && r.end ? new Date(r.end).getTime() - new Date(r.start).getTime() : null), size: 110, cell: (r) => formatDuration(r.start, r.end) },
                { id: "rows", header: "Rows", value: (r) => (r.insert_count ?? 0) + (r.update_count ?? 0) + (r.delete_count ?? 0), size: 120, cell: (r) => [["+", r.insert_count], ["~", r.update_count], ["−", r.delete_count]].filter(([, n]) => n).map(([sign, n]) => `${sign}${n}`).join(" ") || "—" },
              ])}
            />
          ) : (
            <EmptyState title="No task that writes this table has a recorded run." nextStep="Run a task that writes this table, then rebuild the catalog." />
          )}
        </Section>
      ) : (
        <div className="grid min-w-0 grid-cols-1 gap-4">
          <Section title={`Rules (${rules.length})`}>
            {rules.length ? (
              <ul className="m-0 grid list-none gap-2 p-0 text-[13px]">
                {rules.map((r) => {
                  const last = r.observations[0];
                  return (
                    <li key={r.id} className="flex flex-wrap items-center gap-2">
                      {last ? <StatusBadge status={last.status} /> : <span className="text-muted">No result</span>}
                      <span className="font-medium">{r.name}</span>
                      <span className="text-muted">{r.type.toLowerCase()}, {r.level.toLowerCase()}{last?.observed ? `; observed ${last.observed}` : ""}</span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <EmptyState title="No business rule checks this table." nextStep="Configure business rules on a task for this table, then rebuild the catalog." />
            )}
          </Section>
          <Section
            title={`${showAll ? "Everything checked" : "Gaps"} (${gaps.length})`}
            aside={
              <label className="flex cursor-pointer items-center gap-2 text-xs text-muted">
                <input type="checkbox" checked={showAll} onChange={(event) => setShowAll(event.target.checked)} />
                Show matched and undeclared too
              </label>
            }
          >
            {gaps.length ? <GapRows code={code} gaps={gaps} /> : <EmptyState title={table.warehouse_checked ? "No gaps: every checked attribute matches or is not declared." : "The warehouse was not compared in this build."} nextStep="Use Check now on Home’s Quality tab to compare declared tables with the warehouse." />}
          </Section>
        </div>
      )}
    </ObjectPage>
  );
}

type Gap = CatalogDoc["gaps"][number];

function GapRows({ code, gaps }: { code: string; gaps: CatalogDoc["gaps"] }) {
  return (
    <DataTable find
      label="Gaps"
      empty="No gaps recorded."
      nextStep="Compare declared tables with the warehouse, then rebuild the catalog."
      data={gaps}
      columns={columnsOf<CatalogDoc["gaps"][number]>([
        { id: "object", header: "Object", value: (g) => `${g.table}${g.column ? `.${g.column}` : ""}`, size: 300, cell: (g) => <span className="font-mono text-xs"><Link className={link} to={catalogPath(code, "tables", g.table)}>{g.table}</Link>{g.column ? `.${g.column}` : ""}</span> },
        { id: "attribute", header: "Attribute", value: (g) => g.attribute, size: 150, cell: (g) => g.attribute.toLowerCase().replace(/_/g, " ") },
        { id: "state", header: "State", value: (g) => g.state, size: 140, cell: (g) => g.state.toLowerCase().replace(/_/g, " ") },
        // Declared and deployed values exist only for schema gaps; a list of lineage gaps leaves the columns out.
        ...(gaps.some((g) => g.declared) ? [{ id: "declared", header: "Declared", value: (g: Gap) => g.declared ?? "", size: 160, cell: (g: Gap) => <span className="font-mono text-xs">{g.declared ?? "—"}</span> }] : []),
        ...(gaps.some((g) => g.deployed) ? [{ id: "deployed", header: "Deployed", value: (g: Gap) => g.deployed ?? "", size: 160, cell: (g: Gap) => <span className="font-mono text-xs">{g.deployed ?? "—"}</span> }] : []),
        { id: "why", header: "Why", value: (g) => g.reason, size: 380, cell: (g) => <span className="text-muted">{g.reason}</span> },
        { id: "remedy", header: "Next step", value: gapRemedy, size: 320, cell: (g) => <span className="text-muted">{gapRemedy(g)}</span> },
      ])}
    />
  );
}

/** Every schema and lineage gap, with the state to filter by. */
export function GapsObject({ code, doc }: { code: string; doc: CatalogDoc }) {
  const [state, setState] = React.useState("OPEN");
  const states = [...new Set(doc.gaps.map((g) => g.state))].sort();
  const shown = doc.gaps.filter((g) => (state === "ALL" ? true : state === "OPEN" ? isOpenGap(g) : g.state === state));
  return (
    <ObjectPage header={
      <>
      <Crumbs code={code} trail={[{ label: "Gaps" }]} />
      <Title icon={TriangleAlert} name="Schema and lineage gaps" />
      <p className="m-0 text-[13px] text-muted">Where what the project declares, what the warehouse holds and what the SQL reads disagree. Unchecked comparisons are never counted as matched.</p>
      <SelectField compact label="Show" value={state} onChange={setState}>
        <option value="OPEN">Open gaps</option>
        <option value="ALL">Everything checked</option>
        {states.map((s) => (
          <option key={s} value={s}>
            {s.toLowerCase().replace(/_/g, " ")}
          </option>
        ))}
      </SelectField>
      </>
    }>
      <Card className="overflow-x-auto">{shown.length ? <GapRows code={code} gaps={shown.slice(0, 500)} /> : <EmptyState title="Nothing to show for this selection." nextStep="Clear the state filter, or compare declared tables with the warehouse and rebuild the catalog." />}</Card>
      {shown.length > 500 ? <p className="m-0 text-xs text-muted">The first 500 of {shown.length} are shown; narrow it by state.</p> : null}
    </ObjectPage>
  );
}

/** Every table of the project in one sortable list: how fresh it is, whether it is checked and documented. */
export function TablesList({ code, doc }: { code: string; doc: CatalogDoc }) {
  const [now] = React.useState(() => Date.now());
  const [text, setText] = React.useState("");
  const [schema, setSchema] = React.useState("");
  const tables = doc.tables.filter((t) => !t.external);
  const schemas = [...new Set(tables.map((t) => t.schema))].sort();
  const rows = tables
    .filter((t) => (!schema || t.schema === schema) && (!text || t.name.toLowerCase().includes(text.toLowerCase())))
    .map((t) => {
      const writers = t.writers.map((w) => doc.tasks.find((task) => task.label === w)).filter((w): w is CatalogTask => Boolean(w));
      const last = writers.flatMap((w) => w.runs).filter((r) => r.end).sort((a, b) => (b.end ?? "").localeCompare(a.end ?? ""))[0];
      return { table: t, last: last?.end ?? null, documented: writers.some((w) => w.documentation), gaps: doc.gaps.filter((g) => g.table === t.name && isOpenGap(g)).length };
    });
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3 p-4">
      <Title icon={Table2} name="All tables" />
      <div className="flex flex-wrap items-center gap-3">
        <label className="grid gap-1 text-xs text-muted">
          Find a table
          <input type="search" value={text} onChange={(event) => setText(event.target.value)} placeholder="Name contains…" className="h-control w-64 rounded-md border border-border-strong bg-surface px-2 text-sm text-fg" />
        </label>
        <SelectField compact label="Schema" value={schema} onChange={setSchema}>
          <option value="">All schemas</option>
          {schemas.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </SelectField>
        <span className="pb-2 text-xs text-muted">{rows.length} of {tables.length} tables</span>
      </div>
      <div data-scroll-area className="min-h-0 flex-1 overflow-auto rounded-lg border border-border">
        <DataTable
          label="All tables"
          data={rows}
          empty="No table matches."
          nextStep="Clear the filters, or declare tables in the project config files and rebuild the catalog."
          initialSort={[{ id: "table", desc: false }]}
          columns={columnsOf<(typeof rows)[number]>([
            { id: "table", header: "Table", value: (r) => r.table.name, size: 300, cell: (r) => <Link className={`font-medium ${link}`} to={catalogPath(code, "tables", r.table.name)}>{r.table.name}</Link> },
            { id: "written", header: "Last written", value: (r) => r.last, size: 150, cell: (r) => (r.last ? <When iso={r.last} now={now} /> : <span className="text-muted">no run recorded</span>) },
            { id: "writers", header: "Written by", value: (r) => r.table.writers.length, size: 120 },
            { id: "readers", header: "Read by", value: (r) => r.table.readers.length, size: 110 },
            { id: "rules", header: "Rules", value: (r) => r.table.rules.length, size: 90 },
            { id: "gaps", header: "Open gaps", value: (r) => r.gaps, size: 110, cell: (r) => (r.gaps ? <span className="text-warn">{r.gaps}</span> : "0") },
            { id: "columns", header: "Columns", value: (r) => r.table.columns.length, size: 100 },
            { id: "docs", header: "Documented", value: (r) => (r.documented ? "Yes" : "No"), size: 120, cell: (r) => (r.documented ? "Yes" : <span className="text-muted">No</span>) },
          ])}
        />
      </div>
    </div>
  );
}
