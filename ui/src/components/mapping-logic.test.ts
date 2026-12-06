import {describe,expect,it} from "vitest";
import {mappingFields,stageRows} from "@/lib/mapping-logic";
import type {CatalogTask} from "@/lib/catalog";
it("places one-column predicates on their row and leaves multi-column conditions intact",()=>{
 const task={sources:["raw.t"],mapping:{steps:[{kind:"source",expression:"raw.t AS o",name:"o"}],edges:[{source_object:"raw.t",source_column:"a"},{source_object:"raw.t",source_column:"b"}]}} as CatalogTask;
 const rows=[{expression:"a > 0",columns:["a"],label:""},{expression:"b = 'x'",columns:["b"],label:""},{expression:"c > 1 OR d < 2",columns:[],label:""},{expression:"a < b",columns:[],label:""}];
 expect(stageRows(task,rows,"raw.t.a").map(row=>row.expression)).toEqual(["a > 0"]);
 expect(stageRows(task,rows,"raw.t.b").map(row=>row.expression)).toEqual(["b = 'x'"]);
 expect(rows.filter(row=>!row.columns.length)).toHaveLength(2);
 expect(mappingFields(task,["o.a"])).toEqual(["raw.t.a"]);
 expect(mappingFields(task,["O.A"])).toEqual(["raw.t.a"]);
 task.mapping.steps[0]!.expression="warehouse.raw.t AS o";
 expect(mappingFields(task,["o.a"])).toEqual(["raw.t.a"]);
});

it("keeps an unprojected predicate field from its declared source schema",()=>{
 const task={sources:["raw.t"],mapping:{steps:[{kind:"source",expression:"raw.t",name:"t"}],edges:[{source_object:"raw.t",source_column:"id"}]}} as CatalogTask;
 expect(mappingFields(task,["amount"],[{name:"raw.t",columns:[{name:"id"},{name:"amount"}]}])).toEqual(["raw.t.amount"]);
});

describe("flowLayout", () => {
  it("places each step right of its deepest input, centred on the tables that feed it", async () => {
    const { flowLayout } = await import("@/lib/mapping-logic");
    const step = (id: string, kind: string, expression: string, inputs: string[] = []) => ({ id, kind, expression, name: "", inputs });
    const flow = [
      step("s0", "source", "cdc.calls AS c"), step("f1", "filter", "WHERE c.client = 'A'", ["s0"]),
      step("s2", "source", "ds.agents AS a"), step("s3", "source", "ds.areas AS s"),
      step("j4", "join", "JOIN ds.agents", ["f1", "s2"]), step("j5", "join", "LEFT JOIN ds.areas", ["j4", "s3"]),
      step("f6", "filter", "WHERE a.id <> c.id", ["j5"]),
    ];
    const layout = flowLayout(flow, ["cdc.calls", "ds.agents", "ds.areas"]);
    // Tables in column 0, one row each; the calls filter sits beside its table.
    expect(["s0", "s2", "s3"].map(id => [layout.column.get(id), layout.row.get(id)])).toEqual([[0, 0], [0, 1], [0, 2]]);
    expect([layout.column.get("f1"), layout.row.get("f1")]).toEqual([1, 0]);
    // Each join takes the next column, centred on every table it has read so far.
    expect([layout.column.get("j4"), layout.row.get("j4")]).toEqual([2, 0.5]);
    expect([layout.column.get("j5"), layout.row.get("j5")]).toEqual([3, 1]);
    // The last step sits on the middle of all three tables.
    expect([layout.column.get("f6"), layout.row.get("f6")]).toEqual([4, 1]);
    expect(layout.root).toBe("f6");
    expect(layout.table.get("s2")).toBe("ds.agents");
  });
});
