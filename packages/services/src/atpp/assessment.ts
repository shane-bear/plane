/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type {
  TAtppAction,
  TAtppAnchor,
  TAtppAssessment,
  TAtppCode,
  TAtppContract,
  TAtppInputs,
  TAtppItem,
  TAtppPhase,
  TAtppPolicy,
} from "@plane/types";

export const ATPP_ANCHORS: readonly TAtppAnchor[] = ["01", "02", "04", "05", "06", "08"];
export const ATPP_CODES: readonly TAtppCode[] = [
  "ATPP-01",
  "ATPP-02",
  "ATPP-03",
  "ATPP-04",
  "ATPP-05",
  "ATPP-06",
  "ATPP-07",
  "ATPP-08",
  "ATPP-09",
  "ATPP-10",
  "ATPP-11",
];
export const ATPP_PHASES = { Explore: 3, Build: 5, Polish: 7, Finalize: 10 } as const;
export const ATPP_QUEUES = [
  "admitted",
  "deferred",
  "needs_evidence",
  "pending",
  "unclassified",
  "review_required",
  "unsupported",
] as const;
export type TAtppQueue = (typeof ATPP_QUEUES)[number];
export const supportsAtpp = (contract?: TAtppContract) =>
  contract?.schema === 1 &&
  contract.rules_version === "ATPP-1.1" &&
  Boolean(contract.phase_ref) &&
  Number.isSafeInteger(contract.policy_revision) &&
  contract.policy_revision > 0 &&
  (contract.development_phase === null || Object.hasOwn(ATPP_PHASES, contract.development_phase));
export const canAtpp = (policy: TAtppPolicy, action: TAtppAction | "policy") =>
  supportsAtpp(policy.atpp_contract) &&
  policy.allowed_actions.includes(action) &&
  (action === "policy" || (policy.priority_mode === "atpp" && policy.atpp_contract.capabilities.includes(action)));

export function atppQueue(grade: TAtppAssessment | null): TAtppQueue {
  if (!grade) return "unclassified";
  if (grade.rules_version !== "ATPP-1.1") return "unsupported";
  if (grade.status !== "rated") return grade.status;
  if (grade.scope === "OutOfPhase") return "deferred";
  if (grade.scope === "Task" && !(grade.direct_requirement || grade.has_decision || grade.decision_ref))
    return "pending";
  return "admitted";
}

export function compareAtppItems(a: TAtppItem, b: TAtppItem) {
  const first = atppQueue(a.atpp),
    second = atppQueue(b.atpp);
  if (first !== second) return ATPP_QUEUES.indexOf(first) - ATPP_QUEUES.indexOf(second);
  if (first === "admitted" || first === "deferred") {
    const diff = Number(a.atpp?.code?.slice(5)) - Number(b.atpp?.code?.slice(5));
    if (diff) return diff;
  }
  return a.id.localeCompare(b.id);
}

// This table estimates a preview only. Never send derived data to Plane.
const table = {
  S1: { P0: "ATPP-01", P1: "ATPP-02", P2: "ATPP-04", P3: "ATPP-06" },
  S2: { P0: null, P1: "ATPP-03", P2: "ATPP-05", P3: "ATPP-08" },
  S3: { P0: null, P1: "ATPP-07", P2: "ATPP-09", P3: "ATPP-10" },
} as const;
export function estimateAtpp(
  input: TAtppInputs,
  phase: TAtppPhase | null
): Pick<TAtppAssessment, "scope" | "code" | "status"> | undefined {
  if (input.kind === "idea") return { scope: null, code: null, status: "pending" };
  if (input.kind === "task")
    return input.task_anchor && ATPP_ANCHORS.includes(input.task_anchor)
      ? { scope: "Task", code: `ATPP-${input.task_anchor}`, status: "rated" }
      : undefined;
  if (input.probability === "P0" && (input.severity !== "S1" || !input.smoke_block?.trim() || !input.smoke_ref?.trim()))
    return;
  if (!input.severity || !input.probability) return { scope: "Undecidable", code: "ATPP-11", status: "needs_evidence" };
  const code = table[input.severity][input.probability];
  if (!code) return;
  const scope = input.direct_requirement
    ? "Direct"
    : !phase
      ? "Unfiltered"
      : Number(code.slice(5)) <= ATPP_PHASES[phase]
        ? "InPhase"
        : "OutOfPhase";
  return { code, scope, status: "rated" };
}

// Explicit allow-list: conversions drop incompatible inputs; clearing a fact on a
// same-kind edit requires an explicit null so a PATCH cannot retain stale evidence.
export function atppInputs(input: TAtppInputs, previous?: TAtppAssessment | null): TAtppInputs {
  const { kind, evidence, decision_ref, direct_requirement, requirement_ref } = input;
  const same = previous?.kind === kind;
  const result: TAtppInputs = { kind, evidence };
  if (decision_ref || (same && previous.decision_ref)) result.decision_ref = decision_ref || null;
  if (kind === "idea") return result;
  result.direct_requirement = !!direct_requirement;
  if (direct_requirement || (same && previous.requirement_ref))
    result.requirement_ref = direct_requirement ? requirement_ref : null;
  if (kind === "task") {
    result.task_anchor = input.task_anchor;
    result.rationale = input.rationale;
    if (input.subtype || (same && previous.subtype)) result.subtype = input.subtype || null;
    return result;
  }
  result.severity = input.severity || null;
  result.probability = input.probability || null;
  result.tr = input.tr;
  if (!input.severity || !input.probability) result.needed_evidence = input.needed_evidence;
  else if (same && previous.needed_evidence) result.needed_evidence = null;
  if (input.probability === "P0") {
    result.smoke_block = input.smoke_block;
    result.smoke_ref = input.smoke_ref;
  } else if (same && previous.probability === "P0") {
    result.smoke_block = null;
    result.smoke_ref = null;
  }
  return result;
}
