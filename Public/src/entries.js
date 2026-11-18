// The shared persisted channel/slot entry shape.
export function entryBody(e) {
  return e.kind === "rule" ? { kind: e.kind, refID: 0, rule: e.rule, ruleTypes: e.ruleTypes } : { kind: e.kind, refID: e.refID };
}
