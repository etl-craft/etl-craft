import { useNavigate, useSearchParams } from "react-router-dom";
import { AppLink as Link } from "@/components/navigation";
import { Eyebrow, PageHeader, SelectField } from "@/components/common";
import { cn } from "@/lib/utils";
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

/** Admin sections in their groups: a section list beside the page, and a select on a phone. */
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
      <div className="grid grid-cols-1 gap-6 sm:grid-cols-[11rem_minmax(0,1fr)]">
        <nav aria-label="Administration sections" className="grid content-start gap-4 max-sm:hidden">
          {GROUPS.map(([group, tabs]) => (
            <div key={group} className="grid gap-0.5">
              <Eyebrow className="px-2 pb-1">{group}</Eyebrow>
              {tabs.map((t) => (
                <Link
                  key={t}
                  to={adminPath(t, project)}
                  aria-current={t === tab ? "page" : undefined}
                  className={cn(
                    "relative rounded-md px-2 py-1.5 text-sm text-fg",
                    t === tab ? "bg-sidebar-active font-medium before:absolute before:inset-y-1 before:left-0 before:w-0.5 before:bg-accent" : "hover:bg-fg/5",
                  )}
                >
                  {label(t)}
                </Link>
              ))}
            </div>
          ))}
        </nav>
        <div className="grid min-w-0 grid-cols-1 content-start gap-5">
      {tab === "access" || tab === "alert-channels" || tab === "erasure" ? (
        <SelectField label="Project" compact value={project} onChange={(p) => navigate(adminPath(tab, p))}>
          {codes.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </SelectField>
      ) : null}
      <section aria-label={label(tab)} className="grid grid-cols-1">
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
      </section>
        </div>
      </div>
    </div>
  );
}
