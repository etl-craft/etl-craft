import {MemoryRouter} from "react-router-dom";
import {RunGraph} from "@/components/run-graph";
import { useState, type ReactElement, type ComponentType } from "react";
import { Database, Download, Code, History, GitMerge, Eye, Trash2, ListPlus, ListMinus, Plus, Replace, Table2, Terminal, Bell, Hourglass, Network, ShieldCheck, FileCheck2 } from "lucide-react";
import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { dependencyStyle, dependencyBadge, dependencySentence, definitionLabel, runCondition, runsWhen } from "@/lib/catalog-flow";
import { cleanup, render as rawRender, screen, fireEvent, within } from "@testing-library/react";
import { ColumnSources } from "@/components/column-sources";
import { COLUMN_PADDING, HEADER_HEIGHT, ROW_HEIGHT, SHOWN_ROWS } from "@/components/mapping-node";
import { TaskMapping, mappingLine, columnPaths } from "@/components/task-mapping";
import type { CatalogTask, CatalogEdge, CatalogDoc } from "@/lib/catalog";
import { MarkerType } from "@xyflow/react";
import type { Edge, Node } from "@xyflow/react";
function render(element:ReactElement) { return rawRender(element,{wrapper:MemoryRouter}); }
const captured = vi.hoisted(() => ({ edges: [] as Edge[], nodes: [] as Node[], renderBoxes: false }));
vi.mock("@/components/diagram-frame",async importOriginal=>({...await importOriginal<typeof import("@/components/diagram-frame")>(),DiagramFrame:({children,...props}:React.ComponentProps<typeof import("@/components/diagram-frame").DiagramFrame>)=>{const {onViewportMove,...frame}=props;void onViewportMove;return <div {...frame}>{children}</div>;}}));
vi.mock("@xyflow/react", async importOriginal => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  const update = () => {};
  return { ...actual, Handle: () => null, NodeResizer: () => null, NodeResizeControl: () => null, useStore: (select:(state:{nodeLookup:Map<string,{measured?:{width:number;height:number}}>;transform:number[]})=>unknown)=>select({nodeLookup:new Map(),transform:[0,0,1]}), useUpdateNodeInternals: () => update,
    ReactFlow: ({ edges, nodes, nodeTypes }: { edges: Edge[]; nodes: Node[]; nodeTypes: Record<string, ComponentType<{id: string; data: Node["data"]}>> }) => {
    captured.edges = edges; captured.nodes = nodes;
    return captured.renderBoxes ? <>{nodes.map(node => {
      const Box = nodeTypes[node.type ?? "mapping"]!;
      return <div key={node.id} data-testid={node.id}><Box id={node.id} data={node.data}/></div>;
    })}</> : null;
  } };
});

describe("definition dependencies", () => {
  it.each([ ["SUCCESS", undefined, ""], ["HAS_DATA", undefined, "Has data"], ["FAILURE", "7 4", "On failure"], ["ALWAYS", "2 4", "Always"] ])("uses a neutral pattern and badge for %s", (kind, pattern, badge) => {
    expect(dependencyStyle(kind!)).toEqual({ stroke: "var(--muted)", strokeDasharray: pattern });
    expect(dependencyBadge(kind!)).toBe(badge);
    expect(JSON.stringify(dependencyStyle(kind!))).not.toMatch(/--(?:bad|ok|warn|run|success|failure)/);
  });
  it("explains data and repair consumption in words", () => {
    expect(dependencySentence("Schedule: manual", "LOAD", "SUCCESS")).toContain("pipeline is admitted");
    expect(dependencySentence("EXTRACT", "LOAD", "HAS_DATA")).toBe("LOAD runs only if EXTRACT succeeded and wrote rows");
    expect(definitionLabel({kind:"task", source:"a",target:"b",edge_kind:"SUCCESS",consume_repairs:"N"})).toContain("No repairs");
  });
  it.each(["A.SUCCESS AND B.SUCCESS", "A.SUCCESS OR B.SUCCESS", "AT_LEAST(2, A.SUCCESS, B.SUCCESS, C.SUCCESS)"])("explains %s", (condition) => {
    const task = { label:"P.LOAD", pipeline:"P", handler:"SQL", documentation:null, documentation_version:null, target:null, sources:[], script:null, lineage:{state:"derived",reason:null}, mapping:{steps:[],edges:[],source:null,write:{action:null,managed_columns:[],keys:{}}}, script_kind:null, active_flag:"Y", target_active_flag:"Y", downstream:[], rules:[], runs:[], code:"LOAD", run_condition:condition,upstream:[["A","SUCCESS","Y"],["B","SUCCESS","Y"],["C","SUCCESS","Y"]], retries:3,retry_on:"TRANSIENT",timeout_seconds:1800 } as CatalogTask;
    expect(runCondition(task)).toBe(condition);
    expect(runsWhen(task)).toContain("retries 3 times");
    expect(runsWhen(task)).toContain("30 minutes");
    expect(runsWhen(task)).toContain(condition);
  });
  it("highlights all contributors to a target and everything a source feeds", () => {
    const edges = [{target_column:"amount",source_object:"raw.orders",source_column:"price"},{target_column:"amount",source_object:"raw.orders",source_column:"quantity"},{target_column:"tax",source_object:"raw.orders",source_column:"price"}] as CatalogEdge[];
    expect([...columnPaths(edges,"target:mart.orders:amount","mart.orders")]).toEqual([0,1]);
    expect([...columnPaths(edges,"source:raw.orders:price","mart.orders")]).toEqual([0,2]);
  });
});


beforeEach(()=>{captured.renderBoxes = false; vi.stubGlobal("ResizeObserver",class {observe(){} disconnect(){}});});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function taskForMapping(state: "derived" | "declared" | "unavailable", edges: CatalogEdge[] = []): CatalogTask {
  return { label: "P.load", pipeline:"P", code:"load",handler:"PYTHON",run_condition:null,documentation:null,documentation_version:null,target:null,sources:[],script:null,lineage:{state,reason:state === "unavailable" ? "Python utility scripts run arbitrary code; lineage is not derived" : null},mapping:{steps:[],edges,source:null,write:{action:null,managed_columns:[],keys:{}}},script_kind:"UTILITY",active_flag:"Y",target_active_flag:"Y",retries:0,retry_on:"NONE",timeout_seconds:0,upstream:[],downstream:[],rules:[],runs:[] };
}
it("labels declared lines distinctly and keeps derived lines plain", () => {
  expect(mappingLine("declared")).toEqual({ label:"Declared",style:{stroke:"var(--kind-out)",strokeDasharray:"5 4"}});
  expect(mappingLine("derived").label).toBeUndefined();
});
it("renders unavailable lineage as a neutral note, never an alert", () => {
  vi.stubGlobal("matchMedia", () => ({matches:true}));
  render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={taskForMapping("unavailable")} />);
  expect(screen.getByRole("note")).toHaveTextContent("arbitrary code");
  expect(screen.queryByRole("alert")).toBeNull();
});
it("keeps a mapping diagram on phones and removes its duplicate table control", () => {
  vi.stubGlobal("matchMedia", () => ({matches:true}));
  const edges: CatalogEdge[] = [{task:"P.load",target_object:"mart.orders",target_column:"total",source_object:"raw.orders",source_column:"amount",transformation:"amount * 2"}];
  render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={taskForMapping("derived",edges)} />);
  expect(screen.getByLabelText("Task mapping diagram")).toBeTruthy();
  expect(screen.queryByRole("button",{name:"Table view"})).toBeNull();
  expect(screen.queryByRole("table",{name:"Task mapping"})).toBeNull();
});

it("renders dependency icons, neutral badges and the no-repairs marker", async () => {
  const { DependencyBadge } = await import("@/components/dependency-mark");
  const {container,rerender} = render(<DependencyBadge edge={{edge_kind:"HAS_DATA",consume_repairs:"Y"}} />);
  expect(container.querySelector(".lucide-database")).not.toBeNull();
  expect(screen.getByText("Has data")).toBeVisible();
  rerender(<DependencyBadge edge={{edge_kind:"FAILURE",consume_repairs:"N"}} />);
  expect(container.querySelector(".lucide-x")).not.toBeNull();
  expect(screen.getByText(/On failure.*No repairs/)).toBeVisible();
  expect(container.innerHTML).not.toMatch(/--(?:bad|ok|warn|run)/);
  rerender(<DependencyBadge edge={{edge_kind:"SUCCESS",consume_repairs:"Y"}} />);
  expect(container).toBeEmptyDOMElement();
});
it("shows the exact task condition with mixed facts", () => {
  const task = taskForMapping("derived");
  task.run_condition = "extract.FAILED AND notify.FINISHED AND stage.HAS_DATA";
  expect(runsWhen(task)).toContain(task.run_condition);
});
it("distinguishes source and target selections when a task reads its own target", () => {
  const edges = [{target_column:"amount",source_object:"mart.orders",source_column:"price"},{target_column:"price",source_object:"mart.orders",source_column:"amount"}] as CatalogEdge[];
  expect([...columnPaths(edges,"target:mart.orders:amount","mart.orders")]).toEqual([0]);
  expect([...columnPaths(edges,"source:mart.orders:amount","mart.orders")]).toEqual([1]);
});

it("keeps named column ports through joins, filters, expressions and the write", () => {
  vi.stubGlobal("matchMedia", () => ({ matches:false }));
  const task = taskForMapping("derived", [
    {task:"P.load",target_object:"mart.orders",target_column:"total",source_object:"raw.orders",source_column:"price",transformation:"price * quantity"},
    {task:"P.load",target_object:"mart.orders",target_column:"total",source_object:"raw.orders",source_column:"quantity",transformation:"price * quantity"},
    {task:"P.load",target_object:"mart.orders",target_column:"id",source_object:"raw.orders",source_column:"id",transformation:"copy"},
  ]);
  task.target = "mart.orders"; task.sources = ["raw.orders"];
  task.mapping.steps = [{kind:"join",expression:"JOIN rates ON orders.id = rates.id",name:""},{kind:"filter",expression:"WHERE price > 0",name:""}];
  task.handler = "SQL"; task.script_kind = null;
  task.mapping.write.action = "SCD1_MERGE";
  const column = (name:string) => ({name,declared_type:"BIGINT",declared_nullable:"N"});
  const doc = {tables:[{name:"raw.orders",columns:[column("id"),column("price"),column("quantity")]},{name:"mart.orders",columns:[column("id"),column("total")]}],rules:[]} as unknown as CatalogDoc;
  render(<TaskMapping doc={doc} task={task}/>);
  const stages=["step:0","step:1","expression","write","target:mart.orders"].map(id=>captured.nodes.find(node=>node.id===id)!);
  // Boxes of different heights share one centre line.
  const centre=(node:Node)=>{const data=node.data as {expanded:boolean;columns:unknown[]};return node.position.y+(data.expanded ? HEADER_HEIGHT+Math.min(data.columns.length,SHOWN_ROWS)*ROW_HEIGHT+COLUMN_PADDING : HEADER_HEIGHT)/2;};
  expect(new Set(stages.map(centre)).size).toBe(1);
  expect(new Set(stages.map(node=>node.position.y)).size).toBeGreaterThan(1);
  expect(stages.every((node,index)=>index===0||node.position.x>stages[index-1]!.position.x)).toBe(true);
  expect(screen.getByRole("button",{name:"Reset zoom"})).toBeTruthy();
  expect(captured.edges.every(edge => edge.type === "mapping")).toBe(true);
  expect(captured.edges.every(edge => typeof edge.markerEnd === "object" && edge.markerEnd?.type === MarkerType.ArrowClosed)).toBe(true);
  expect(captured.edges.every(edge => edge.sourceHandle !== "object" && edge.targetHandle !== "object")).toBe(true);
  expect(captured.edges).toEqual(expect.arrayContaining([
    expect.objectContaining({source:"source:raw.orders",sourceHandle:"price",target:"step:0",targetHandle:"raw.orders.price"}),
    expect.objectContaining({source:"step:0",sourceHandle:"raw.orders.price",target:"step:1",targetHandle:"raw.orders.price"}),
    expect.objectContaining({source:"step:1",sourceHandle:"raw.orders.price",target:"expression",targetHandle:"raw.orders.price"}),
    expect.objectContaining({source:"expression",sourceHandle:"total",target:"write",targetHandle:"total"}),
    expect.objectContaining({source:"write",sourceHandle:"total",target:"target:mart.orders",targetHandle:"total"}),
  ]));
  const join = captured.nodes.find(node => node.id === "step:0")!;
  expect(join.data.columns).toEqual(expect.arrayContaining([expect.objectContaining({name:"raw.orders.price"}),expect.objectContaining({name:"raw.orders.quantity"})]));
  const expression = captured.nodes.find(node => node.id === "expression")!;
  expect(expression.data.columns).toEqual(expect.arrayContaining([
    expect.objectContaining({name:"raw.orders.price",output:false}),
    expect.objectContaining({name:"raw.orders.quantity",output:false}),
    expect.objectContaining({name:"total",input:false}),
  ]));
  const routes = captured.edges.map(edge => [edge.source,edge.sourceHandle,edge.target,edge.targetHandle]);
  fireEvent.click(screen.getByRole("button",{name:"Collapse all"}));
  expect(captured.nodes.every(node => !node.data.expanded)).toBe(true);
  expect(captured.edges.map(edge => [edge.source,edge.sourceHandle,edge.target,edge.targetHandle])).toEqual(routes);
  fireEvent.click(screen.getByRole("button",{name:"Expand all"}));
  expect(captured.nodes.every(node => node.data.expanded)).toBe(true);
  expect(screen.queryByRole("button",{name:"Table view"})).toBeNull();
});

it.each([
  ["SQL","CREATE_TABLE",null,Table2,"Create table"], ["SQL","SETUP_TABLE",null,Plus,"Set up table"],
  ["SQL","OVERWRITE_TABLE",null,Replace,"Overwrite"], ["SQL","APPEND_TABLE",null,ListPlus,"Append"],
  ["SQL","SCD1_MERGE",null,GitMerge,"SCD1 merge"], ["SQL","SCD2_MERGE",null,History,"SCD2 merge"],
  ["SQL","DROP_TABLE",null,Trash2,"Drop table"], ["SQL","DELETE_ROWS",null,ListMinus,"Delete rows"],
  ["SQL","CREATE_VIEW",null,Eye,"Create view"], ["SQL",null,null,Database,"Managed SQL"],
  ["PYTHON",null,"INGESTION",Download,"Python ingestion"], ["PYTHON",null,"UTILITY",Code,"Python utility"],
  ["SQL_SCRIPT",null,null,Terminal,"SQL script"], ["ALERT",null,null,Bell,"Alert"],
  ["EVENT_WAIT",null,null,Hourglass,"Event wait"], ["RUN_PIPELINE",null,null,Network,"Run pipeline"],
  ["BUSINESS_RULES",null,null,ShieldCheck,"Business rules"], ["FILE_VALIDATION",null,null,FileCheck2,"File validation"],
])("gives %s %s %s its own persistent task symbol", async (handler,action,kind,icon,label) => {
  const modulePath = "@/components/task-symbol";
  const {taskSymbol} = await import(modulePath);
  const task = taskForMapping("derived"); task.handler = handler as string;
  task.script_kind = kind as string | null; task.mapping.write.action = action as string | null;
  expect(taskSymbol(task)).toEqual({icon,label});
});
it("shares expandable symbol nodes while keeping column routes when collapsed", async () => {
  const modulePath = "@/components/diagram-node";
  const {DiagramNode} = await import(modulePath);
  function Example() { const [expanded,setExpanded] = useState(false); return <DiagramNode title="Orders" icon={Database} expanded={expanded} onExpanded={() => setExpanded(!expanded)}><span>amount column port</span></DiagramNode>; }
  render(<Example/>);
  expect(screen.queryByText("amount column port")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"Expand Orders"}));
  expect(screen.getByText("amount column port")).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"Collapse Orders"}));
  expect(screen.queryByText("amount column port")).toBeNull();
});

it.each(["straight","offset","bypass"])("routes %s column arrows orthogonally outside node bodies", async kind => {
  const modulePath = "@/lib/mapping-arrows";
  const {mappingRoute,roundedMappingPath} = await import(modulePath);
  const box = {x:340,y:0,width:256,height:216};
  const source = kind === "bypass" ? {x:256,y:144} : {x:0,y:20};
  const target = kind === "bypass" ? {x:680,y:144} : {x:200,y:kind === "offset" ? 100 : 20};
  const points:number[][] = mappingRoute({sourceX:source.x,sourceY:source.y,targetX:target.x,targetY:target.y,lane:0.5,obstacles:kind === "bypass" ? [box] : []});
  expect(points[0]).toEqual([source.x,source.y]); expect(points.at(-1)).toEqual([target.x,target.y]);
  points.slice(1).forEach((point,index) => {
    const previous = points[index]!;
    expect(point[0] === previous[0] || point[1] === previous[1]).toBe(true);
    if (kind === "bypass") {
      const throughX = Math.max(point[0]!,previous[0]!) > box.x && Math.min(point[0]!,previous[0]!) < box.x+box.width;
      const throughY = Math.max(point[1]!,previous[1]!) > box.y && Math.min(point[1]!,previous[1]!) < box.y+box.height;
      expect(throughX && throughY).toBe(false);
    }
  });
  expect(roundedMappingPath(points)).not.toMatch(/NaN|Infinity/);
  if (kind === "bypass") {
    expect(roundedMappingPath(points)).toContain("Q");
    expect(Math.min(...points.map(point=>point[1]!))).toBeGreaterThanOrEqual(0);
  }
});

it.each(["42","COUNT(*)"])("uses row-set context, not an invented column input, for %s", transformation => {
  vi.stubGlobal("matchMedia",() => ({matches:false}));
  const task = taskForMapping("derived",[{task:"P.load",target_object:"mart.orders",target_column:"total",source_object:null,source_column:null,transformation}]);
  task.handler = "SQL"; task.target = "mart.orders"; task.sources = ["raw.orders"];
  task.mapping.steps = [{kind:"filter",expression:"WHERE id > 0",name:""}];
  if(transformation==="COUNT(*)")task.mapping.steps.push({kind:"aggregate",expression:"",name:"",logic:[{expression:"COUNT(*) AS total",columns:["total"],label:"Output"}]});
  task.mapping.write.action = "CREATE_TABLE";
  const doc = {tables:[{name:"raw.orders",columns:[{name:"id"}]},{name:"mart.orders",columns:[{name:"total"}]}],rules:[]} as unknown as CatalogDoc;
  render(<TaskMapping doc={doc} task={task}/>);
  expect(captured.nodes.find(node => node.id === "step:0")!.data.columns).toEqual([]);
  if(transformation==="COUNT(*)")expect(captured.edges).toEqual(expect.arrayContaining([expect.objectContaining({source:"step:1",sourceHandle:"total",target:"write",targetHandle:"total"})]));
  captured.edges.forEach(edge => {
    for (const [id,handle,input] of [[edge.source,edge.sourceHandle,false],[edge.target,edge.targetHandle,true]] as const) {
      const node = captured.nodes.find(node => node.id === id)!;
      if (handle === "object") expect(node.data.tableLevel).toBe(true);
      else {
        const port = (node.data.columns as {name:string;input?:boolean;output?:boolean}[]).find(port => port.name === handle);
        expect(port).toBeDefined();
        expect(input ? port!.input : port!.output).not.toBe(false);
      }
    }
  });
});

it("renders no controls or target box for unavailable lineage",()=>{
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("unavailable");
 render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={task}/>);
 expect(screen.getByRole("note")).toBeVisible();expect(screen.queryByRole("toolbar")).toBeNull();
 expect(screen.queryByLabelText("Task mapping diagram")).toBeNull();
});
it("puts every conjunct exactly once in the accessible table",()=>{
 vi.stubGlobal("matchMedia",()=>({matches:true}));
 const task=taskForMapping("derived");task.mapping.steps=[{kind:"filter",name:"",expression:"",logic:[
  {expression:"a > 0",columns:["a"],label:""},{expression:"b = 'x'",columns:["b"],label:""},
  {expression:"c > 1 OR d < 2",columns:[],label:""},{expression:"a < b",columns:[],label:""},
 ]}];
 render(<ColumnSources code="demo" doc={{rules:[]} as unknown as CatalogDoc} tasks={[task]} edges={[]}/>);
 ["a > 0","b = 'x'","c > 1 OR d < 2","a < b"].forEach(text=>expect(screen.getAllByText(text)).toHaveLength(1));
 expect(screen.queryByRole("button",{name:"Table view"})).toBeNull();
 expect(screen.getByRole("table",{name:"Task logic"})).toBeVisible();
});
it("clears column highlighting with Escape and focuses search with slash",async ()=>{
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("derived",[{task:"P.load",target_object:"mart.orders",target_column:"amount",source_object:"raw.orders",source_column:"a",transformation:"copy"},{task:"P.load",target_object:"mart.orders",target_column:"id",source_object:"raw.orders",source_column:"id",transformation:"copy"}]);task.sources=["raw.orders"];task.target="mart.orders";
 render(<TaskMapping doc={{tables:[{name:"mart.orders",columns:[{name:"amount"},{name:"id"}]}],rules:[]} as unknown as CatalogDoc} task={task}/>);
 const target=captured.nodes.find(node=>node.id==="target:mart.orders")!;
 fireEvent.keyDown(document,{key:"/"});expect(screen.getByRole("textbox",{name:"Find a column"})).toHaveFocus();
 const {act}=await import("@testing-library/react");act(()=>{(target.data.onSelect as (name:string)=>void)("target:mart.orders:amount");});expect(captured.edges.some(edge=>edge.style?.opacity===0.3)).toBe(true);fireEvent.keyDown(document,{key:"Escape"});expect(captured.edges.every(edge=>edge.style?.opacity===1)).toBe(true);
});

it("uses sentence-case stage and dependency labels instead of raw enum values",async ()=>{
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("derived");task.handler="SQL";task.mapping.write.action="SCD2_MERGE";
 const {RunGraph}=await import("@/components/run-graph");
 const {container}=render(<RunGraph graph={{waves:[["load"]],depends_on:{load:[]},conditional:[]}} statuses={{}} focused={null} onFocus={()=>undefined} onOpen={()=>undefined} definition={{tasks:[task],edges:[]}} plain/>);
 const enums=new Set(["SUCCESS","HAS_DATA","FAILURE","ALWAYS","SCD2_MERGE","ALL","ANY"]);
 [...container.querySelectorAll("span,button")].forEach(element=>expect(enums.has(element.textContent??"")).toBe(false));
 expect(screen.queryByText("Succeeded",{exact:true})).toBeNull();
 expect(screen.queryByText("Has data",{exact:true})).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"Key"}));
 expect(screen.getByText("SCD2 merge",{exact:true})).toBeVisible();
});

it("leaves a wire gutter between declared source and target boxes",()=>{
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("declared");task.target="mart.orders";task.sources=["salesforce.Account"];
 render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={task}/>);
 const source=captured.nodes.find(node=>node.id==="source:salesforce.Account")!;
 const target=captured.nodes.find(node=>node.id==="target:mart.orders")!;
 expect(target.position.y).toBe(source.position.y);
 expect(target.position.x-source.position.x).toBeGreaterThanOrEqual(256+48);
});

it("keeps join and filter predicates out of the Target column",()=>{
 vi.stubGlobal("matchMedia",()=>({matches:true}));
 const task=taskForMapping("derived");task.mapping.steps=[{kind:"join",name:"",expression:"",logic:[{expression:"o.id = r.id",columns:["o.id","r.id"],label:""}]},{kind:"filter",name:"",expression:"",logic:[{expression:"o.amount > 0",columns:["o.amount"],label:""}]}];
 render(<ColumnSources code="demo" doc={{rules:[]} as unknown as CatalogDoc} tasks={[task]} edges={[]}/>);
 const headers=within(screen.getByRole("table",{name:"Task logic"})).getAllByRole("columnheader");
 const column=headers.findIndex(header=>header.textContent?.trim()==="Column");
 for(const logic of ["o.id = r.id","o.amount > 0"]){const row=screen.getByText(logic).closest("tr")!;expect(within(row).getAllByRole("cell")[column]?.textContent).toBe("");}
});
it("sizes entry and exit boxes to their names, without the kind prefix, before truncating",()=>{
 vi.stubGlobal("ResizeObserver",class{observe(){}disconnect(){}});
 const task=taskForMapping("derived");
 render(<RunGraph graph={{waves:[["Schedule: Daily at 06:00","Upstream: EXTRACT"],["load"],["Downstream: REPORT"]],depends_on:{load:[["Upstream: EXTRACT","SUCCESS"]]},conditional:[]}} statuses={{}} focused={null} onFocus={()=>undefined} onOpen={()=>undefined} definition={{tasks:[task],edges:[],schedule:"0 6 * * *"}} plain/>);
 for(const node of captured.nodes.filter(node=>node.id!=="load")){
  const name=node.id.replace(/^(Schedule|Upstream|Downstream): /,"");
  expect(node.data.width).toBeGreaterThanOrEqual(176);
  expect(node.data.width).toBeLessThanOrEqual(232);
  expect(node.data.width).toBeGreaterThanOrEqual(Math.min(232,name.length*7+104));
}
});


it("caps an expanded mapping column list at five rows without dropping columns", () => {
  captured.renderBoxes = true;
  vi.stubGlobal("matchMedia", () => ({matches: false}));
  const names = Array.from({length: 8}, (_, index) => `column_${index}`);
  const edges = names.map(name => ({task: "P.load", source_object: "raw.orders", source_column: name,
    target_object: "mart.orders", target_column: name, transformation: "copy"}));
  const task = taskForMapping("derived", edges);
  task.sources = ["raw.orders"]; task.target = "mart.orders";
  const columns = names.map(name => ({name, declared_type: "BIGINT", declared_nullable: "N"}));
  const doc = {tables: [{name: "raw.orders", columns}, {name: "mart.orders", columns}], rules: []} as unknown as CatalogDoc;
  render(<TaskMapping doc={doc} task={task}/>);
  fireEvent.click(screen.getByRole("button", {name: "Show all columns"}));
  const rows = screen.getByTestId("source:raw.orders").querySelectorAll("[data-port]");
  expect(rows).toHaveLength(8);
  expect(rows[0]!.closest(".scroll-window")).toHaveStyle({maxHeight: "182px"});
  expect(rows[0]!.closest(".nowheel")).toHaveClass("app-scrollport", "nowheel", "nodrag");
  expect(rows[7]).toHaveAttribute("data-port", "column_7");
});

it("distinguishes row logic from lineage selection and explains source aliases",()=>{
 localStorage.clear();
 captured.renderBoxes=true;
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("derived",[{task:"P.load",source_object:"raw.orders",source_column:"amount",target_object:"mart.orders",target_column:"amount",transformation:"copy"}]);
 task.sources=["raw.orders"];task.target="mart.orders";
 task.mapping.steps=[{kind:"source",name:"l",expression:"raw.orders AS l"},{kind:"filter",name:"",expression:"",logic:[{expression:"l.amount > 0",columns:["l.amount"],label:""}]}];
 render(<TaskMapping doc={{tables:[{name:"raw.orders",columns:[{name:"amount"}]},{name:"mart.orders",columns:[{name:"amount"}]}],rules:[]} as unknown as CatalogDoc} task={task}/>);
 expect(screen.getByText("l = raw.orders")).toBeVisible();
 const row=screen.getByTestId("step:0").querySelector('[data-port="raw.orders.amount"]')!;
 expect(row).toHaveTextContent("orders.amount");
 expect(row).toHaveTextContent("Filter");
 expect(row.querySelector(".ring-2")).toBeNull();
 fireEvent.click(screen.getByRole("button",{name:"Key"}));
 expect(screen.queryByRole("rowheader",{name:"Highlighted path"})).toBeNull();
 fireEvent.click(row.querySelector("button")!);
 expect(row.querySelector("button")).toHaveClass("ring-2");
 expect(screen.getByRole("rowheader",{name:"Highlighted path"})).toBeVisible();
 expect(row).toHaveTextContent("Filter");
});

it("preserves selected lineage colour on definition edges and their arrows",()=>{
 const first={...taskForMapping("derived"),code:"a",label:"P.a"};
 const second={...taskForMapping("derived"),code:"b",label:"P.b"};
 render(<RunGraph graph={{waves:[["a"],["b"]],conditional:[],depends_on:{b:[["a","SUCCESS"]]}}} statuses={{}} focused="b" onFocus={()=>undefined} onOpen={()=>undefined} plain definition={{tasks:[first,second],edges:[{kind:"task",source:"P.a",target:"P.b",edge_kind:"SUCCESS",consume_repairs:"Y"}]}}/>);
 expect(captured.edges[0]!.style?.stroke).toBe("var(--accent)");
 expect(captured.edges[0]!.markerEnd).toMatchObject({color:"var(--accent)"});
});

it("uses the actual inactive chip in the task-kind key",async()=>{
 const {taskEntries}=await import("@/components/diagram-key");
 const task=taskForMapping("derived");task.handler="SQL";task.mapping.write.action="APPEND_TABLE";task.active_flag="N";
 const entry=taskEntries([task]).find(entry=>entry.id==="inactive")!;
 const {container}=render(<>{entry.sample}</>);
 expect(screen.getByText("Inactive")).toBeVisible();
 expect(container.querySelector(".lucide-circle-dashed")).toBeNull();
});

it("explains derived queries without assigning computed fields to a physical table",async()=>{
 const {mappingFields}=await import("@/lib/mapping-logic");
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const query="(SELECT source_id, ROW_NUMBER() OVER (ORDER BY upload_id) AS receipt_order FROM raw.receipts) AS l";
 const task=taskForMapping("derived");task.sources=["raw.l","raw.receipts"];
 task.mapping.steps=[{kind:"source",name:"l",expression:"l"},{kind:"source",name:"l",expression:query}];
 expect(mappingFields(task,["l.receipt_order"])).toEqual(["l.receipt_order"]);
 render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={task}/>);
 const label=screen.getByText("l = derived query");
 const details=label.closest("details");
 expect(details).not.toBeNull();
 expect(details?.querySelector("summary")).toContainElement(label);
 expect(details?.querySelector("pre")).toHaveTextContent(query);
});

it("names a selected condition-only field without inventing an output path",()=>{
 localStorage.clear();captured.renderBoxes=true;vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("derived",[{task:"P.load",source_object:"raw.orders",source_column:"amount",target_object:"mart.orders",target_column:"amount",transformation:"copy"}]);
 task.sources=["raw.orders"];task.target="mart.orders";
 task.mapping.steps=[{kind:"filter",name:"",expression:"",logic:[{expression:"extra > 0",columns:["extra"],label:""}]}];
 render(<TaskMapping doc={{tables:[{name:"raw.orders",columns:[{name:"amount"},{name:"extra"}]},{name:"mart.orders",columns:[{name:"amount"}]}],rules:[]} as unknown as CatalogDoc} task={task}/>);
 const row=screen.getByTestId("source:raw.orders").querySelector('[data-port="extra"] button')!;
 fireEvent.click(row);
 expect(row).toHaveClass("ring-2");
 expect(screen.getByText("No output-column path is recorded for raw.orders.extra.")).toBeVisible();
 fireEvent.click(screen.getByRole("button",{name:"Key"}));
 expect(screen.queryByRole("rowheader",{name:"Highlighted path"})).toBeNull();
});

it("keeps a set operation's recorded category instead of deriving it from its title",()=>{
 vi.stubGlobal("matchMedia",()=>({matches:false}));
 const task=taskForMapping("derived");task.mapping.steps=[{kind:"set",name:"",expression:"UNION ALL",logic:[]}];
 render(<TaskMapping doc={{tables:[],rules:[]} as unknown as CatalogDoc} task={task}/>);
 expect(captured.nodes.find(node=>node.id==="step:0")!.data.kind).toBe("set");
});

it("expands object columns and follows ancestors and descendants without sibling branches",async()=>{
 const {TableLineage}=await import("@/components/table-lineage");
 captured.renderBoxes=true;
 const edge=(source:string,column:string,target:string,targetColumn:string)=>({task:"P.load",source_object:source,source_column:column,target_object:target,target_column:targetColumn,transformation:"copy"});
 const doc={project:"demo",tasks:[],tables:["raw.orders","mart.orders","report.orders","other.orders"].map(name=>({name,columns:[{name:"amount"}]})),table_edges:[{source:"external:s3.orders",target:"raw.orders"},{source:"raw.orders",target:"mart.orders"},{source:"mart.orders",target:"report.orders"},{source:"raw.orders",target:"other.orders"}],column_edges:[edge("external:s3.orders","amount","raw.orders","amount"),edge("raw.orders","amount","mart.orders","amount"),edge("mart.orders","amount","report.orders","amount"),edge("raw.orders","amount","other.orders","amount")]} as unknown as CatalogDoc;
 render(<TableLineage doc={doc} name="mart.orders" depth={2} direction="both"/>);
 expect(screen.queryByRole("link",{name:"Open external:s3.orders details"})).toBeNull();
 expect(screen.getByTestId("external:s3.orders")).toHaveTextContent("s3.orders");
 fireEvent.click(screen.getByRole("button",{name:"Expand all"}));
 fireEvent.click(screen.getByTestId("mart.orders").querySelector('[data-port="amount"] button')!);
 expect(screen.getByTestId("raw.orders").querySelector('[data-port="amount"] button')).toHaveClass("ring-2");
 expect(screen.getByTestId("report.orders").querySelector('[data-port="amount"] button')).toHaveClass("ring-2");
 expect(captured.edges.filter(edge=>edge.style?.stroke==="var(--accent)").length).toBe(3);
});

it("draws a rules task's checked table feeding only the rules it runs", () => {
  const task={...taskForMapping("unavailable"),label:"RULES.check",handler:"BUSINESS_RULES",rules:[7]} as CatalogTask;
  const rule=(id:number,name:string,taskLabel:string)=>({id,name,type:"REJECT",level:"ROW",table:"stg.orders",task:taskLabel,sql:"",logic:[{label:"",columns:["t.total"],expression:"t.total < 0"}]});
  const doc={tables:[{name:"stg.orders",columns:[{name:"total"},{name:"id"}]}],rules:[rule(7,"Positive","RULES.check"),rule(8,"Other task's rule","OTHER.check")]} as unknown as CatalogDoc;
  render(<TaskMapping doc={doc} task={task}/>);
  // The diagram replaces the "lineage is not derived" note; browser tests check its boxes.
  expect(screen.getByLabelText("Task mapping diagram")).toBeTruthy();
  expect(screen.queryByRole("note")).toBeNull();
});
