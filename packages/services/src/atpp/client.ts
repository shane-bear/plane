/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TAtppEvent, TAtppFilters, TAtppInputs, TAtppItem, TAtppPolicy, TAtppPolicyEdit } from "@plane/types";
import { ATPP_CODES, atppInputs, canAtpp, supportsAtpp } from "./assessment";

export const ATPP_READ = "atpp-v1-primary";
export class AtppError extends Error {
  constructor(
    code: string,
    readonly status?: number
  ) {
    super(code);
  }
}

export type ExecutionFailure = { status: "error"; code: string } | { status: "unconfirmed"; requestId: string };

export function executionFailure(error: unknown, requestId: string): ExecutionFailure {
  if (error instanceof AtppError && error.status && error.status < 500 && error.message !== "write_unconfirmed")
    return { status: "error", code: error.message };
  return { status: "unconfirmed", requestId };
}

type Page<T> = {
  pagination: string;
  count: number;
  results: T[];
  next_cursor: string | null;
  next_page_results: boolean;
  selection: Record<string, unknown>;
  applied_atpp_filters: Record<string, string[]>;
  policy_revision: number;
  head_revision?: number;
};
type State = { id: string; project: string; name: string; group: string; is_triage: boolean };
const requireMatch = (ok: unknown, code = "projection_incomplete") => {
  if (!ok) throw new AtppError(code);
};
// Ordinary lists can be flat, paged or grouped. A pre-contract server can
// still serve five-band data, but must never supply a native badge or policy.
export function checkAtppProjection(data: unknown, echo: unknown): void {
  if (echo === ATPP_READ || !data || typeof data !== "object") return;
  if (Object.hasOwn(data, "atpp") || Object.hasOwn(data, "atpp_contract") || Object.hasOwn(data, "priority_mode"))
    throw new AtppError("unsupported_contract");
  // Do not inspect document bodies or other arbitrary JSON inside an item.
  if (!Object.hasOwn(data, "id")) for (const value of Object.values(data)) checkAtppProjection(value, echo);
}

const positive = (value: number) => Number.isSafeInteger(value) && value > 0;
// Preserve microseconds which Date.parse truncates. Plane emits UTC timestamps.
const timestamp = (s: string) =>
  s.replace(/(?:\.(\d+))?(?:Z|\+00:00)$/, (_, fraction?: string) => "." + (fraction ?? "").padEnd(6, "0"));

// Session traffic only. The supplied base URL is the configured Plane API, not
// a link returned by a page or taken from a work item. No write retries.
export type ExecutionOverview = {
  item: TAtppItem;
  guard: { item: string; policy_revision: number; basis_revision: number; state: string };
  complete: boolean;
  gap: string | null;
  state: { name: string; id: string };
  approval: { budget: { rounds_used: number; max_rounds: number } };
  acceptance: { candidate?: string };
  dispatch: { eligible: boolean; reasons: string[] };
  next: { action: string; owner: string | null };
  fields: Record<string, string>;
  history: { id: string; request_id: string; action: string; by: string; late: boolean }[];
};

export class AtppClient {
  private readonly root: string;
  constructor(
    base: string,
    private readonly workspace: string,
    private readonly project: string,
    private readonly signal?: AbortSignal
  ) {
    this.root =
      base.replace(/\/$/, "") +
      "/api/workspaces/" +
      encodeURIComponent(workspace) +
      "/projects/" +
      encodeURIComponent(project) +
      "/atpp/v1/";
  }
  private async request<T>(path: string, method = "GET", body?: object, current?: (value: T) => boolean): Promise<T> {
    const deadline = Date.now() + 10000;
    const read = method === "GET";
    const dispatch = async (attempt: number): Promise<T> => {
      const timeout = AbortSignal.timeout(Math.max(0, deadline - Date.now()));
      const signal = this.signal ? AbortSignal.any([timeout, this.signal]) : timeout;
      let response: Response | undefined;
      try {
        response = await fetch(this.root + path, {
          method,
          signal,
          cache: "no-store",
          redirect: "error",
          credentials: "include",
          headers: { "Plane-Read": ATPP_READ, ...(body ? { "Content-Type": "application/json" } : {}) },
          ...(body ? { body: JSON.stringify(body) } : {}),
        });
        requireMatch(
          response.headers.get("Plane-Read") === ATPP_READ,
          read ? "unsupported_contract" : "write_unconfirmed"
        );
        if (!response.ok) {
          const error = (await response.json()) as { code?: string };
          throw new AtppError(error.code || "request_failed", response.status);
        }
        const value: T = await response.json();
        if (!current || current(value)) return value;
      } catch (error) {
        if (this.signal?.aborted) throw error;
        if (error instanceof AtppError && (!read || !error.status || (error.status !== 429 && error.status < 500)))
          throw error;
        if (!read) throw new AtppError("write_unconfirmed");
      }
      const retry = response?.headers.get("Retry-After");
      const wait = Math.max(
        attempt === 0 ? 250 : 1000,
        retry ? (/^\d+$/.test(retry) ? Number(retry) * 1000 : Date.parse(retry) - Date.now()) : 0
      );
      if (attempt >= 2 || !Number.isFinite(wait) || Date.now() + wait >= deadline)
        throw new AtppError("read_incomplete");
      // The shared package targets ES2023, before Promise.withResolvers.
      await new Promise<void>((resolve) => setTimeout(resolve, wait));
      return dispatch(attempt + 1);
    };
    return dispatch(0);
  }
  private validatePolicy(policy: TAtppPolicy) {
    requireMatch(
      policy.id === this.project &&
        policy.workspace_slug === this.workspace &&
        !!policy.identifier &&
        ["standard", "atpp"].includes(policy.priority_mode) &&
        Array.isArray(policy.allowed_actions)
    );
    requireMatch(supportsAtpp(policy.atpp_contract), "unsupported_contract");
    return policy;
  }
  async policy(minimum = 1) {
    return this.validatePolicy(
      await this.request<TAtppPolicy>(
        "policy/",
        "GET",
        undefined,
        (p) => p.atpp_contract?.policy_revision >= minimum || !p.atpp_contract
      )
    );
  }
  private async authorize(expected: TAtppPolicy, action: Parameters<typeof canAtpp>[1]) {
    this.validatePolicy(expected);
    const policy = await this.policy(expected.atpp_contract.policy_revision);
    if (
      policy.identifier !== expected.identifier ||
      policy.priority_mode !== expected.priority_mode ||
      policy.atpp_contract.policy_revision !== expected.atpp_contract.policy_revision
    )
      throw new AtppError("policy_conflict", 409);
    requireMatch(canAtpp(policy, action), "unsupported_contract");
    return policy;
  }
  async updatePolicy(policy: TAtppPolicy, changes: TAtppPolicyEdit) {
    await this.authorize(policy, "policy");
    const updated = this.validatePolicy(
      await this.request<TAtppPolicy>("policy/", "PATCH", {
        ...changes,
        if_policy_revision: policy.atpp_contract.policy_revision,
      })
    );
    requireMatch(
      updated.priority_mode === changes.priority_mode &&
        updated.atpp_contract.phase_ref === changes.phase_ref &&
        updated.atpp_contract.development_phase === changes.development_phase &&
        (changes.atpp_ideas === undefined || updated.atpp_ideas === changes.atpp_ideas),
      "write_unconfirmed"
    );
    return updated;
  }
  private validateItem(policy: TAtppPolicy, item: TAtppItem, id?: string) {
    requireMatch(
      !!item.id &&
        (!id || item.id === id) &&
        item.project === this.project &&
        item.policy_revision === policy.atpp_contract.policy_revision &&
        positive(item.state_revision) &&
        positive(item.sequence_id) &&
        typeof item.name === "string" &&
        Number.isFinite(Date.parse(item.created_at)) &&
        ["state", "state_group", "is_draft", "archived_at", "external_source", "external_id", "priority", "atpp"].every(
          (key) => Object.hasOwn(item, key)
        )
    );
    const a = item.atpp;
    if (a !== null) {
      requireMatch(
        a &&
          positive(a.revision) &&
          ["bug", "task", "idea"].includes(a.kind) &&
          typeof a.rules_version === "string" &&
          a.rules_version.trim() &&
          typeof a.direct_requirement === "boolean"
      );
      if (a.rules_version !== policy.atpp_contract.rules_version) {
        // The wire envelope is still required, but another scale's codes
        // and eligibility cannot be interpreted using the current matrix.
        requireMatch(
          (a.scope === null || typeof a.scope === "string") &&
            (((a.status === "rated" || a.status === "needs_evidence") && typeof a.code === "string" && a.code.trim()) ||
              ((a.status === "pending" || a.status === "review_required") && a.code === null && a.scope === null))
        );
        return item;
      }
      requireMatch(
        (a.status === "rated" &&
          !!a.code &&
          ATPP_CODES.includes(a.code) &&
          a.code !== "ATPP-11" &&
          (a.kind === "task"
            ? a.scope === "Task"
            : a.kind === "bug" &&
              !!a.severity &&
              !!a.probability &&
              ["Direct", "InPhase", "OutOfPhase", "Unfiltered"].includes(a.scope ?? ""))) ||
          (a.status === "needs_evidence" && a.code === "ATPP-11" && a.scope === "Undecidable") ||
          ((a.status === "pending" || a.status === "review_required") && a.code === null && a.scope === null)
      );
    }
    return item;
  }
  private itemPath(id: string) {
    return "work-items/" + encodeURIComponent(id) + "/";
  }
  async detail(policy: TAtppPolicy, id: string, visible = false, minAssessment = 0, minState = 1) {
    requireMatch(canAtpp(this.validatePolicy(policy), "read"), "unsupported_contract");
    const item = await this.request<TAtppItem>(
      this.itemPath(id) + (visible ? "?population=visible" : ""),
      "GET",
      undefined,
      (i) => i.state_revision >= minState && (i.atpp?.revision ?? 0) >= minAssessment
    );
    return this.validateItem(policy, item, id);
  }
  async execution(policy: TAtppPolicy, ref: string, minAssessment = 0, minState = 1) {
    requireMatch(canAtpp(this.validatePolicy(policy), "history") && policy.execution_states, "unsupported_contract");
    const snapshot = await this.request<ExecutionOverview>(this.itemPath(ref) + "execution/");
    const { item, guard, state } = snapshot;
    this.validateItem(policy, item);
    requireMatch(
      (ref === item.id || ref === policy.identifier + "-" + item.sequence_id) &&
        guard.item === item.id &&
        guard.policy_revision === item.policy_revision &&
        state.id === item.state &&
        guard.state === item.state &&
        policy.execution_states?.[state.name] === state.id &&
        item.state_revision >= minState &&
        (item.atpp?.revision ?? 0) >= minAssessment &&
        [
          "atpp",
          "state",
          "role",
          "hierarchy",
          "dependencies",
          "estimate",
          "approval",
          "holds",
          "resolution",
          "acceptance",
        ].every((key) => Object.hasOwn(snapshot, key)) &&
        Array.isArray(snapshot.history) &&
        typeof snapshot.complete === "boolean" &&
        (snapshot.complete || snapshot.dispatch.eligible === false)
    );
    return snapshot;
  }
  async execute(
    policy: TAtppPolicy,
    snapshot: ExecutionOverview,
    action: string,
    data: Record<string, unknown>,
    requestId: string
  ) {
    await this.authorize(policy, "create");
    const { item, guard } = snapshot;
    requireMatch(
      guard.item === item.id &&
        item.project === this.project &&
        guard.policy_revision === policy.atpp_contract.policy_revision &&
        Object.hasOwn(snapshot.fields, action),
      "policy_conflict"
    );
    const result = await this.request<{ item: string; request_id: string; id: string; late: boolean }>(
      this.itemPath(item.id) + "execution/",
      "PATCH",
      { guard, action, data, request_id: requestId }
    );
    requireMatch(
      result.item === item.id && result.request_id === requestId && result.id && result.late === false,
      "write_unconfirmed"
    );
    // Once PATCH has returned a receipt, even a 4xx on the read-back is not a write rejection.
    const updated = await this.execution(policy, item.id).catch(() => {
      throw new AtppError("write_unconfirmed");
    });
    requireMatch(
      updated.history.some((e) => e.id === result.id && e.request_id === requestId && e.action === action && !e.late),
      "write_unconfirmed"
    );
    return updated;
  }
  private async pages<T extends { id: string }>(
    policy: TAtppPolicy,
    path: string,
    order: string,
    check: (row: T, previous: T | undefined) => void,
    filters: TAtppFilters = {},
    head?: number
  ) {
    const params = new URLSearchParams({ pagination: "stable", per_page: "100" });
    const normalized: Record<string, string[]> = {};
    for (const [key, values] of Object.entries(filters)) {
      if (!values.length) continue;
      normalized[key] = Array.from(new Set<string>(values)).toSorted();
      params.set(key, normalized[key].join(","));
    }
    const { label, assignee, ...native } = normalized;
    if (order !== "id") params.set("population", "visible");
    if (order === "-created_at,-id") params.set("lifecycle", "all");
    const ids = new Set<string>(),
      cursors = new Set<string>(),
      rows: T[] = [];
    for (;;) {
      // The next request requires the validated, signed cursor from this response.
      // oxlint-disable-next-line no-await-in-loop
      const page = await this.request<Page<T>>(path + "?" + params.toString());
      const { selection, applied_atpp_filters: echo, results, next_cursor: cursor } = page;
      requireMatch(
        page.pagination === "stable" &&
          page.policy_revision === policy.atpp_contract.policy_revision &&
          (head === undefined || page.head_revision === head) &&
          Array.isArray(results) &&
          page.count === results.length &&
          page.count <= 100 &&
          selection?.order_by === order &&
          selection.per_page === 100 &&
          echo &&
          Object.keys(echo).length === Object.keys(native).length &&
          Object.entries(native).every(([key, value]) => JSON.stringify(echo[key]) === JSON.stringify(value)),
        "scan_incomplete"
      );
      requireMatch(
        selection.population === (order === "id" ? "regular" : "visible") &&
          selection.lifecycle === "all" &&
          selection.external_source === null &&
          JSON.stringify(selection.fields) === "[]" &&
          JSON.stringify(selection.expand) === "[]" &&
          JSON.stringify(selection.label) === JSON.stringify(label) &&
          JSON.stringify(selection.assignee) === JSON.stringify(assignee) &&
          Object.keys(selection).length === 7 + Number(!!label) + Number(!!assignee),
        "scan_incomplete"
      );
      for (const row of results) {
        requireMatch(!!row.id && !ids.has(row.id), "scan_incomplete");
        check(row, rows.at(-1));
        ids.add(row.id);
        rows.push(row);
      }
      if (page.next_page_results === false && cursor === null) return rows;
      if (page.next_page_results !== true || !cursor || !page.count || cursors.has(cursor))
        throw new AtppError("scan_incomplete");
      params.set("cursor", cursor);
      cursors.add(cursor);
    }
  }
  async states(policy: TAtppPolicy) {
    requireMatch(canAtpp(this.validatePolicy(policy), "read"), "unsupported_contract");
    return this.pages<State>(policy, "states/", "id", (state, prev) =>
      requireMatch(
        state.project === this.project && !state.is_triage && state.name && state.group && (!prev || prev.id < state.id)
      )
    );
  }
  async items(policy: TAtppPolicy, filters: TAtppFilters = {}) {
    requireMatch(
      canAtpp(this.validatePolicy(policy), "read") &&
        canAtpp(policy, "stable") &&
        (!Object.keys(filters).length || canAtpp(policy, "filter")),
      "unsupported_contract"
    );
    return this.pages<TAtppItem>(
      policy,
      "work-items/",
      "-created_at,-id",
      (row, prev) => {
        this.validateItem(policy, row);
        if (prev) {
          const before = timestamp(prev.created_at),
            after = timestamp(row.created_at);
          requireMatch(before > after || (before === after && prev.id > row.id), "scan_incomplete");
        }
      },
      filters
    );
  }
  async history(policy: TAtppPolicy, item: TAtppItem) {
    requireMatch(canAtpp(this.validatePolicy(policy), "history"), "unsupported_contract");
    const head = this.validateItem(policy, item).atpp?.revision ?? 0;
    const rows = await this.pages<TAtppEvent>(
      policy,
      this.itemPath(item.id) + "history/",
      "-revision",
      (row, prev) =>
        requireMatch(
          row.issue === item.id &&
            !!row.created_at &&
            !!row.actor &&
            row.revision === (prev ? prev.revision - 1 : head),
          "scan_incomplete"
        ),
      {},
      head
    );
    requireMatch(rows.length === head, "scan_incomplete");
    const current = await this.detail(policy, item.id, true, head);
    requireMatch(
      (current.atpp?.revision ?? 0) === head && current.atpp?.status === item.atpp?.status,
      "scan_incomplete"
    );
    return rows;
  }
  async create(policy: TAtppPolicy, name: string, state: string, input: TAtppInputs) {
    const latest = await this.authorize(policy, "create");
    requireMatch(input.kind !== "idea" || canAtpp(latest, "idea"), "unsupported_contract");
    const item = this.validateItem(
      policy,
      await this.request<TAtppItem>("work-items/", "POST", {
        name,
        state,
        if_policy_revision: policy.atpp_contract.policy_revision,
        atpp: atppInputs(input),
      })
    );
    requireMatch(item.atpp?.revision === 1 && item.state === state, "write_unconfirmed");
    return item;
  }
  async regrade(policy: TAtppPolicy, item: TAtppItem, input: TAtppInputs, reason: string, confirm: boolean) {
    this.validateItem(policy, item);
    requireMatch(!item.atpp || item.atpp.rules_version === policy.atpp_contract.rules_version, "unsupported_contract");
    const latest = await this.authorize(policy, "regrade");
    requireMatch(input.kind !== "idea" || canAtpp(latest, "idea"), "unsupported_contract");
    requireMatch(confirm === (item.atpp?.status === "review_required"), "review_required");
    const revision = item.atpp?.revision ?? 0;
    const atpp = {
      ...atppInputs(input, item.atpp),
      revision,
      change_reason: reason,
      ...(confirm ? { confirm_review: true } : {}),
    };
    const result = this.validateItem(
      policy,
      await this.request<TAtppItem>(this.itemPath(item.id), "PATCH", {
        atpp,
        if_policy_revision: item.policy_revision,
      }),
      item.id
    );
    requireMatch(
      result.atpp &&
        result.atpp.status !== "review_required" &&
        (result.atpp.revision === revision + 1 || (!confirm && result.atpp.revision === revision)),
      "write_unconfirmed"
    );
    return result;
  }
  async transition(id: string, from: string, revision: number, policyRevision: number, state: string) {
    const policy = await this.policy(policyRevision);
    if (policy.atpp_contract.policy_revision !== policyRevision) throw new AtppError("policy_conflict", 409);
    requireMatch(canAtpp(policy, "state_cas") && positive(revision) && from && state, "unsupported_contract");
    const result = this.validateItem(
      policy,
      await this.request<TAtppItem>(this.itemPath(id), "PATCH", {
        if_policy_revision: policyRevision,
        if_state: from,
        if_state_revision: revision,
        state,
      }),
      id
    );
    requireMatch(
      result.state === state && result.state_revision === revision + Number(from !== state),
      "write_unconfirmed"
    );
    return result;
  }
}
