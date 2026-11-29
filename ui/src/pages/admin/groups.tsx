import * as React from "react";
import { createColumnHelper } from "@tanstack/react-table";
import { ActionButton } from "@/components/action-button";
import { DataTable } from "@/components/data-table";
import { FormAction } from "@/components/form-action";
import { SelectedRecord, useSelectedRecord } from "@/components/selected-record";
import { StatusBadge } from "@/components/status";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Notice } from "@/components/common";
import type { Group } from "@/lib/types";
import { done, ListState, useAdminList } from "./shared";

const columns = createColumnHelper<Group>();

export function GroupsTab() {
  const list = useAdminList<{ groups: Group[] }>("/api/v1/groups");
  const groups = list.data?.groups ?? [];
  const [picked, pick] = useSelectedRecord("group");
  const group = groups.find((g) => g.name === picked);
  const tableColumns0 = React.useMemo(() => [
            columns.accessor("name", { header: "Group", cell: (c) => <button type="button" className="break-all text-left font-medium text-accent hover:underline" onClick={() => pick(c.getValue())}>{c.getValue()}</button> }),
            columns.accessor("description", { header: "Description", cell: (c) => c.getValue() ?? "" }),
            // A large group's members would fill the row; they are listed with the selected group below.
            columns.display({ id: "members", header: "Members", cell: (c) => <span className="num">{c.row.original.members.length}</span> }),
            columns.display({ id: "state", header: "State", cell: (c) => <StatusBadge quiet status={c.row.original.active_flag === "Y" ? "ACTIVE" : "DISABLED"} /> }),
            columns.display({
              id: "act",
              header: "Actions",
              cell: (c) =>
                <ActionButton<unknown> label="Disable" title={`Disable ${c.row.original.name}`} effect="Stops this group granting access; its grants and history stay." endpoint="/groups/disable" askReason={false} body={() => ({ name: c.row.original.name })} describe={done("Group disabled.")} variant="danger" size="sm" />,
            }),
          ], [pick]);
  return (
    <div className="grid gap-5">
      <ListState query={list} what="groups" />
      <Card>
        <CardHeader>
          <CardTitle>Groups · {groups.length}</CardTitle>
          <div className="flex flex-wrap gap-2">
            <FormAction
              label="Add group"
              title="Add a group"
              effect="Creates an empty group that grants can name."
              endpoint="/groups"
              askReason={false}
              variant="primary"
              describe={done("Group added.")}
              fields={[
                { name: "name", label: "Group name", required: true },
                { name: "description", label: "Description" },
              ]}
            />
            <FormAction
              label="Add member"
              title="Add a member"
              effect="Gives the account the access the group is granted."
              endpoint="/groups/members"
              askReason={false}
              describe={done("Member added.")}
              fields={[
                { name: "name", label: "Group", kind: "select", options: groups.filter((g) => g.active_flag === "Y").map((g) => g.name), required: true },
                { name: "account", label: "Account name", required: true },
              ]}
            />
          </div>
        </CardHeader>
        <DataTable
          find
          label="Groups"
          data={groups}
          nextStep="Add a group above, then assign its members and project grants."
          empty={list.isSuccess ? "No groups yet." : undefined}
          columns={tableColumns0}
          highlight={(g) => g.name === group?.name}
        />
      </Card>
      {picked && list.isSuccess && !group ? <Notice>Group {picked} does not exist. Choose another group above.</Notice> : null}
      {group ? <SelectedRecord title={`Group ${group.name}`} onClose={() => pick(null)}>
        <p className="m-0 break-words text-muted">{group.description || "No description."}</p>
        <section aria-label="Members" className="grid gap-1">
          <h3 className="font-medium">Members · {group.members.length}</h3>
          {group.members.length ? <ul className="m-0 grid list-none gap-1 p-0 sm:grid-cols-2 lg:grid-cols-3">
            {group.members.map((m) => <li key={m} className="flex min-w-0 items-center gap-1">
              <span className="min-w-0 break-all">{m}</span>
              <ActionButton<unknown> label="Remove" title={`Remove ${m} from ${group.name}`} effect="Access granted through the group ends for this account." endpoint="/groups/members/remove" askReason={false} body={() => ({ name: group.name, account: m })} describe={done(`${m} removed.`)} size="sm" variant="ghost" />
            </li>)}
          </ul> : <p className="m-0 text-muted">No members yet. Add one with Add member above.</p>}
        </section>
      </SelectedRecord> : null}
    </div>
  );
}
