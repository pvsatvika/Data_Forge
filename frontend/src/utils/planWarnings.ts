/**
 * Extract clean, deduplicated warning messages for skipped or incompatible
 * AI recommendations returned in CleaningPlanResponse.warnings.
 */
export function getPlanWarnings(plan?: { warnings?: unknown } | null): string[] {
  if (!plan || !Array.isArray(plan.warnings)) {
    return [];
  }
  const seen = new Set<string>();
  const cleaned: string[] = [];
  for (const raw of plan.warnings) {
    if (typeof raw !== 'string') continue;
    const text = raw.trim();
    if (!text || seen.has(text)) continue;
    seen.add(text);
    cleaned.push(text);
  }
  return cleaned;
}
