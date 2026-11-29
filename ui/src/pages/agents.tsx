import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { When } from "@/components/when";
import { createColumnHelper } from "@tanstack/react-table";
import { EmptyState, Fact, FactList, Loading, Notice, PageHeader } from "@/components/common";
import { SelectedRecord, useSelectedRecord } from "@/components/selected-record";
import { RowActions, type RowAction } from "@/components/row-actions";
import { DataTable } from "@/components/data-table";
import { StatusBadge } from "@/components/status";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { getJson } from "@/lib/api";
import type { AgentRow, AgentsView } from "@/lib/types";
import { useDocumentTitle } from "@/title";

const columns = createColumnHelper<AgentRow>();
const reply = (r: { message?: string }) => r.message ?? "Command sent to the agent.";

const command = (agent: AgentRow, name: string, label: string, effect: string, danger?: boolean): RowAction => ({
  label,
  title: `${label} agent ${agent.agent_id}`,
  effect: `${effect} Agent ${agent.agent_id} on ${agent.host}.`,
  endpoint: "/agents/commands",
  body: () => ({ agent_id: agent.agent_id, command: name }),
  describe: reply,
  askReason: false,
  danger,
});

const controls = (a: AgentRow) => <RowActions
  name={`agent ${a.agent_id}`}
  agent={a.agent_id}
  actions={[
    command(a, "DRAIN", "Drain", "Stops this agent claiming new tasks; its running tasks finish."),
    command(a, "RESUME", "Resume", "Lets this agent claim new tasks again."),
    command(a, "STOP", "Stop", "Stops the agent process; its running attempts are stopped and retried under their retry rules.", true),
  ]}
/>;

export function Agents() {
  useDocumentTitle("Agents");
  const list = useQuery({ queryKey: ["agents"], queryFn: () => getJson<AgentsView>("/api/v1/agents"), refetchInterval: 10_000 });
  const rows = list.data?.agents ?? [];
  const [picked, pick] = useSelectedRecord("agent");
  const agent = rows.find((a) => String(a.agent_id) === picked);
  const tableColumns0 = React.useMemo(() => [
            columns.accessor("agent_id", { header: "Agent", cell: (c) => <button type="button" className="font-medium text-accent hover:underline" onClick={() => pick(String(c.getValue()))}>{c.getValue()}</button> }),
            columns.accessor("pool", { header: "Pool" }),
            columns.accessor("host", { header: "Host" }),
            columns.accessor("version", { header: "Version" }),
            columns.accessor("status", { header: "State", cell: (c) => <StatusBadge quiet status={c.getValue()} /> }),
            columns.accessor("heartbeat_at", { header: "Last heartbeat", cell: (c) => <When iso={c.getValue()} /> }),
            columns.display({ id: "attempts", header: "Running attempts", cell: (c) => c.row.original.attempts.length }),
            columns.display({ id: "free", header: "Free CPU / memory", cell: (c) => `${c.row.original.free_cpu.toFixed(1)} / ${c.row.original.free_memory_mb} MB` }),
            columns.display({ id: "pending", header: "Pending commands", cell: (c) => c.row.original.pending_commands.map((p) => p.command).join(", ") || "None" }),
            columns.display({
              id: "act",
              header: "Actions",
              cell: (c) => controls(c.row.original),
            }),
          ], [pick]);
  return (
    <div className="grid grid-cols-1 gap-5">
      <PageHeader title="Agents" subtitle="Worker processes that claim tasks, by pool" />
      {list.isError ? <Notice>{(list.error as Error).message}</Notice> : null}
      {list.isPending ? <Loading what="agents" /> : null}
      <Card>
        <CardHeader>
          <CardTitle>Registered agents · {rows.length}</CardTitle>
        </CardHeader>
        <DataTable find
          label="Agents"
          data={rows}
          empty={list.isSuccess ? <EmptyState title="No agents have registered" nextStep={<>Start one with <code className="font-mono">etl-craft agent</code> and an agent token. Deployments that run tasks on the controller&apos;s host do not use agents.</>} /> : undefined}
          columns={tableColumns0}
          highlight={(a) => a.agent_id === agent?.agent_id}
        />
      </Card>
      {picked && list.isSuccess && !agent ? <Notice>Agent {picked} is not registered any more. Choose another agent above.</Notice> : null}
      {agent ? <SelectedRecord title={`Agent ${agent.agent_id}`} onClose={() => pick(null)} actions={controls(agent)}>
        <FactList inline>
          <Fact inline label="Pool">{agent.pool}</Fact>
          <Fact inline label="Host">{agent.host}</Fact>
          <Fact inline label="Version">{agent.version}</Fact>
          <Fact inline label="State"><StatusBadge quiet status={agent.status} /></Fact>
          <Fact inline label="Last heartbeat"><When iso={agent.heartbeat_at} /></Fact>
          <Fact inline label="Free CPU / memory">{`${agent.free_cpu.toFixed(1)} / ${agent.free_memory_mb} MB`}</Fact>
        </FactList>
        <section aria-label="Running attempts" className="grid gap-1">
          <h3 className="font-medium">Running attempts · {agent.attempts.length}</h3>
          {agent.attempts.length ? <ul className="m-0 flex list-none flex-wrap gap-2 p-0">{agent.attempts.map((id) => <li key={id} className="num">Attempt {id}</li>)}</ul> : <p className="m-0 text-muted">None: this agent is not running any attempt.</p>}
        </section>
        <section aria-label="Pending commands" className="grid gap-1">
          <h3 className="font-medium">Pending commands · {agent.pending_commands.length}</h3>
          {agent.pending_commands.length ? <ul className="m-0 list-none p-0">{agent.pending_commands.map((p, index) => <li key={index}>{p.command}</li>)}</ul> : <p className="m-0 text-muted">None waiting for the agent.</p>}
        </section>
      </SelectedRecord> : null}
    </div>
  );
}
