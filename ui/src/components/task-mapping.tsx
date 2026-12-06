import { SourceAliases } from "@/components/source-aliases";
import {DiagramFrame,useNodeMeasurements} from "@/components/diagram-frame";
import {MappingBox,MappingLink,SHOWN_ROWS,ROW_HEIGHT,HEADER_HEIGHT,COLUMN_PADDING,type BoxData,type Port,type NodeSize,selectionForPort,highlightConnection,mappingWidth} from "@/components/mapping-node";
import {useLegend} from "@/components/legend";
import {mappingStageEntry,highlightedEntry,MappingConditions,mappingLogicEntry} from "@/components/diagram-key";
import {useDiagramViewport} from "@/lib/diagram-viewport";
import * as React from "react";
import { Background, MarkerType, ReactFlow, type Node, type Edge } from "@xyflow/react";
import { Database, GitMerge, Filter, Sigma, Layers, FunctionSquare, ShieldCheck, type LucideIcon } from "lucide-react";
import { catalogPath } from "@/lib/routes";
import { AppLink as Link } from "@/components/navigation";
import { DiagramToolbar } from "@/components/diagram-toolbar";
import { mappingFields, stageRows, stageLabel, flowLayout } from "@/lib/mapping-logic";
import { kindColor } from "@/components/task-symbol";
import { taskSymbol } from "@/components/task-symbol";
import { diagramKeys, useDiagramExpansion, connectionAction,isHighlightedConnection, sameConnection, type DiagramConnection } from "@/components/diagram-node";
import { Button } from "@/components/ui/button";
import type { CatalogDoc, CatalogTask, CatalogEdge } from "@/lib/catalog";

const edgeTypes = {mapping:MappingLink};
const nodeTypes = {mapping:MappingBox};

type FlowStep = CatalogTask["mapping"]["steps"][number];

/** A box's title: a join names its kind and the table it brings in, a derived source its alias. */
export function stepTitle(step: FlowStep, tables: Map<string,string>, flow: FlowStep[]) {
  if (step.kind === "source") return `${stageLabel(step.kind)} ${step.name}`;
  if (step.kind !== "join") return stageLabel(step.kind);
  const word = /^(.*?)\bJOIN\b/i.exec(step.expression)?.[1]?.trim().toLowerCase();
  // The joined branch may filter its table first: follow single-input steps back to the table.
  let at = step.inputs?.[1];
  for (let next = flow.find(each => each.id === at); next && !tables.has(at!) && next.inputs?.length === 1; next = flow.find(each => each.id === at)) at = next.inputs[0];
  const joined = tables.get(at ?? "") ?? step.name;
  return [word ? `${word[0]!.toUpperCase()}${word.slice(1)} join` : "Join", joined].filter(Boolean).join(" ");
}

/** The task's flow with ids and inputs; an older catalog without them reads as one chain. */
export function normalizedFlow(task: CatalogTask, sources: string[]): FlowStep[] {
  const steps = task.mapping.steps;
  if (steps.some(step => step.id)) return steps;
  const leaves = sources.map((source, index) => ({ kind: "source", expression: source, name: source, id: `table:${index}`, inputs: [] as string[] }));
  let previous = leaves.map(leaf => leaf.id);
  const chained = steps.filter(step => step.kind !== "source").map((step, index) => {
    const next = { ...step, id: `stage:${index}`, inputs: previous };
    previous = [next.id];
    return next;
  });
  return [...leaves, ...chained];
}

export function mappingLine(state: string) {
  return { label: state === "declared" ? "Declared" : undefined, style: { stroke: state === "declared" ? "var(--kind-out)" : "var(--accent)", strokeDasharray: state === "declared" ? "5 4" : undefined } };
}

export function columnPaths(edges: CatalogEdge[], selected: string | null, target: string | null): Set<number> {
  const found = new Set<number>();
  edges.forEach((edge, index) => {
    if (!selected || selected === `target:${target}:${edge.target_column}` || selected === `source:${edge.source_object}:${edge.source_column}`) found.add(index);
  });
  return found;
}

/** The recorded edges drive the interactive column mapping; Column sources holds its table. */
export function TaskMapping({ doc, task }: { doc: CatalogDoc; task: CatalogTask }) {
  const input = React.useRef<HTMLInputElement>(null);
  const {frameRef,takeControl,onInit,onMoveStart,onNodesChange,toolbar}=useDiagramViewport<Node<BoxData>,Edge>();
  const expansion = useDiagramExpansion(true);
  const [all, setAll] = React.useState(false);
  const [search, setSearch] = React.useState("");
  const [selected, setSelected] = React.useState<string | null>(null);
  const [connection,setConnection]=React.useState<DiagramConnection|null>(null);
  const [positions, setPositions] = React.useState<Record<string, {x: number; y: number}>>({});
  const [sizes, setSizes] = React.useState<Record<string, NodeSize>>({});
  const resize = React.useCallback((id: string, size: NodeSize) => {
    setSizes(previous => ({ ...previous, [id]: size }));
  }, []);
  React.useEffect(()=>{
    const key=(event:KeyboardEvent)=>{
      if(event.key==="Escape"){setSelected(null);setConnection(null);}
      if(event.key==="/" && !(event.target instanceof HTMLInputElement||event.target instanceof HTMLTextAreaElement)){event.preventDefault();input.current?.focus();}
    };
    document.addEventListener("keydown",key);return()=>document.removeEventListener("keydown",key);
  },[]);
  const edges = task.mapping.edges;
  const targetTable = doc.tables.find(table => table.name === task.target);
  const declared = task.lineage.state === "declared";
  // A rules task moves no data, but its diagram shows the tables it checks and the rules it runs.
  const ruleTask = task.handler === "BUSINESS_RULES";
  const unavailable = task.lineage.state === "unavailable" && !ruleTask;
  const ownRules = doc.rules.filter(rule => task.rules.includes(rule.id));
  const paths = columnPaths(edges, selected, task.target);
  const query = search.toLowerCase();
  const matching = edges.filter(edge => `${edge.target_column} ${edge.source_column ?? ""}`.toLowerCase().includes(query));
  const visible = new Set(edges.filter(edge => matching.some(match => match.target_column === edge.target_column)).flatMap(edge => [`target:${task.target}:${edge.target_column}`, `source:${edge.source_object}:${edge.source_column}`]));
  const highlights = new Set<string>();
  paths.forEach(index => { const edge = edges[index]!; highlights.add(`target:${task.target}:${edge.target_column}`); highlights.add(`source:${edge.source_object}:${edge.source_column}`); });
  if(selected)highlights.add(selected);
  const nodes: Node<BoxData>[] = [];
  const lines: Edge[] = [];
  const activeEdges = edges.map((edge,index) => ({edge,index})).filter(({edge}) => !query || matching.some(match => match.target_column === edge.target_column));
  const rowset = !declared && task.sources.length > 0 && activeEdges.some(({edge}) => !edge.source_object || !edge.source_column);
  const fields = new Map<string,Port>();
  const fieldName = (edge: CatalogEdge) => edge.source_object && edge.source_column ? `${edge.source_object}.${edge.source_column}` : edge.target_column;
  activeEdges.filter(({edge}) => edge.source_object && edge.source_column).forEach(({edge}) => fields.set(fieldName(edge), {name:fieldName(edge),detail:"",selection:edge.source_object ? `source:${edge.source_object}:${edge.source_column}` : `target:${task.target}:${edge.target_column}`}));
  const fieldOrder = (port:Port) => {
    const edge = activeEdges.find(({edge}) => fieldName(edge) === port.name)?.edge;
    const source = doc.tables.find(table => table.name === edge?.source_object);
    return [sourcesForOrder.indexOf(edge?.source_object ?? port.name.slice(0,port.name.lastIndexOf("."))),Math.max(0,source?.columns.findIndex(column => column.name === (edge?.source_column??port.name.slice(port.name.lastIndexOf(".")+1))) ?? 0)];
  };
  task.mapping.steps.forEach(step=>(step.logic??[]).forEach(row=>mappingFields(task,row.columns,doc.tables).forEach(name=>{
    if(!fields.has(name))fields.set(name,{name,detail:"",selection:`source:${name.slice(0,name.lastIndexOf("."))}:${name.slice(name.lastIndexOf(".")+1)}`});
  })));
  const sourcesForOrder = task.sources;
  const orderedFields = [...fields.values()].sort((left,right) => { const a = fieldOrder(left), b = fieldOrder(right); return a[0]!-b[0]! || a[1]!-b[1]!; });
  const outputs = [...new Set(activeEdges.map(({edge}) => edge.target_column))].sort((left,right) => (targetTable?.columns.findIndex(column => column.name === left) ?? 0)-(targetTable?.columns.findIndex(column => column.name === right) ?? 0)).map(name => ({name,detail:"",selection:`target:${task.target}:${name}`}));
  const sources = unavailable ? [] : ruleTask ? [...new Set(ownRules.map(rule => rule.table))] : task.sources;
  const flow = normalizedFlow(task, sources);
  const layout = flowLayout(flow, sources);
  const stages = flow.filter(step => !layout.table.has(step.id!));
  const nodeOf = (id: string) => layout.table.has(id) ? `source:${layout.table.get(id)}` : `step:${stages.findIndex(step => step.id === id)}`;
  // The steps a table's rows pass through, in order, up to the flow's last step.
  const through = (source: string) => {
    const path: string[] = [];
    let at = [...layout.table].find(([, name]) => name === source)?.[0];
    while (at && (at = layout.consumer.get(at))) path.push(nodeOf(at));
    return path;
  };
  const add = (id:string,title:string,x:number,y:number,columns:Port[],icon:LucideIcon,description?:string,conditions?:string[]) => {
    const open = expansion.isExpanded(id);
    const object = (id.startsWith("source:") || id.startsWith("target:")) && doc.tables.some(table=>table.name===title);
    // `y` is the box's centre line: boxes of different heights stay centred on their flow.
    const height = expansion.isExpanded(id) ? nodeHeight(id, columns.length) : HEADER_HEIGHT;
    nodes.push({id,type:"mapping",position:{x,y:y-height/2},dragHandle:".mapping-drag-handle",data:{details:{to:catalogPath(doc.project,object ? "tables" : "tasks",object ? title : task.label)},selection:id,title,description,columns,icon,conditions,kind:id.startsWith("step:") ? stages[Number(id.slice(5))]!.kind : id.split(":")[0]!,declared,selected:selected ? highlights : new Set(),onSelect:port=>{setConnection(null);setSelected(port);},expanded:open,onExpanded:() => expansion.toggle(id),tableLevel:(declared && !edges.length) || (ruleTask && (id.startsWith("source:") || id==="rules")) || (rowset && (id.startsWith("source:") || id.startsWith("step:") || (id==="expression" && activeEdges.some(({edge}) => !edge.source_column)))),size:sizes[id],onResize:(id,size)=>{setPositions(Object.fromEntries(nodes.map(node=>[node.id,node.position])));resize(id,size);}}});
  };
  const nodeHeight = (id: string, rows: number) => sizes[id]?.height ?? HEADER_HEIGHT + Math.min(rows, SHOWN_ROWS) * ROW_HEIGHT + COLUMN_PADDING;
  const rowTop: number[] = [];
  const rowHeight: number[] = [];
  const columnOf = (id: string) => layout.column.get(id) ?? 0;
  for (let index = 0, top = 0; index < layout.rows; index++) {
    const ids = flow.filter(step => Math.round(layout.row.get(step.id!)!) === index).map(step => nodeOf(step.id!));
    const height = Math.max(160, ...ids.filter(id => expansion.isExpanded(id)).map(id => nodeHeight(id, SHOWN_ROWS) + 80));
    rowTop.push(top);
    rowHeight.push(height);
    top += height;
  }
  // A fractional row lies between the centres of the rows around it.
  const rowCentre = (index: number) => rowTop[index]! + rowHeight[index]! / 2;
  const centreOf = (row: number) => {
    if (!layout.rows) return 0;
    const low = Math.floor(row), high = Math.ceil(row);
    return rowCentre(low) + (row - low) * (rowCentre(high) - rowCentre(low));
  };
  const tableStep = (source: string) => [...layout.table].find(([, name]) => name === source)?.[0];
  let sourceY = layout.rows ? rowTop.at(-1)! + rowHeight.at(-1)! : 0;
  sources.forEach(source => {
    const columns = doc.tables.find(table => table.name === source)?.columns ?? [];
    const checked = ownRules.filter(rule => rule.table === source).flatMap(rule => (rule.logic ?? []).flatMap(row => row.columns.map(column => column.split(".").at(-1)!)));
    const used = new Set([...activeEdges.filter(({edge})=>edge.source_object===source).map(({edge})=>edge.source_column),...fields.keys(),...checked].map(name=>name?.startsWith(`${source}.`) ? name.slice(source.length+1) : name).filter(name=>name && !name.includes(".")));
    const names = new Set([...columns.filter(column => all || used.has(column.name)).map(column => column.name),...used].filter((name):name is string => !!name));
    const shown = [...names].filter(name => !query || visible.has(`source:${source}:${name}`) || name.toLowerCase().includes(query));
    const placed = tableStep(source);
    const ownHeight = expansion.isExpanded(`source:${source}`) ? nodeHeight(`source:${source}`, shown.length) : HEADER_HEIGHT;
    add(`source:${source}`,source.replace(/^external:/,""),0,placed !== undefined ? centreOf(layout.row.get(placed)!) : sourceY + ownHeight / 2,shown.map(name => ({name,detail:columns.find(column => column.name === name)?.declared_type ?? "",input:false})),Database);
    if (placed === undefined) sourceY += expansion.isExpanded(`source:${source}`) ? Math.max(160, nodeHeight(`source:${source}`, shown.length) + 80) : 160;
  });
  const stageSpacing=mappingWidth("write",declared)+80;
  const left = sources.length ? mappingWidth("source:",declared)+80 : 0;
  const relational: string[] = [];
  let x = left;
  const last = stages.length ? Math.max(...stages.map(step => columnOf(step.id!))) : 0;
  const y = layout.root ? centreOf(layout.row.get(layout.root)!) : 0;
  stages.forEach((step,index)=>{
    const id=`step:${index}`;relational.push(id);
    x = left + (columnOf(step.id!) - 1) * stageSpacing;
    const rows=step.logic ?? [];
    // A box lists only the columns of tables whose rows reach it; a table outside the flow shows everywhere.
    const reaches=(port:Port)=>{const along=through(port.name.slice(0,port.name.lastIndexOf(".")));return !along.length||along.includes(id);};
    const columns:Port[]=orderedFields.filter(reaches).map(port=>({...port,logic:stageRows(task,rows,port.name,doc.tables).map(row=>row.label ? `${row.label}: ${row.expression}` : row.expression).join(" · ") || undefined}));
    rows.filter(row=>row.label==="Output").forEach(row=>columns.push({name:row.columns[0]!,detail:"",selection:`target:${task.target}:${row.columns[0]}`,logic:row.expression.replace(/^(.*) AS (\w+)$/i,"$2 = $1"),input:false}));
    add(id,stepTitle(step,layout.table,flow),x,centreOf(layout.row.get(step.id!)!),columns,({join:GitMerge,filter:Filter,aggregate:Sigma,set:Layers}[step.kind]??FunctionSquare),undefined,rows.filter(row=>row.label!=="Output"&&!mappingFields(task,row.columns,doc.tables).length).map(row=>row.expression));
  });
  x = left + (stages.length ? last : 0) * stageSpacing;
  const expressions=[...new Set(activeEdges.filter(({edge})=>edge.transformation!=="copy"&&edge.transformation!=="declared"&&!/^(SUM|COUNT|AVG|MIN|MAX)\(/i.test(edge.transformation)).map(({edge})=>edge.target_column))];
  if(expressions.length){
    const ports:Port[]=[];
    const inputNames=[...new Set(activeEdges.filter(({edge})=>expressions.includes(edge.target_column)&&edge.source_object&&edge.source_column).map(({edge})=>fieldName(edge)))];
    ports.push(...inputNames.map(name=>({...fields.get(name)!,output:false})));
    expressions.forEach(name=>ports.push({name,detail:"",logic:`${name} = ${activeEdges.find(({edge})=>edge.target_column===name)!.edge.transformation}`,selection:`target:${task.target}:${name}`,input:false}));
    add("expression","Expression",x,y,ports,FunctionSquare);x+=stageSpacing;
  }
  const ending:string[] = [];
  // Only the rules this task runs: a table's other rules belong to the rules tasks that check it.
  const rules = unavailable ? [] : ownRules;
  if (rules.length) {
    add("rules","Rules",x,y,rules.map(rule=>({name:rule.name,detail:`${rule.type} · ${rule.level}`,logic:(rule.logic?.length ? rule.logic : [{expression:rule.sql,columns:[],label:""}]).map(row=>row.expression).join(" · ")})),ShieldCheck);
    sources.forEach(source=>lines.push({id:`rows:${source}:rules`,source:`source:${source}`,target:"rules",sourceHandle:"object",targetHandle:"object",label:"Checked",style:{stroke:"var(--muted)",strokeDasharray:"2 4"}}));
    x += stageSpacing;
  }
  if (!unavailable && task.mapping.write.action) {
    const symbol = taskSymbol(task);
    add("write",symbol.label,x,y,outputs.map(port=>({...port,detail:(task.mapping.write.keys.MERGE_KEY??"").split(",").map(item=>item.trim()).includes(port.name) ? "Key" : (task.mapping.write.keys.MERGE_COMPARE_COLUMNS??"").split(",").map(item=>item.trim()).includes(port.name) ? "Compare" : ""})),symbol.icon,task.mapping.write.managed_columns.join(", "));
    ending.push("write"); x += stageSpacing;
  }
  if (task.target) {
    const columns = targetTable?.columns ?? [];
    add(`target:${task.target}`,task.target,x,y,columns.filter(column => (all || !edges.length || activeEdges.some(({edge}) => edge.target_column === column.name)) && (!query || visible.has(`target:${task.target}:${column.name}`) || column.name.toLowerCase().includes(query))).map(column => ({name:column.name,detail:[column.declared_type ?? column.data_type,column.declared_nullable==="N" ? "Not null" : column.declared_nullable==="Y" ? "Nullable" : null].filter(Boolean).join(" · "),output:false})),Database);
  }
  if (declared && !edges.length && task.target) sources.forEach(source => lines.push({id:`declared:${source}`,source:`source:${source}`,sourceHandle:"object",target:`target:${task.target}`,targetHandle:"object",...mappingLine("declared")}));
  if (rowset) {
    const computed = expressions.filter(column => activeEdges.some(({edge}) => edge.target_column === column && !edge.source_column));
    const active = !!selected && activeEdges.some(({edge,index}) => !edge.source_column && paths.has(index));
    const connectRows = (source:string,target:string) => {
      lines.push({id:`rows:${source}:${target}`,source,target,sourceHandle:"object",targetHandle:"object",label:"Rows",style:{stroke:active ? "var(--accent)" : "var(--muted)",strokeWidth:active ? 3 : 1,strokeDasharray:"2 4"}});
      if (active) { highlights.add(`${source}:object`); highlights.add(`${target}:object`); }
    };
    if (relational.length) {
      stages.forEach(step => (step.inputs ?? []).forEach(input => connectRows(nodeOf(input), nodeOf(step.id!))));
      if (computed.length && layout.root) connectRows(nodeOf(layout.root),"expression");
    } else sources.forEach(source => computed.forEach(() => connectRows(`source:${source}`,"expression")));
  }
  nodes.forEach(node => { node.position = positions[node.id] ?? node.position; });
  const nodeById = new Map(nodes.map(node=>[node.id,node]));
  if(selected)nodes.forEach(node=>{node.style={opacity:node.data.columns.some(port=>highlights.has(port.selection??`${node.id}:${port.name}`)) ? 1 : 0.3};});
  const open = (id:string) => nodeById.get(id)?.data.expanded;
  const routed = new Map<string,Edge>();
  stages.forEach((step,index)=>{
    const names=[...new Set((step.logic??[]).flatMap(row=>mappingFields(task,row.columns,doc.tables)))];
    names.forEach(name=>{
      if(activeEdges.some(({edge})=>fieldName(edge)===name))return;
      const dot=name.lastIndexOf(".");const source=`source:${name.slice(0,dot)}`;const column=name.slice(dot+1);
      if(!nodeById.has(source))return;
      const along=through(name.slice(0,dot));
      const path=[source,...along.slice(0,along.indexOf(`step:${index}`)+1)];
      path.slice(1).forEach((target,part)=>lines.push({id:`condition:${name}:${index}:${part}`,source:path[part]!,sourceHandle:part===0?column:name,target,targetHandle:name,style:{stroke:"var(--accent)",strokeDasharray:"2 4",opacity:selected ? 0.3 : 1}}));
    });
  });

  activeEdges.forEach(({edge,index}) => {
    if (!task.target) return;
    const field = fieldName(edge);
    const path: {id:string;input:string;output:string}[] = edge.source_object && edge.source_column ? [{id:`source:${edge.source_object}`,input:edge.source_column,output:edge.source_column}] : [];
    if(edge.source_object&&edge.source_column)path.push(...through(edge.source_object).map(id=>{
      const stage=stages[Number(id.slice(5))]!;
      const aggregate=stage.logic?.some(row=>row.label==="Output"&&row.columns.includes(edge.target_column));
      return {id,input:field,output:aggregate?edge.target_column:field};
    }));
    if(!edge.source_object||!edge.source_column){
      const aggregate=stages.findIndex(step=>step.logic?.some(row=>row.label==="Output"&&row.columns.includes(edge.target_column)));
      if(aggregate>=0)path.push({id:`step:${aggregate}`,input:edge.target_column,output:edge.target_column});
    }
    if (expressions.includes(edge.target_column)) path.push({id:"expression",input:field,output:edge.target_column});
    path.push(...ending.map(id => ({id,input:edge.target_column,output:edge.target_column})),{id:`target:${task.target}`,input:edge.target_column,output:edge.target_column});
    const style = {...mappingLine(task.lineage.state).style,stroke:selected&&paths.has(index) ? "var(--accent)" : task.lineage.state==="declared" ? "var(--kind-out)" : "var(--accent)",strokeWidth:selected && paths.has(index) ? 2 : 1,opacity:selected && !paths.has(index) ? 0.3 : 1};
    path.slice(1).forEach((target,part) => {
      const source = path[part]!;
      const key = JSON.stringify([source.id,source.output,target.id,target.input]);
      const previous = routed.get(key);
      if (!previous || (selected && paths.has(index))) routed.set(key,{id:previous?.id ?? `${index}:${part}`,source:source.id,sourceHandle:source.output,target:target.id,targetHandle:target.input,label:mappingLine(task.lineage.state).label,style,type:open(source.id) && open(target.id) ? "straight" : "smoothstep"});
    });
  });
  lines.push(...routed.values());
  const groups = new Map<string,Edge[]>();
  lines.forEach(line => {
    const source = nodeById.get(line.source)!;
    const target = nodeById.get(line.target)!;
    const key = `${source.position.x}:${target.position.x}`;
    const group = groups.get(key) ?? []; group.push(line); groups.set(key,group);
  });
  groups.forEach(group => group.forEach((line,index) => {
    const source = nodeById.get(line.source)!;
    const target = nodeById.get(line.target)!;
    line.type = "mapping";
    const objectLevel=line.id.startsWith("rows:")||line.id.startsWith("declared:");
    line.data = {lane:(index+1)/(group.length+1),obstacles:nodes.filter(node => node.id!==source.id && node.id!==target.id).map(node => node.id),objectLevel,sentence:objectLevel?`${source.data.title} → ${target.data.title}`:`${source.data.title}.${line.sourceHandle} → ${target.data.title}.${line.targetHandle}`};
    line.markerEnd = {type:MarkerType.ArrowClosed,color:line.style?.stroke ?? "var(--muted)",width:10,height:10,markerUnits:"userSpaceOnUse"};
  }));
  const measureNodes=useNodeMeasurements(nodes);
  highlightConnection(nodes,lines,connection);
  lines.forEach(line=>{
    const source=nodeById.get(line.source)!;
    const port=line.data?.objectLevel ? undefined : source.data.columns.find(port=>port.name===line.sourceHandle);
    const key=port?selectionForPort(source.data.selection,port):null;
    const active=key ? Boolean(selected)&&(selected===key||Number(line.style?.strokeWidth)>=2&&line.style?.opacity===1) : sameConnection(connection,line);
    Object.assign(line,connectionAction(line,()=>{
      if(active){setSelected(null);setConnection(null);}
      else if(key){setConnection(null);setSelected(key);}
      else {setSelected(null);setConnection({source:line.source,target:line.target});}
    },active,String(line.data?.sentence)));
    line.markerEnd={type:MarkerType.ArrowClosed,color:line.style?.stroke,width:10,height:10,markerUnits:"userSpaceOnUse"};
  });
  const conditions = nodes.find(node=>node.data.conditions?.length)?.data.conditions;
  const key=useLegend(unavailable?[]:[...nodes.map(node=>mappingStageEntry(node.data.kind,kindColor(node.data.kind),node.data.icon)),...nodes.filter(node=>node.data.columns.some(column=>column.logic)).map(node=>mappingLogicEntry(node.data.kind)),...(conditions?[{id:"stage-condition",group:"Conditions",name:"Stage condition",meaning:"Whole-stage logic not attached to one displayed field",sample:<MappingConditions conditions={conditions}/>}]:[]),{id:declared?"declared":"derived",group:"Lineage",name:declared?"Declared":"Derived",meaning:declared?"Documented by the developer; not verified":"Traced from the managed SELECT",sample:<svg width="36" height="12"><path d="M 0 6 H 36" style={mappingLine(task.lineage.state).style}/></svg>},...(lines.some(isHighlightedConnection)?[selected&&!paths.size?{...highlightedEntry,id:"condition-path",name:"Condition input path",meaning:"A selected input feeds a condition; no output-column path is recorded"}:highlightedEntry]:[]),...(nodes.some(node=>node.data.columns.some(column=>column.detail==="Key"))?[{id:"key",group:"Markers",name:"Key column",meaning:"Matches target rows when merging",sample:<span>Key</span>}]:[]),...(nodes.some(node=>node.data.columns.some(column=>column.detail==="Compare"))?[{id:"compare",group:"Markers",name:"Compare column",meaning:"Compared with the stored row to detect a changed value",sample:<span>Compare</span>}]:[]),...(task.mapping.steps.some(step=>step.logic?.some(row=>row.label==="Group by"))?[{id:"group",group:"Markers",name:"Group by",meaning:"Grouping column",sample:<span>Group by:</span>}]:[]),...["Y","N"].filter(value=>nodes.some(node=>node.id.startsWith("target:")&&node.data.columns.some(column=>column.detail.includes(value==="Y"?"Nullable":"Not null")))).map(value=>({id:`nullable:${value}`,group:"Markers",name:value==="Y"?"Nullable":"Not null",meaning:value==="Y"?"The target accepts NULL":"The target requires a value",sample:<span>{value==="Y"?"Nullable":"Not null"}</span>}))]);
  if(unavailable)return <div><p role="note" className="py-4 text-sm text-muted">{task.lineage.reason}</p>{task.target ? <Link className="text-sm text-accent" to={catalogPath(doc.project,"tables",task.target)}>Open {task.target}</Link> : null}</div>;
  return <div onKeyDown={event=>{key.onKeyDown(event);if(!event.defaultPrevented)diagramKeys(event,()=>setSelected(null));}} className="grid min-w-0 gap-2 @3xl:flex @3xl:min-h-0 @3xl:flex-1 @3xl:flex-col">
    {declared ? <p role="note" className="py-1 text-sm text-muted">The engine doesn't verify declared lineage against the script.</p> : null}
    <DiagramToolbar {...toolbar}><label className="flex min-w-0 items-center gap-2 text-xs"><span className="sr-only">Find a column</span><input ref={input} aria-label="Find a column" placeholder="Find a column" value={search} onChange={event=>setSearch(event.target.value)} className="h-control w-40 min-w-0 rounded-sm border border-border bg-surface px-2 focus-visible:outline-2 focus-visible:outline-ring"/></label><Button onClick={()=>setAll(!all)}>{all ? "Used columns" : "Show all columns"}</Button><Button onClick={expansion.toggleAll}>{expansion.expanded ? "Collapse all" : "Expand all"}</Button>{key.button}</DiagramToolbar>
    <p className="m-0 text-xs text-muted">Drag headers to move boxes; drag the background to pan. Resize from the bottom bezel or the edges.</p>
    {selected && !paths.size ? <p role="status" className="m-0 text-xs text-muted">No output-column path is recorded for {selected.replace(/^(source|target):/,"").replace(/:([^:]*)$/,".$1")}.</p> : null}
    <SourceAliases task={task}/>
    {nodes.length ? <DiagramFrame ref={frameRef} onViewportMove={takeControl} className="relative h-[70dvh] min-h-80 min-w-0 overflow-hidden @3xl:h-auto @3xl:min-h-0 @3xl:flex-1" aria-label="Task mapping diagram" tabIndex={0}><ReactFlow nodes={nodes} edges={lines} edgeTypes={edgeTypes} nodeTypes={nodeTypes} onInit={onInit} onMoveStart={onMoveStart} onPaneClick={()=>{setSelected(null);setConnection(null);}} minZoom={0.05} maxZoom={2} nodesDraggable nodesConnectable={false} onNodesChange={changes=>{measureNodes(changes);onNodesChange(changes);const moved=changes.flatMap(change=>change.type==="position" && change.position ? [[change.id,change.position] as const] : []);if(moved.length)setPositions(previous=>({...previous,...Object.fromEntries(moved)}));}} proOptions={{ hideAttribution: true }}><Background /></ReactFlow>{key.panel}</DiagramFrame> : null}
  </div>;
}
