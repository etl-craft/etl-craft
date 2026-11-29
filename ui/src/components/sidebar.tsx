import { BookOpen, House, PanelLeftClose, PanelLeftOpen, ShieldCheck, SquareTerminal, Workflow, Wrench, type LucideIcon } from "lucide-react";
import { matchPath, useLocation } from "react-router-dom";
import { AppLink } from "@/components/navigation";
import { adminPath, agentsPath, catalogPath, consolePath, homePath, monitorPath, projectHomePath, projectsPath, systemPath } from "@/lib/routes";
import { cn } from "@/lib/utils";

const row = (collapsed: boolean, active: boolean) =>
  cn(
    "relative flex h-control items-center gap-2.5 text-[13px]",
    collapsed ? "justify-center" : "px-4",
    active ? "bg-sidebar-active font-medium text-fg before:absolute before:inset-y-0 before:left-0 before:w-0.5 before:bg-accent" : "text-sidebar-fg hover:bg-fg/5 hover:text-fg",
  );

/** The one navigation every page shares: icons always show; labels show when expanded. */
export function Sidebar({
  code,
  collapsed,
  onToggle,
}: {
  code?: string;
  collapsed: boolean;
  onToggle: () => void;
}) {
  const { pathname } = useLocation();
  const section = matchPath("/projects/:project/:section/*", pathname)?.params.section;
  const items: [string, LucideIcon, string, boolean][] = [
    ["Home", House, code ? projectHomePath(code) : homePath, pathname === homePath || pathname === projectsPath || (!!code && pathname === projectHomePath(code))],
  ];
  if (code) items.push(
    ["Pipelines", Workflow, monitorPath(code), ["monitor", "pipelines", "runs", "scheduled", "paused", "held", "uploads"].includes(section ?? "")],
    ["Catalog", BookOpen, catalogPath(code), section === "catalog"],
  );
  items.push(["Maintenance", Wrench, systemPath, pathname === systemPath || pathname === agentsPath || section === "maintenance"]);
  if (code) items.push(["Console", SquareTerminal, consolePath(code), section === "console"]);
  items.push(["Admin", ShieldCheck, adminPath(), pathname === "/admin"]);
  return (
    <div className="flex h-full flex-col">
      <nav aria-label="Main" className="flex-1 overflow-y-auto py-2">
        {items.map(([label, Icon, to, active]) => (
          <AppLink key={label} to={to} aria-current={active ? "page" : undefined} title={collapsed ? label : undefined} className={row(collapsed, active)}>
            <Icon aria-hidden className="size-4 shrink-0" />
            <span className={cn("truncate", collapsed && "sr-only")}>{label}</span>
          </AppLink>
        ))}
      </nav>
      <div className="border-t border-border py-1">
        <button
          type="button"
          onClick={onToggle}
          aria-label={collapsed ? "Expand the navigation" : "Collapse the navigation"}
          aria-expanded={!collapsed}
          title={collapsed ? "Expand" : "Collapse"}
          className={cn(row(collapsed, false), "hidden w-full cursor-pointer lg:flex")}
        >
          {collapsed ? <PanelLeftOpen aria-hidden className="size-[18px]" /> : <PanelLeftClose aria-hidden className="size-[18px]" />}
          <span className={cn(collapsed && "sr-only")}>Collapse</span>
        </button>
      </div>
    </div>
  );
}
