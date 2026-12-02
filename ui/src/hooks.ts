import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as React from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { ApiError, getJson, postJson, project } from "@/lib/api";
import { readProject } from "@/lib/project-memory";
import { filterKey, readFilters, writeFilters } from "@/lib/sticky-filters";
import type { About, Identity, ProjectHealth, RunView } from "@/lib/types";

export function useIdentity(code?: string) {
  return useQuery({
    queryKey: ["whoami", code ?? null],
    queryFn: () => getJson<Identity>("/api/v1/whoami", { project: code }),
  });
}

/** The package and Engine DB schema versions, which never change while the page is open. */
export function useAbout() {
  return useQuery({ queryKey: ["about"], queryFn: () => getJson<About>("/api/v1/about"), staleTime: Infinity });
}

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: () => getJson<ProjectHealth>("/api/v1/project-health"),
    refetchInterval: 30_000,
  });
}

/**
 * The project the interface is working in: the one in the address, else the last one opened, else
 * the account's default project, else the only project there is. Each must still be active, so a
 * disabled project is never offered. ``undefined`` means the person has to choose.
 */
export function useActiveProject(): { code: string | undefined; ready: boolean; choices: string[] } {
  const { project: addressed } = useParams();
  const health = useHealth();
  const identity = useIdentity();
  const choices = (health.data?.projects ?? []).map((p) => p.project);
  const ready = health.isSuccess && identity.isSuccess;
  const found = [addressed, readProject(), identity.data?.settings.default_project, choices.length === 1 ? choices[0] : null].find(
    (code) => code && (code === addressed || choices.includes(code)),
  );
  return { code: found ?? undefined, ready, choices };
}

export const useProjectInfo = (code: string | undefined) => {
  const health = useHealth();
  return { ...health, project: health.data?.projects.find((p) => p.project === code) };
};

export type ActionAvailability = {
  action: string;
  endpoint: string;
  method: string;
  available: boolean;
  reason: string;
  control?: string | null;
  replacement?: boolean;
};

export type AvailabilityTarget = { account_name?: string; account_role?: string; agent_id?: number; role_name?: string; role_action?: string; channel_name?: string; pool_name?: string; token_id?: number; announcement_id?: number; pipeline_codes?: string[]; with_warehouse?: boolean; preview_table?: string; rehash_target?: string; binding_tag?: string; task_code?: string; run_id?: number; reset_position?: string; attempt_id?: number; group_name?: string; member_name?: string; project_code?: string };

export function useActionAvailability(code?: string, pipeline?: string, enabled = true, target?: AvailabilityTarget) {
  return useQuery({
    queryKey: ["action-availability", code, pipeline, target],
    queryFn: () => getJson<{ actions: ActionAvailability[]; pipelines?: Record<string, ActionAvailability[]> }>(
      code ? `${project(code)}/capabilities` : "/api/v1/capabilities",
      code ? { definition: true, pipeline_code: pipeline, pipeline_codes: target?.pipeline_codes, with_warehouse: target?.with_warehouse, preview_table: target?.preview_table, rehash_target: target?.rehash_target, binding_tag: target?.binding_tag, task_code: target?.task_code, run_id: target?.run_id, reset_position: target?.reset_position, attempt_id: target?.attempt_id } : target,
    ),
    enabled,
  });
}

export type AvailabilityRead = Pick<ReturnType<typeof useActionAvailability>, "data" | "error" | "isPending">;

export function unavailableAction(query: AvailabilityRead, endpoint: string, method = "POST", control?: { action: string; replacement?: boolean }) {
  const answer = query.data?.actions.find((action) =>
    action.endpoint === "/api/v1" + endpoint && action.method === method
    && (!control || (action.control === control.action && !!action.replacement === !!control.replacement)),
  );
  if (answer) return answer.available ? undefined : answer.reason;
  return query.error?.message ?? (query.isPending ? "Checking availability…" : "Availability is unavailable.");
}

export { project };

export function useTimezone(): string {
  return useIdentity().data?.settings.timezone ?? "UTC";
}

/** One POST to the API as the session; every cached read is refreshed after it succeeds. */
export function useWrite<TResult>(path: string, onDone?: (result: TResult) => void, onError?: (error: unknown) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: unknown) => postJson<TResult>(path, body),
    onError: (error) => onError?.(error),
    onSuccess: (result) => {
      onDone?.(result);
      void client.invalidateQueries();
    },
  });
}

export const failureText = (error: unknown): string | null =>
  error instanceof ApiError ? error.message : error ? "The request did not complete." : null;

/**
 * What the running controller allows to start runs by itself: "NONE" means no schedule or automatic restart
 * starts anything, so only people and triggers do. Absent until a controller has reported.
 */
export function useAutoStarts(): string | undefined {
  const about = useQuery({ queryKey: ["about"], queryFn: () => getJson<About>("/api/v1/about"), refetchInterval: 15_000 });
  return about.data?.controllers[0]?.allowed_auto_restarts;
}

/** Keep the full address value until the operation validates its stored label. */
export function useRunReference(code: string, value: string) {
  return useQuery({
    queryKey: ["run-reference", code, value],
    queryFn: () => getJson<RunView>(`${project(code)}/runs/${encodeURIComponent(value)}`),
    enabled: value !== "",
    retry: false,
  });
}

/**
 * Keep a page's filters (the address parameters in `keys`) until the person clears them or signs out. Opening the
 * page with none of them in the address restores the last ones used there; an address that names any keeps them.
 */
export function useStickyFilters(scope: string, keys: readonly string[]): void {
  const [params, setParams] = useSearchParams();
  const account = useIdentity().data?.name;
  const key = account ? filterKey(account, scope) : null;
  const restored = React.useRef<string | null>(null);
  const current = JSON.stringify(keys.flatMap((name) => params.getAll(name).map((value) => [name, value])));
  React.useEffect(() => {
    if (!key || restored.current === key) return;
    restored.current = key;
    if (current !== "[]") return;
    const saved = readFilters(key).filter(([name]) => keys.includes(name));
    if (!saved.length) return;
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      for (const [name, value] of saved) next.append(name, value);
      return next;
    }, { replace: true });
  }, [key, current, keys, setParams]);
  React.useEffect(() => {
    if (key && restored.current === key) writeFilters(key, JSON.parse(current) as [string, string][]);
  }, [key, current]);
}
