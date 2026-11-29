import { useLocation } from "react-router-dom";
import { AppLink } from "@/components/navigation";
import { agentsPath, maintenancePath, monitorPath, pausedPath, pipelinesPath, runsPath, scheduledPath, systemPath, uploadsPath } from "@/lib/routes";

type Entry = readonly [label: string, to: string, active: boolean];

function Links({ label, entries }: { label: string; entries: Entry[] }) {
  return <nav aria-label={label} className="flex flex-wrap gap-1 border-b border-border px-2 py-1">
    {entries.map(([name, to, active]) => <AppLink key={name} to={to} aria-current={active ? "page" : undefined}
      className={active ? "rounded-md bg-sidebar-active px-3 py-2 text-sm font-semibold" : "rounded-md px-3 py-2 text-sm text-muted hover:bg-surface-2 hover:text-fg"}>{name}</AppLink>)}
  </nav>;
}

export function WorkspaceNavigation({ code }: { code?: string }) {
  const { pathname } = useLocation();
  const maintenance: Entry[] = [
    ["System health", systemPath, pathname === systemPath],
    ["Agents", agentsPath, pathname === agentsPath],
  ];
  if (code) maintenance.push(["Project maintenance", maintenancePath(code), pathname === maintenancePath(code)]);
  if (maintenance.some(([, , active]) => active)) return <Links label="Maintenance views" entries={maintenance} />;
  if (!code) return null;
  const inList = [pipelinesPath(code), scheduledPath(code), pausedPath(code), uploadsPath(code)].includes(pathname);
  const views: Entry[] = [
    ["Monitor", monitorPath(code), pathname === monitorPath(code)],
    ["Pipeline list", pipelinesPath(code), inList],
    ["Run history", runsPath(code), pathname === runsPath(code)],
  ];
  if (!views.some(([, , active]) => active)) return null;
  return <Links label="Pipeline views" entries={views} />;
}
