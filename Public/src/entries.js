// The shared persisted channel/slot entry shape.
export function entryBody(e) {
  return e.kind === "rule" ? { kind: e.kind, refID: 0, rule: e.rule, ruleTypes: e.ruleTypes } : { kind: e.kind, refID: e.refID };
}

// Smart Rule conditions that are no longer offered. Saved rules keep them until an operator repairs the rule.
export const RETIRED_RULE_FIELDS = ["watched"];
const RETIRED_KEYWORDS = /\b(?:UN)?(?:WATCHED|PLAYED)\b/gi;

/// Retired keywords used outside quoted values in an Advanced Mode expression.
export function retiredTerms(expr) {
  const bare = String(expr || "").replace(/"(?:[^"\\]|\\.)*"/g, '""');
  return [...new Set((bare.match(RETIRED_KEYWORDS) || []).map((term) => term.toUpperCase()))];
}

/// True when a saved rule still uses a retired condition, in its rows or its Advanced Mode expression.
export function ruleNeedsRepair(rule) {
  if (!rule) return false;
  if (rule.expr && rule.expr.trim()) return retiredTerms(rule.expr).length > 0;
  return (rule.rows || []).some((row) => RETIRED_RULE_FIELDS.includes(row.field));
}
