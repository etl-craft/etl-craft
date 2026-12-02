/**
 * Filters a person chose on a page, kept in this browser per account until they clear them or sign out. Each page
 * names its scope (a pipeline's page names the pipeline) and the address parameters that are its filters.
 */
const PREFIX = "etl-craft.filters.";

export const filterKey = (account: string, scope: string): string => `${PREFIX}${account}.${scope}`;

export function readFilters(key: string): [string, string][] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(key) ?? "[]");
    return Array.isArray(saved) ? saved.filter((pair): pair is [string, string] => Array.isArray(pair) && pair.length === 2 && pair.every((part) => typeof part === "string")) : [];
  } catch {
    return []; // blocked or unreadable storage only means nothing is restored
  }
}

export function writeFilters(key: string, pairs: [string, string][]): void {
  try {
    if (pairs.length) window.localStorage.setItem(key, JSON.stringify(pairs));
    else window.localStorage.removeItem(key);
  } catch {
    // blocked storage only means the filters are not remembered
  }
}

/** Sign-out forgets every remembered filter in this browser. */
export function forgetFilters(): void {
  try {
    for (const key of Object.keys(window.localStorage)) if (key.startsWith(PREFIX)) window.localStorage.removeItem(key);
  } catch {
    // nothing was stored
  }
}
