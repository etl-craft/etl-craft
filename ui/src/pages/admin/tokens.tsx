import { words } from "@/lib/labels";
import { createColumnHelper } from "@tanstack/react-table";
import { When } from "@/components/when";
import * as React from "react";
import { useSearchParams } from "react-router-dom";
import { useStickyFilters } from "@/hooks";
import { EmptyState, Notice } from "@/components/common";
import { ActionButton } from "@/components/action-button";
import { DataTable } from "@/components/data-table";
import { FormAction } from "@/components/form-action";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import type { TokenRow } from "@/lib/types";
import { done, ListState, ROLES, useAdminList } from "./shared";

const columns = createColumnHelper<TokenRow>();
const FILTERS = ["attempts"] as const;

/** A token's state: revoked, past its expiry, or usable. */
export const tokenState = (token: TokenRow, now = Date.now()) =>
  token.revoked_at ? "REVOKED" : token.expires_at && Date.parse(token.expires_at) <= now ? "EXPIRED" : "ACTIVE";

export function TokensTab() {
  const list = useAdminList<{ tokens: TokenRow[] }>("/api/v1/tokens");
  useStickyFilters("admin.tokens", FILTERS);
  const [params, setParams] = useSearchParams();
  // Task-attempt credentials are issued per attempt by the engine; people manage the rest.
  const withAttempts = params.get("attempts") === "1";
  const all = list.data?.tokens ?? [];
  const attemptCount = all.filter((t) => t.token_kind === "ATTEMPT").length;
  const shown = withAttempts ? all : all.filter((t) => t.token_kind !== "ATTEMPT");
  const [created, setCreated] = React.useState<string | null>(null);
  const [copied, setCopied] = React.useState(false);

  const tableColumns0 = React.useMemo(() => [
            columns.accessor("name", { header: "Name", cell: (c) => <span className="font-medium">{c.getValue()}</span> }),
            columns.accessor("token_kind", { header: "Kind", cell: (c) => words(c.getValue()) }),
            columns.accessor("role", { header: "Role", cell: (c) => words(c.getValue()) }),
            columns.display({ id: "created", header: "Created", cell: (c) => <>{<When iso={c.row.original.created_at} empty="" />} <span className="text-muted">by {c.row.original.created_by}</span></> }),
            columns.accessor("expires_at", { header: "Expires", cell: (c) => <When iso={c.getValue()} empty="Never" /> }),
            columns.accessor("last_used_at", { header: "Last used", cell: (c) => <When iso={c.getValue()} empty="Never" /> }),
            columns.display({ id: "state", header: "State", cell: (c) => <StatusBadge quiet status={tokenState(c.row.original)} /> }),
            columns.display({
              id: "act",
              header: "Actions",
              cell: (c) =>
                  <ActionButton<unknown> label="Revoke" title={`Revoke ${c.row.original.name}`} effect="Stops this token working at once; clients using it must sign in again." endpoint="/tokens/revoke" availabilityTarget={{ token_id: c.row.original.token_id }} askReason={false} body={() => ({ token_id: c.row.original.token_id })} describe={done("Token revoked.")} variant="danger" size="sm" />,
            }),
          ], []);
  return (
    <div className="grid gap-5">
      <ListState query={list} what="tokens" />
      {created ? (
        <Notice info className="grid gap-2">
          <span>This token is shown once. Store it in your secret manager now.</span>
          <code className="break-all font-mono text-xs">{created}</code>
          <span className="flex gap-2">
            <Button
              size="sm"
              onClick={() => {
                void navigator.clipboard.writeText(created).then(() => setCopied(true));
              }}
            >
              {copied ? "Copied" : "Copy token"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setCreated(null)}>
              I have stored it
            </Button>
          </span>
        </Notice>
      ) : null}
      <Card>
        <CardHeader>
          <CardTitle>API tokens · {list.isSuccess ? shown.length : "…"}</CardTitle>
          <FormAction<{ token: string }>
            label="Create token"
            title="Create an API token"
            effect="The token is shown once, on this page."
            endpoint="/tokens"
            askReason={false}
            variant="primary"
            describe={() => "Token created."}
            onDone={(r) => {
              setCopied(false);
              setCreated(r.token);
            }}
            fields={[
              { name: "name", label: "Name", required: true },
              { name: "role", label: "Role", kind: "select", options: ROLES },
              { name: "expires", label: "Expires after", hint: "365d", initial: "365d" },
            ]}
          />
        </CardHeader>
        {attemptCount ? (
          <label className="flex items-center gap-2 px-4 pb-2 text-sm text-muted">
            <input
              type="checkbox"
              checked={withAttempts}
              onChange={(e) => setParams((previous) => {
                const next = new URLSearchParams(previous);
                if (e.target.checked) next.set("attempts", "1");
                else next.delete("attempts");
                return next;
              }, { replace: true })}
            />
            Show task-attempt credentials ({attemptCount.toLocaleString()})
          </label>
        ) : null}
        <DataTable
          find
          label="API tokens"
          data={shown}
          empty={list.isSuccess ? <EmptyState title="No tokens." nextStep="Create a token for a registered account to authenticate a client." /> : undefined}
          columns={tableColumns0}
        />
      </Card>
    </div>
  );
}
