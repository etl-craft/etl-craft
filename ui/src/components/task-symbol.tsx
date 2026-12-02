import { Database, Code, Download, Terminal, FileCheck2, ShieldCheck, Bell, Hourglass, Network, Table2, Plus, Replace, ListPlus, GitMerge, History, Trash2, ListMinus, Eye, type LucideIcon } from "lucide-react";
import type { CatalogTask } from "@/lib/catalog";
import { handlerLabel } from "@/lib/labels";

/** Task identity stays recognisable independently of its run status. */
export function taskSymbol(task: CatalogTask): { icon: LucideIcon; label: string } {
  return kindSymbol(task.handler, task.handler === "SQL" ? task.mapping.write.action : task.script_kind);
}

/** A task's icon and name from its handler and its SQL action or script kind. */
export function kindSymbol(handler: string, detail?: string | null): { icon: LucideIcon; label: string } {
  if (handler === "SQL") {
    const action = detail?.toUpperCase();
    const actions:Record<string, {icon:LucideIcon; label:string}> = {
      CREATE_TABLE:{icon:Table2,label:"Create table"}, SETUP_TABLE:{icon:Plus,label:"Set up table"},
      OVERWRITE_TABLE:{icon:Replace,label:"Overwrite"}, APPEND_TABLE:{icon:ListPlus,label:"Append"},
      SCD1_MERGE:{icon:GitMerge,label:"SCD1 merge"}, SCD2_MERGE:{icon:History,label:"SCD2 merge"},
      DROP_TABLE:{icon:Trash2,label:"Drop table"}, DELETE_ROWS:{icon:ListMinus,label:"Delete rows"},
      CREATE_VIEW:{icon:Eye,label:"Create view"},
    };
    return action && actions[action] ? actions[action] : {icon:Database,label:"Managed SQL"};
  }
  const kind = detail?.toUpperCase();
  if (handler === "PYTHON") return kind === "INGESTION" ? {icon:Download,label:"Python ingestion"} : {icon:Code,label:kind === "UTILITY" ? "Python utility" : "Python"};
  return {icon:({SQL_SCRIPT:Terminal,FILE_VALIDATION:FileCheck2,BUSINESS_RULES:ShieldCheck,ALERT:Bell,EVENT_WAIT:Hourglass,RUN_PIPELINE:Network} as Record<string,LucideIcon>)[handler] ?? Code,label:handlerLabel(handler)};
}

/**
 * What a task does, as a hue: bringing data in, transforming it, checking it, or signalling out. Hues mark kinds
 * beside the text; they never carry run status, which keeps its own colours.
 */
export function taskHue(handler: string, detail?: string | null): string {
  const kind = detail?.toUpperCase();
  if (kind === "INGESTION" || handler === "EVENT_WAIT") return "var(--mark-in)";
  if (handler === "BUSINESS_RULES" || handler === "FILE_VALIDATION") return "var(--mark-filter)";
  if (handler === "ALERT" || handler === "RUN_PIPELINE") return "var(--mark-out)";
  return "var(--mark-mid)";
}

const TAG_HUES = ["in", "mid", "join", "filter", "out"] as const;
/** The same tag always takes the same hue, so a tag is recognisable across pages. */
export function tagHue(tag: string): string {
  let sum = 0;
  for (const char of tag) sum = (sum * 31 + char.charCodeAt(0)) % 9973;
  return `var(--mark-${TAG_HUES[sum % TAG_HUES.length]})`;
}

export const kindLabels:Record<string,string> = {source:"Source",join:"Join",filter:"Filter",expression:"Expression",aggregate:"Aggregate",rules:"Rules",write:"Write",target:"Target",set:"Set operation"};
/** Distinct diagram families identify objects, relations, constraints, computations and writes. */
const ROLE: Record<string, "in" | "mid" | "out" | "join" | "filter"> = {
  source: "in", INGESTION: "in", EVENT_WAIT: "in",
  join: "join", aggregate: "join", set: "join",
  filter: "filter", rules: "filter", BUSINESS_RULES: "filter", FILE_VALIDATION: "filter",
  write: "out", target: "out", ALERT: "out", RUN_PIPELINE: "out",
};
export function kindColor(kind: string): string {
  return `var(--kind-${ROLE[kind] ?? "mid"})`;
}
