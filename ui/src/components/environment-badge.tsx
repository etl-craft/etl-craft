import { ShieldAlert } from "lucide-react";
import { environmentHue, environmentLabel, isProduction, type EnvironmentInfo } from "@/lib/environment";
import { cn } from "@/lib/utils";

/**
 * One colour rule for every place the environment appears: production is solid red with a shield; DEV, SIT, UAT and
 * SANDBOX are tinted chips with a dot in their own hue; any other type is a quiet raised chip. They differ in
 * lightness, symbol and words, not in hue alone.
 */
const tone = (env: EnvironmentInfo): string =>
  isProduction(env) ? "bg-[var(--env-prod)] text-[var(--env-prod-fg)]" : "bg-surface text-muted shadow-raised";

const tint = (env: EnvironmentInfo) => {
  const hue = environmentHue(env);
  return hue && !isProduction(env) ? { background: `color-mix(in oklab, ${hue} 16%, var(--surface))`, color: "var(--fg)" } : undefined;
};

function Dot({ env }: { env: EnvironmentInfo }) {
  const hue = environmentHue(env);
  return hue && !isProduction(env) ? <span aria-hidden className="size-1.5 shrink-0 rounded-full" style={{ background: hue }} /> : null;
}

export function EnvironmentBadge({ env, className }: { env: EnvironmentInfo; className?: string }) {
  return (
    <span style={tint(env)} className={cn("inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-sm px-2 text-[11px] font-semibold tracking-wide", tone(env), className)}>
      {isProduction(env) ? <ShieldAlert aria-hidden className="size-3.5 shrink-0" /> : <Dot env={env} />}
      {environmentLabel(env)}
    </span>
  );
}

/** The environment as the last segment of the project switcher: one control, one height, one border. */
export function EnvironmentSegment({ env, className }: { env: EnvironmentInfo; className?: string }) {
  return (
    <span style={tint(env)} className={cn("inline-flex items-center gap-1 self-stretch whitespace-nowrap px-2.5 text-[11px] font-semibold tracking-wide", isProduction(env) ? "bg-[var(--env-prod)] text-[var(--env-prod-fg)]" : "border-l border-border-strong bg-surface-2 text-muted", className)}>
      {isProduction(env) ? <ShieldAlert aria-hidden className="size-3.5 shrink-0" /> : <Dot env={env} />}
      {environmentLabel(env)}
    </span>
  );
}

/** The full-width bar above the header says which environment this is, once; the project is in the switcher. */
export function EnvironmentStrip({ env }: { env: EnvironmentInfo }) {
  return (
    <div role="status" className={cn("flex min-h-7 shrink-0 items-center justify-center gap-2 px-3 py-1 text-center text-xs font-semibold tracking-wide", tone(env))}>
      {isProduction(env) ? <ShieldAlert aria-hidden className="size-4 shrink-0" /> : null}
      {isProduction(env) ? "PRODUCTION — changes here affect live data" : environmentLabel(env)}
    </div>
  );
}
