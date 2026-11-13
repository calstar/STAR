/**
 * The wire form of a per-run valve plan: `:VALVES=<role>=<ms|shut>,...` on a TRANSITION, parsed by
 * ValvePlan.hpp. A role name containing a separator is REFUSED rather than mangled. The sequencer
 * decides everything physical (which states, which valves, whether a delay fits).
 */

/** Matches kMaxValveDelayMs in ValvePlan.hpp: a wire ceiling, not the real limit. */
export const MAX_VALVE_DELAY_MS = 60000;

export interface ValvePlanEntry {
  shut?: boolean;
  delayMs?: number;
}

/** The `:VALVES=...` suffix, '' for an empty plan (`:VALVES=` alone is a parse error), or an
 *  error sentence. */
export function valvePlanSuffix(plan: unknown): { suffix: string } | { error: string } {
  if (plan === null || typeof plan !== 'object' || Array.isArray(plan))
    return { error: 'expected an object keyed by valve name' };

  const fields: string[] = [];
  for (const [role, raw] of Object.entries(plan as Record<string, unknown>)) {
    if (!role.trim() || /[,=:\n\r]/.test(role))
      return {
        error: `valve name "${role}" cannot be sent (it must not be empty or contain , = : or a newline)`,
      };
    if (!raw || typeof raw !== 'object')
      return { error: `valve "${role}" has no plan` };
    const entry = raw as ValvePlanEntry;
    if (entry.shut) {
      fields.push(`${role}=shut`);
      continue;
    }
    // Absent delay = 0, sent explicitly: an absent ROLE means "use the CSV", the opposite.
    const d = entry.delayMs ?? 0;
    if (!Number.isInteger(d) || d < 0 || d > MAX_VALVE_DELAY_MS)
      return { error: `valve "${role}" has an invalid delay: ${entry.delayMs}` };
    fields.push(`${role}=${d}`);
  }

  return { suffix: fields.length > 0 ? `:VALVES=${fields.join(',')}` : '' };
}
