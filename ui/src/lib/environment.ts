export interface EnvironmentInfo {
  type: string;
  name: string | null;
}

/** Mirrors the server's label: production is unmistakable, other types keep their name. */
export function environmentLabel(env: EnvironmentInfo): string {
  if (env.type === "PROD") return "PRODUCTION";
  return env.name ? `${env.type} · ${env.name}` : env.type;
}

export const isProduction = (env: EnvironmentInfo): boolean => env.type === "PROD";

/** Each non-production environment type has its own hue; production stays solid red with a shield. */
const ENV_HUES: Record<string, string> = { DEV: "var(--mark-mid)", SIT: "var(--mark-in)", UAT: "var(--mark-join)", SANDBOX: "var(--mark-out)" };
export const environmentHue = (env: EnvironmentInfo): string | null => ENV_HUES[env.type] ?? null;
