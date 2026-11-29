import { useNavigate, useSearchParams } from "react-router-dom";
import { PageHeader, SelectField } from "@/components/common";
import { Tabs } from "@/components/tabs";
import { useHealth } from "@/hooks";
import { adminPath } from "@/lib/routes";
import { useDocumentTitle } from "@/title";
import { AlertChannelsTab } from "./admin/alert-channels";
import { AccessTab } from "./admin/access";
import { AccountsTab } from "./admin/accounts";
import { AnnouncementsTab } from "./admin/announcements";
import { ErasureTab } from "./admin/erasure";
import { GroupsTab } from "./admin/groups";
import { RolesTab } from "./admin/roles";
import { PoolsTab, ProjectsTab } from "./admin/projects";
import { TokensTab } from "./admin/tokens";

/** Admin sections in their groups; the tabs keep this order, and a phone picks from the groups. */
const GROUPS: [string, string[]][] = [
  ["Identity and access", ["accounts", "groups", "roles", "tokens", "access"]],
  ["Platform", ["alert-channels", "projects", "pools", "announcements"]],
  ["Governance", ["erasure"]],
];
const TABS = GROUPS.flatMap(([, tabs]) => tabs);
const label = (tab: string) => (tab === "alert-channels" ? "Alert channels" : tab.charAt(0).toUpperCase() + tab.slice(1));

export function Admin() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const health = useHealth();
  const tab = TABS.includes(params.get("tab") ?? "") ? (params.get("tab") as string) : "accounts";
  const codes = (health.data?.projects ?? []).map((p) => p.project);
  const project = params.get("project") ?? codes[0] ?? "";
  useDocumentTitle(`Administration · ${tab}`);
  return (
    <div className="grid grid-cols-1 gap-5">
      <PageHeader title="Administration" subtitle="Accounts, access, projects and platform settings" />
      <div className="sm:hidden">
        <SelectField label="Section" compact value={tab} onChange={(t) => navigate(adminPath(t, project))}>
          {GROUPS.map(([group, tabs]) => <optgroup key={group} label={group}>{tabs.map((t) => <option key={t} value={t}>{label(t)}</option>)}</optgroup>)}
        </SelectField>
      </div>
      <Tabs className="max-sm:hidden" tabs={TABS.map((t) => ({ id: t, label: label(t) }))} value={tab} onChange={(t) => navigate(adminPath(t, project))} />
      {tab === "access" || tab === "alert-channels" || tab === "erasure" ? (
        <SelectField label="Project" compact value={project} onChange={(p) => navigate(adminPath(tab, p))}>
          {codes.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </SelectField>
      ) : null}
      <div id="tabpanel" role="tabpanel" aria-labelledby={`tab-${tab}`} className="grid grid-cols-1">
        {tab === "accounts" ? <AccountsTab /> : null}
        {tab === "groups" ? <GroupsTab /> : null}
        {tab === "roles" ? <RolesTab /> : null}
        {tab === "tokens" ? <TokensTab /> : null}
        {tab === "alert-channels" && project ? <AlertChannelsTab key={project} project={project} /> : null}
        {tab === "access" ? <AccessTab project={project} projects={codes} /> : null}
        {tab === "projects" ? <ProjectsTab /> : null}
        {tab === "pools" ? <PoolsTab /> : null}
        {tab === "announcements" ? <AnnouncementsTab /> : null}
        {tab === "erasure" ? <ErasureTab code={project} /> : null}
      </div>
    </div>
  );
}
