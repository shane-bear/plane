/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TIssuePriorities } from "./issues";

export type TAtppPhase = "Explore" | "Build" | "Polish" | "Finalize";
export type TAtppAction =
  | "read"
  | "stable"
  | "filter"
  | "history"
  | "create"
  | "regrade"
  | "state_cas"
  | "transition_note"
  | "idea";
export type TAtppContract = {
  schema: number;
  rules_version: string;
  development_phase: TAtppPhase | null;
  phase_ref: string;
  policy_revision: number;
  capabilities: TAtppAction[];
};
export type TAtppPolicy = {
  execution_states?: Record<string, string>;
  id: string;
  identifier: string;
  workspace_slug: string;
  priority_mode: "standard" | "atpp";
  atpp_contract: TAtppContract;
  atpp_ideas?: boolean;
  allowed_actions: (TAtppAction | "policy" | "comment")[];
};
export type TAtppPolicyEdit = Pick<TAtppPolicy, "priority_mode" | "atpp_ideas"> &
  Pick<TAtppContract, "development_phase" | "phase_ref"> & { decision_ref: string };
export type TAtppScope = "Direct" | "InPhase" | "OutOfPhase" | "Unfiltered" | "Undecidable" | "Task";
export type TAtppAnchor = "01" | "02" | "04" | "05" | "06" | "08";
export type TAtppCode = `ATPP-${TAtppAnchor | "03" | "07" | "09" | "10" | "11"}`;
export type TAtppTR =
  | { untested: true }
  | { revision: string; environment: string; setup: string; successes: number; attempts: number };
export type TAtppInputs = {
  kind: "bug" | "task" | "idea";
  evidence: string;
  direct_requirement?: boolean;
  requirement_ref?: string | null;
  decision_ref?: string | null;
  severity?: "S1" | "S2" | "S3" | null;
  probability?: "P0" | "P1" | "P2" | "P3" | null;
  tr?: TAtppTR;
  needed_evidence?: string | null;
  smoke_block?: string | null;
  smoke_ref?: string | null;
  task_anchor?: TAtppAnchor;
  subtype?: string | null;
  rationale?: string;
};
export type TAtppAssessment = Omit<TAtppInputs, "evidence"> & {
  evidence?: string;
  change_reason?: string | null;
  has_decision?: boolean;
  status: "rated" | "needs_evidence" | "pending" | "review_required";
  code: TAtppCode | null;
  scope: TAtppScope | null;
  rules_version: string;
  revision: number;
};
export type TAtppItem = {
  id: string;
  project: string;
  sequence_id: number;
  name: string;
  created_at: string;
  state: string | null;
  state_group: string | null;
  state_revision: number;
  is_draft: boolean;
  archived_at: string | null;
  external_source: string | null;
  external_id: string | null;
  priority: TIssuePriorities;
  atpp: TAtppAssessment | null;
  policy_revision: number;
  legacy_title_conflict?: boolean;
  band_history?: { id: string; before: string; after: string; actor: string; created_at: string }[];
};
export type TAtppEvent = {
  id: string;
  issue: string;
  actor: string;
  created_at: string;
  revision: number;
  reason: string;
  before: TAtppAssessment | null;
  after: TAtppAssessment;
  policy: Pick<TAtppContract, "development_phase" | "phase_ref" | "policy_revision">;
};
export type TAtppFilters = {
  label?: string[];
  assignee?: string[];
  atpp_code?: TAtppCode[];
  atpp_scope?: TAtppScope[];
  atpp_kind?: TAtppAssessment["kind"][];
  atpp_status?: (TAtppAssessment["status"] | "unclassified")[];
};
