import { RunLabel } from "@/components/run-label";
import { useParams } from "react-router-dom";
import { Breadcrumbs, Loading, Notice, PageHeader } from "@/components/common";
import { Card } from "@/components/ui/card";
import { useItems, WorkItems } from "@/components/work-items";
import { useProjectInfo, useRunReference } from "@/hooks";
import { pipelinesPath, pipelinePath, runPath, taskPath } from "@/lib/routes";
import { useDocumentTitle } from "@/title";

export function Items() {
  const { project: code = "", pipeline = "", runId = "", task = "" } = useParams();
  const addressed = useRunReference(code, runId);
  const info = useProjectInfo(code);
  useDocumentTitle(`Items · ${task} · run ${runId}`, code, info.project && { type: info.project.environment_type, name: info.project.environment_name });
  const items = useItems(code, pipeline, runId, task);
  if (addressed.isError) return <Notice>{(addressed.error as Error).message}</Notice>;
  if (addressed.isPending) return <Loading what="the selected run" />;
  return (
    <div className="grid grid-cols-1 gap-5">
      <Breadcrumbs trail={[{ label: "Pipelines", to: pipelinesPath(code) }, { label: pipeline, to: pipelinePath(code, pipeline) }, { label: `Run ${addressed.data.pipeline_run_id} · ${addressed.data.run_label ?? ""}`, to: runPath(code, pipeline, addressed.data.pipeline_run_id) }, { label: task, to: taskPath(code, pipeline, task) }, { label: "Items" }]} />
      <PageHeader title={`Items of ${task}`} />
      {items.data ? <RunLabel id={items.data.task_run_id} label={items.data.task_run_label} /> : null}
      <Card><WorkItems code={code} pipeline={pipeline} runId={runId} task={task} /></Card>
    </div>
  );
}
