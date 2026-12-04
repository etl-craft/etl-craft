import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { CatalogHome, GapsObject, PipelineObject, TableObject, TaskObject } from "@/components/catalog-pages";
import { CatalogInsights } from "@/components/catalog-insights";
import { CatalogTree } from "@/components/catalog-tree";
import { pipelineGraph, tableLineage, type CatalogDoc, type CatalogTask } from "@/lib/catalog";

const column = (name: string, over: object = {}) => ({ name, data_type: "bigint", comment: null, declared_type: null, warehouse_type: "bigint", declared_nullable: null, warehouse_nullable: "Y", declared: true, warehouse_present: true, engine_managed: false, ...over });
const task = (pipeline: string, code: string, over: object = {}): CatalogTask => ({ label: `${pipeline}.${code}`, pipeline, code, handler: "SQL", run_condition: null, documentation: `${code} does its work.`, documentation_version: 1, target: null, sources: [], script: null, lineage: { state: "derived", reason: null }, mapping: { steps: [], edges: [], source: null, write: { action: "CREATE_TABLE", managed_columns: [], keys: {} } }, script_kind: null, active_flag: "Y", target_active_flag: "Y", retries: 0, retry_on: "TRANSIENT", timeout_seconds: 0, secrets: [], upstream: [], downstream: [], rules: [], runs: [], ...over });
const table = (name: string, over: object = {}) => {
  const [schema, short] = name.split(".");
  return { name, database: "w", schema, table: short, external: false, label: name, declared_kind: null, warehouse_kind: "TABLE", in_warehouse: true, warehouse_checked: true, findings: [], writers: [], readers: [], rules: [], columns: [column("id")], ...over };
};
const doc = {
  schema: "etl-craft/catalog/2", gate_wait_minutes: 60, definition_edges: [{kind:"task",source:"LOAD.a",target:"LOAD.b",edge_kind:"SUCCESS",consume_repairs:"Y"}], generated_at: "2026-11-07T10:00:00+00:00", compared_at: null, project: "demo", environment: "TEST", database: null, warehouse: "trino", sql_dialect: null,
  pipelines: [{ code: "LOAD", name: "LOAD", description: "Loads orders.", schedule: null, triggers: [], auto_restart_condition: "SCHEDULE", refresh_type: "FULL", sla_in_hours: null, tags: [], paused: null, tasks: ["LOAD.a", "LOAD.b"], depends_on: [], depended_on_by: [], runs: [] }],
  tasks: [task("LOAD", "a", { target: "stg.orders" }), task("LOAD", "b", { target: "ods.orders", sources: ["stg.orders"], upstream: [["LOAD.a", "SUCCESS"]] })],
  tables: [table("stg.orders", { writers: ["LOAD.a"], readers: ["LOAD.b"], columns: [column("id"), column("amount", { comment: "In cents" })] }), table("ods.orders", { writers: ["LOAD.b"] })],
  rules: [], scripts: [], table_edges: [{ source: "stg.orders", target: "ods.orders", task: "LOAD.b" }], column_edges: [], triggers: [], gaps: [],
} as unknown as CatalogDoc;

const wrap = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);

describe("the catalog tree", () => {
  it("lists pipelines and warehouse schemas, and narrows to what the search finds, columns included", () => {
    wrap(<CatalogTree code="demo" doc={doc} selected={{}} />);
    expect(screen.getByRole("treeitem", { name: "LOAD" })).toBeTruthy();
    expect(screen.getByRole("treeitem", { name: /^stg \(1\)/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Search the catalog"), { target: { value: "amount" } });
    const tree = screen.getByRole("tree", { name: "Catalog objects" });
    expect(within(tree).getByRole("treeitem", { name: "orders" })).toBeTruthy(); // stg.orders, by its column
    expect(within(tree).queryByRole("treeitem", { name: /^ods/ })).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("1 object match");
  });

  it("moves between items with the arrow keys and opens and closes groups with left and right", () => {
    wrap(<CatalogTree code="demo" doc={doc} selected={{}} />);
    const items = () => screen.getAllByRole("treeitem");
    items()[0]!.focus();
    expect(items()[0]!.tabIndex).toBe(0);
    expect(items()[1]!.tabIndex).toBe(-1); // one stop for Tab; the arrows do the rest
    fireEvent.keyDown(items()[0]!, { key: "ArrowDown" });
    expect(document.activeElement).toBe(items()[1]);
    fireEvent.keyDown(items()[1]!, { key: "End" });
    expect(document.activeElement).toBe(items()[items().length - 1]);
    const pipelines = screen.getByRole("treeitem", { name: /^Pipelines/ });
    pipelines.focus();
    fireEvent.keyDown(pipelines, { key: "ArrowLeft" });
    expect(pipelines.getAttribute("aria-expanded")).toBe("false");
    fireEvent.keyDown(pipelines, { key: "ArrowRight" });
    expect(pipelines.getAttribute("aria-expanded")).toBe("true");
  });

  it("opens what the page shows and closes a group on a click", () => {
    wrap(<CatalogTree code="demo" doc={doc} selected={{ kind: "tasks", name: "LOAD.a" }} />);
    expect(screen.getByRole("treeitem", { name: "a" }).getAttribute("aria-current")).toBe("page");
    fireEvent.click(screen.getByRole("treeitem", { name: /^Pipelines/ }));
    expect(screen.queryByRole("treeitem", { name: "a" })).toBeNull();
  });
});

describe("a table's page", () => {
  it("shows its description from the writing task, its columns with a filter, and who writes and reads it", () => {
    wrap(<TableObject code="demo" doc={doc} name="stg.orders" tab="overview" onTab={() => undefined} />);
    expect(screen.getByText("a does its work.")).toBeTruthy();
    const columns = screen.getByRole("table", { name: "Columns" });
    expect(within(columns).getByText("amount")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Filter columns"), { target: { value: "cents" } });
    expect(within(screen.getByRole("table", { name: "Columns" })).queryByText("id")).toBeNull();
    const about = screen.getByLabelText("About this table");
    expect(within(about).getByRole("link", { name: "LOAD.a" })).toBeTruthy();
    expect(within(about).getByRole("link", { name: "LOAD.b" })).toBeTruthy();
  });

  it("describes the table from its contract first, then a labelled warehouse comment", () => {
    const documented = { ...doc, tables: [table("stg.orders", { writers: ["LOAD.a"], documentation: "One row per order.", columns: [column("id", { documentation: "Order key", comment: "ignored" }), column("amount", { comment: "In cents" })] })] } as unknown as CatalogDoc;
    wrap(<TableObject code="demo" doc={documented} name="stg.orders" tab="overview" onTab={() => undefined} />);
    expect(screen.getByText("One row per order.")).toBeTruthy();
    expect(screen.queryByText("a does its work.")).toBeNull();
    const columns = screen.getByRole("table", { name: "Columns" });
    expect(within(columns).getByText("Order key")).toBeTruthy();
    expect(within(columns).queryByText(/ignored/)).toBeNull();
    expect(within(columns).getByText("(warehouse comment)")).toBeTruthy();
    cleanup();
    const commented = { ...doc, tables: [table("stg.orders", { writers: ["LOAD.a"], warehouse_comment: "Set by hand" })] } as unknown as CatalogDoc;
    wrap(<TableObject code="demo" doc={commented} name="stg.orders" tab="overview" onTab={() => undefined} />);
    expect(screen.getByText("Set by hand")).toBeTruthy();
    expect(screen.getByText(/From the warehouse comment; tables.csv has no documentation/)).toBeTruthy();
  });

  it("shows the live definition, or why there is none", () => {
    const live = { ...doc, tables: [table("stg.orders", { ddl: "CREATE TABLE stg.orders (id bigint, added_by_hand int)", grants: ["GRANT SELECT ON TABLE stg.orders TO ROLE ANALYST;"] }), table("ods.orders", { ddl: null, ddl_problem: "ods.orders is not deployed in the warehouse; run the task that creates it", grants: null, grants_problem: "ods.orders: this warehouse has no table grants" })] } as unknown as CatalogDoc;
    wrap(<TableObject code="demo" doc={live} name="stg.orders" tab="definition" onTab={() => undefined} />);
    expect(screen.getByLabelText("Live definition of stg.orders")).toHaveTextContent("added_by_hand");
    expect(screen.getByLabelText("Live definition of stg.orders")).toHaveTextContent("TO ROLE ANALYST");
    expect(screen.getAllByRole("button", { name: "Copy the live definition and grants" })).toHaveLength(1);
    cleanup();
    wrap(<TableObject code="demo" doc={live} name="ods.orders" tab="definition" onTab={() => undefined} />);
    expect(screen.getByText(/ods.orders is not deployed in the warehouse/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Copy the live definition/ })).toBeNull();
  });

  it("says when a table is not in the build", () => {
    wrap(<TableObject code="demo" doc={doc} name="no.such" tab="overview" onTab={() => undefined} />);
    expect(screen.getByText(/No table no.such in this catalog build/)).toBeTruthy();
  });
});

describe("the catalog graphs", () => {
  it("draws a table's neighbours upstream and downstream", () => {
    const graph = tableLineage(doc, "stg.orders");
    expect(graph.waves).toEqual([["stg.orders"], ["ods.orders"]]);
    expect(graph.depends_on["ods.orders"]).toEqual([["stg.orders", "SUCCESS"]]);
  });

  it("draws a pipeline's tasks by code, in the order they wait", () => {
    const graph = pipelineGraph(doc, doc.pipelines[0]!);
    expect(graph.waves).toEqual([["a"], ["b"]]);
    expect(graph.depends_on.b).toEqual([["a", "SUCCESS"]]);
  });
});

describe("the catalog insights", () => {
  it("counts what is documented, written and read, and lists the tables no task writes", () => {
    wrap(<CatalogInsights code="demo" doc={doc} />);
    expect(screen.getByText("Tasks documented")).toBeTruthy();
    expect(screen.getByText("Tables written by a task")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Tables no task writes" })).toBeTruthy();
  });
});


describe("catalog gap remedies", () => {
  it("names the corrective step and hides unused comparison columns", () => {
    const gaps = [{ table: "stg.orders", column: null, attribute: "LINEAGE", state: "LINEAGE_ERROR", declared: null, deployed: null, reason: "SELECT could not be traced", tasks: ["LOAD.a"] }];
    wrap(<GapsObject code="demo" doc={{ ...doc, gaps }} />);
    const rows = screen.getByRole("table", { name: "Gaps" });
    expect(within(rows).getByRole("columnheader", { name: /^Next step\b/ })).toBeTruthy();
    expect(within(rows).getByText(/Correct the named task's SELECT/)).toBeTruthy();
    expect(within(rows).queryByRole("columnheader", { name: /^Declared\b/ })).toBeNull();
    expect(within(rows).queryByRole("columnheader", { name: /^Deployed\b/ })).toBeNull();
  });
});


it("replaces catalog pipeline run repeats while keeping task-specific run data", () => {
  wrap(<PipelineObject code="demo" doc={doc} name="LOAD" tab="overview" onTab={()=>undefined}/>);
  expect(screen.queryByRole("tab",{name:"Runs"})).toBeNull();
  expect(screen.getByRole("link",{name:"Open pipeline runs"})).toHaveAttribute("href","/projects/demo/runs?pipeline=LOAD");
  cleanup();
  const run={pipeline_run_id:7,task_run_id:11,status:"SUCCESS",start:"2026-11-10T10:00:00Z",end:"2026-11-10T10:00:06Z",insert_count:3,update_count:2,delete_count:1};
  const item=task("LOAD","a",{runs:[run]});
  wrap(<TaskObject code="demo" doc={{...doc,tasks:[item]}} name="LOAD.a" tab="runs" onTab={()=>undefined}/>);
  const recent=screen.getByRole("table",{name:"Recent runs"});
  expect(recent).toHaveTextContent("6s");
  expect(within(recent).getByRole("columnheader",{name:/^Task run\b/})).toBeVisible();
  expect(within(recent).getByText("#11")).toBeVisible();
  expect(recent).toHaveTextContent("+3 ~2 −1");
  expect(screen.getByRole("tab",{name:"Runs"})).toBeVisible();
});

it("keeps mapping edges, stage conditions, rejection expressions and provenance in Column sources", () => {
  const edge={task:"LOAD.a",target_object:"stg.orders",target_column:"total",source_object:"raw.orders",source_column:"amount",transformation:"amount * 2"};
  const item=task("LOAD","a",{target:"stg.orders",sources:["raw.orders"],mapping:{...doc.tasks[0]!.mapping,edges:[edge],steps:[{kind:"source",expression:"raw.orders AS o",name:"o"},{kind:"filter",expression:"amount > 0",name:"",logic:[{label:"Filter",columns:["amount"],expression:"amount > 0"}]}]}});
  const built={...doc,tasks:[item],column_edges:[edge],rules:[{id:7,name:"Positive",type:"REJECT",table:"stg.orders",task:"RULES.check",sql:"total >= 0",logic:[{label:"Reject",columns:["total"],expression:"total >= 0"}]}]} as unknown as CatalogDoc;
  wrap(<TaskObject code="demo" doc={built} name="LOAD.a" tab="lineage" onTab={()=>undefined}/>);
  const sources=screen.getByRole("table",{name:"Column sources"});
  expect(within(sources).getByText("raw.orders.amount")).toBeVisible();
  expect(within(sources).getByText("amount * 2")).toBeVisible();
  expect(within(sources).getAllByText("stg.orders.total")).toHaveLength(1);
  expect(within(sources).getByText("Derived")).toBeVisible();
  const logic=screen.getByRole("table",{name:"Task logic"});
  expect(logic).toHaveTextContent("amount > 0");
  // RULES.check runs the table's rule; the writing task does not, so it does not list it.
  expect(logic).not.toHaveTextContent("total >= 0");
  expect(logic).not.toHaveTextContent("Rules · Positive");
  expect(screen.getByText("o = raw.orders")).toBeVisible();
});

it("keeps declared table-level mapping sources without inventing column lineage", () => {
  const item=task("LOAD","a",{target:"stg.orders",sources:["external:crm.orders"],lineage:{state:"declared",reason:null}});
  wrap(<TaskObject code="demo" doc={{...doc,tasks:[item]}} name="LOAD.a" tab="lineage" onTab={()=>undefined}/>);
  const sources=screen.getByRole("table",{name:"Column sources"});
  expect(sources).toHaveTextContent("stg.orders.(table)");
  expect(sources).toHaveTextContent("crm.orders");
  expect(sources).toHaveTextContent("Declared");
  expect(sources).not.toHaveTextContent(".null");
});

it("keeps table writer reader and schema facts once in Overview", () => {
  wrap(<TableObject code="demo" doc={doc} name="stg.orders" tab="overview" onTab={()=>undefined}/>);
  expect(screen.getAllByText("Written by",{exact:true})).toHaveLength(1);
  expect(screen.getAllByText("Read by",{exact:true})).toHaveLength(1);
  expect(screen.getAllByText("Schema",{exact:true})).toHaveLength(1);
  expect(within(screen.getByLabelText("About this table")).getByRole("link",{name:"LOAD.a"})).toBeVisible();
  expect(screen.getByRole("table",{name:"Columns"})).toHaveTextContent("amount");
});



it("keeps one catalog gap destination while retaining distinct attention facts", () => {
  wrap(<CatalogHome code="demo" doc={doc}/>);
  expect(screen.getAllByRole("link").filter(link=>link.getAttribute("href")==="/projects/demo/catalog/gaps")).toHaveLength(1);
  expect(screen.getByText(/without documentation/)).toBeVisible();
  expect(screen.getByText(/no task writes/)).toBeVisible();
});

it("says why a task's code is hidden instead of fetching it", () => {
  const run={pipeline_run_id:7,task_run_id:11,status:"SUCCESS",start:"2026-11-10T10:00:00Z",end:"2026-11-10T10:00:06Z"};
  const hidden=task("LOAD","a",{runs:[run],source_problem:"LOAD.a: its SQL and script are not shown in this environment; set Show_definition: true under Docs_site"});
  wrap(<TaskObject code="demo" doc={{...doc,tasks:[hidden]}} name="LOAD.a" tab="source" onTab={()=>undefined}/>);
  expect(screen.getByText(/its SQL and script are not shown in this environment/)).toBeVisible();
  expect(screen.queryByText(/as deployed for/)).toBeNull();
});
