/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import type { TAtppAssessment, TAtppInputs, TAtppItem, TAtppPolicy } from "@plane/types";
import { atppInputs, atppQueue, canAtpp, compareAtppItems, estimateAtpp } from "./assessment";
import { ATPP_READ, AtppClient, checkAtppProjection, executionFailure } from "./client";

it("accepts ordinary legacy cards but requires a primary echo on native grouped cards and project settings", () => {
  const grouped = { results: { high: { results: [{ id: "item", atpp: null }] } } };
  expect(() => checkAtppProjection(grouped, undefined)).toThrow("unsupported_contract");
  expect(() => checkAtppProjection([{ id: "project", priority_mode: "atpp" }], "other")).toThrow(
    "unsupported_contract"
  );
  expect(() => checkAtppProjection(grouped, ATPP_READ)).not.toThrow();
  expect(() => checkAtppProjection([{ id: "legacy", description_json: { atpp: "title" } }], undefined)).not.toThrow();
});

it("requires primary confirmation for cold relation groups, including unclassified targets", () => {
  const relations = { blocking: [{ id: "cold", atpp: null, state_revision: 1, policy_revision: 2 }], duplicate: [] };
  expect(() => checkAtppProjection(relations, undefined)).toThrow("unsupported_contract");
  expect(() => checkAtppProjection(relations, ATPP_READ)).not.toThrow();
});

const project = "10000000-0000-4000-8000-000000000001";
const state = "20000000-0000-4000-8000-000000000001";
const policy: TAtppPolicy = {
  id: project,
  workspace_slug: "sandbox",
  identifier: "RIDE",
  priority_mode: "atpp",
  allowed_actions: ["read", "stable", "filter", "history", "state_cas", "create", "regrade", "policy"],
  atpp_contract: {
    schema: 1,
    rules_version: "ATPP-1.1",
    policy_revision: 3,
    phase_ref: "policy:07",
    development_phase: "Explore",
    capabilities: ["read", "stable", "filter", "history", "state_cas", "create", "regrade", "idea"],
  },
};
const bug: TAtppInputs = {
  kind: "bug",
  severity: "S1",
  probability: "P2",
  direct_requirement: false,
  evidence: "run:A",
  tr: { revision: "build-7", environment: "test", setup: "default", successes: 10, attempts: 10 },
};
const grade: TAtppAssessment = {
  ...bug,
  revision: 2,
  rules_version: "ATPP-1.1",
  code: "ATPP-04",
  status: "rated",
  scope: "OutOfPhase",
};
const item: TAtppItem = {
  id: "30000000-0000-4000-8000-000000000017",
  project,
  state,
  state_group: "backlog",
  state_revision: 5,
  policy_revision: 3,
  sequence_id: 17,
  priority: "high",
  name: "[ATPP-02] Crossing",
  created_at: "2025-11-11T22:22:22.000002+00:00",
  atpp: grade,
  is_draft: false,
  archived_at: null,
  external_id: null,
  external_source: null,
};
const client = new AtppClient("", "sandbox", project);
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Plane-Read": ATPP_READ } });
const page = {
  pagination: "stable",
  count: 1,
  results: [item],
  selection: {
    order_by: "-created_at,-id",
    per_page: 100,
    fields: [],
    expand: [],
    population: "visible",
    lifecycle: "all",
    external_source: null,
  },
  applied_atpp_filters: {},
  policy_revision: 3,
  next_cursor: null,
  next_page_results: false,
};
function route(...responses: Response[]) {
  const fetcher = vi.fn<typeof fetch>();
  for (const response of responses) fetcher.mockResolvedValueOnce(response);
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}
afterEach(() => vi.unstubAllGlobals());

describe("ATPP Web assessment", () => {
  it.each([
    ["S1", "P0", "01"],
    ["S1", "P1", "02"],
    ["S1", "P2", "04"],
    ["S1", "P3", "06"],
    ["S2", "P0", null],
    ["S2", "P1", "03"],
    ["S2", "P2", "05"],
    ["S2", "P3", "08"],
    ["S3", "P0", null],
    ["S3", "P1", "07"],
    ["S3", "P2", "09"],
    ["S3", "P3", "10"],
  ] as const)("estimates %s/%s without using the technical reproduction ratio", (severity, probability, number) => {
    const value = estimateAtpp(
      { ...bug, severity, probability, smoke_block: "QA and project blocked", smoke_ref: "smoke:1" },
      null
    );
    expect(value?.code).toBe(number ? "ATPP-" + number : undefined);
  });
  it("does not admit a crash without evidence or let direct work hide a missing axis", () => {
    expect(estimateAtpp({ ...bug, probability: "P0" }, "Explore")).toBeUndefined();
    expect(estimateAtpp({ ...bug, probability: null, direct_requirement: true }, "Finalize")).toMatchObject({
      scope: "Undecidable",
      code: "ATPP-11",
    });
    expect(estimateAtpp(bug, "Build")).toMatchObject({ scope: "InPhase", code: "ATPP-04" });
    expect(estimateAtpp(bug, "Explore")).toMatchObject({ scope: "OutOfPhase", code: "ATPP-04" });
    expect(estimateAtpp(bug, null)?.scope).toBe("Unfiltered");
  });
  it("preserves an unfamiliar subtype but drops bug data, computed values and obsolete evidence on conversion", () => {
    const task = atppInputs(
      {
        ...bug,
        kind: "task",
        subtype: "level-design",
        rationale: "route",
        task_anchor: "04",
        decision_ref: "record:2",
      },
      grade
    );
    expect(task).toEqual({
      kind: "task",
      task_anchor: "04",
      rationale: "route",
      subtype: "level-design",
      decision_ref: "record:2",
      direct_requirement: false,
      evidence: "run:A",
    });
    expect(atppInputs({ ...bug, probability: "P1" }, { ...grade, needed_evidence: "missing" })).toMatchObject({
      needed_evidence: null,
    });
    expect(atppInputs({ ...bug, kind: "idea", decision_ref: "record:3" }, grade)).toEqual({
      kind: "idea",
      decision_ref: "record:3",
      evidence: "run:A",
    });
  });
  it("sorts admitted work by code then UUID without ranking evidence, unclassified or disputed work", () => {
    const rated = { ...grade, scope: "InPhase" as const };
    const rows: TAtppItem[] = [
      { ...item, id: "0", atpp: null },
      item,
      { ...item, id: "2", atpp: rated },
      { ...item, id: "3", atpp: { ...rated, code: "ATPP-01" } },
      { ...item, id: "1", atpp: rated },
    ];
    expect(rows.toSorted(compareAtppItems).map((row) => row.id)).toEqual(["3", "1", "2", item.id, "0"]);
    expect(atppQueue({ ...grade, kind: "task", scope: "Task" })).toBe("pending");
    expect(atppQueue({ ...grade, kind: "task", scope: "Task", has_decision: true })).toBe("admitted");
    expect(atppQueue({ ...grade, status: "review_required", code: null, scope: null })).toBe("review_required");
  });
});

describe("ATPP session boundary", () => {
  it("does not infer permission from a capability or dispatch with stale policy", async () => {
    expect(canAtpp(policy, "idea")).toBe(false);
    expect(canAtpp({ ...policy, priority_mode: "standard" }, "regrade")).toBe(false);
    const fetcher = route(json({ ...policy, atpp_contract: { ...policy.atpp_contract, policy_revision: 4 } }));
    await expect(client.regrade(policy, item, bug, "updated", false)).rejects.toMatchObject({ status: 409 });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("preserves exact phase references and never submits an unguarded policy change", async () => {
    const edit = {
      priority_mode: "standard" as const,
      phase_ref: "policy:007",
      development_phase: null,
      decision_ref: "decision:1",
    };
    const fetcher = route(
      json(policy),
      json({
        ...policy,
        priority_mode: "standard",
        atpp_contract: {
          ...policy.atpp_contract,
          phase_ref: "policy:007",
          development_phase: null,
          policy_revision: 4,
          capabilities: [],
        },
      })
    );
    await client.updatePolicy(policy, edit);
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({ ...edit, if_policy_revision: 3 });
  });
  it("does not send a band, scope, revision or title-derived code on protected create", async () => {
    const fetcher = route(json(policy), json({ ...item, atpp: { ...grade, revision: 1 } }, 201));
    await client.create(policy, item.name, state, { ...grade, evidence: "run:A" });
    expect(fetcher.mock.calls[1]?.[0]).toBe("/api/workspaces/sandbox/projects/" + project + "/atpp/v1/work-items/");
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      if_policy_revision: 3,
      state,
      name: item.name,
      atpp: bug,
    });
  });
  it("sends both state guards, not the assessment revision, and never retries a stale state change", async () => {
    const fetcher = route(json(policy), json({ code: "state_conflict" }, 409));
    await expect(client.transition(item.id, state, 5, 3, "target")).rejects.toMatchObject({ status: 409 });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      if_policy_revision: 3,
      if_state: state,
      if_state_revision: 5,
      state: "target",
    });
  });
  it("requires explicit review and sends the disputed assessment revision", async () => {
    const disputed: TAtppItem = { ...item, atpp: { ...grade, status: "review_required", scope: null, code: null } };
    const fetcher = route(json(policy), json(policy), json({ ...item, atpp: { ...grade, revision: 3 } }));
    await expect(client.regrade(policy, disputed, bug, "keep", false)).rejects.toThrow("review_required");
    await expect(client.regrade(policy, disputed, bug, "keep", true)).resolves.toMatchObject({ atpp: { revision: 3 } });
    expect(JSON.parse(String(fetcher.mock.calls[2]?.[1]?.body))).toEqual({
      if_policy_revision: 3,
      atpp: { ...bug, change_reason: "keep", revision: 2, confirm_review: true },
    });
  });
  it("rejects missing primary echo, wrong project and missing assessment instead of treating them as unclassified", async () => {
    route(
      new Response(JSON.stringify(policy)),
      json({ ...item, project: "other" }),
      json({ ...item, atpp: undefined })
    );
    await expect(client.policy()).rejects.toThrow("unsupported_contract");
    await expect(client.detail(policy, item.id)).rejects.toThrow("projection_incomplete");
    await expect(client.detail(policy, item.id)).rejects.toThrow("projection_incomplete");
  });
  it("keeps a historical scale readable without ranking it, dropping later pages or allowing regrade", async () => {
    const old: TAtppItem = {
      ...item,
      id: "z",
      atpp: { ...grade, rules_version: "ATPP-1.0", code: "ATPP-01", scope: null },
    };
    const admitted: TAtppItem = { ...item, atpp: { ...grade, scope: "Direct", direct_requirement: true } };
    const fetcher = route(
      json({ ...page, results: [old], next_cursor: "signed", next_page_results: true }),
      json({ ...page, results: [admitted] }),
      json(old)
    );
    const rows = await client.items(policy);
    expect(rows).toEqual([old, admitted]);
    expect(rows.toSorted(compareAtppItems)).toEqual([admitted, old]);
    expect(atppQueue(old.atpp)).toBe("unsupported");
    expect(atppQueue({ ...grade, rules_version: "ATPP-1.0", scope: "InPhase" })).toBe("unsupported");
    expect((await client.detail(policy, old.id)).atpp?.rules_version).toBe("ATPP-1.0");
    await expect(client.regrade(policy, old, bug, "change", false)).rejects.toThrow("unsupported_contract");
    expect(fetcher).toHaveBeenCalledTimes(3);
  });
  it.each([{ rules_version: " " }, { revision: 0 }, { code: undefined }, { scope: undefined }])(
    "rejects malformed historical data %j",
    async (change) => {
      route(json({ ...page, results: [{ ...item, atpp: { ...grade, rules_version: "ATPP-1.0", ...change } }] }));
      await expect(client.items(policy)).rejects.toThrow("projection_incomplete");
    }
  );
  it("retains filters across pages and distinguishes submillisecond creation times", async () => {
    const echo = {
      ...page,
      applied_atpp_filters: { atpp_code: ["ATPP-02", "ATPP-04"] },
      selection: { ...page.selection, label: [state] },
    };
    const next = { ...item, id: "z", created_at: "2025-11-11T22:22:22.000001+00:00" };
    const fetcher = route(
      json({ ...echo, next_cursor: "signed", next_page_results: true }),
      json({ ...echo, results: [next] })
    );
    expect(await client.items(policy, { atpp_code: ["ATPP-04", "ATPP-02", "ATPP-04"], label: [state] })).toEqual([
      item,
      next,
    ]);
    const [path, request] = fetcher.mock.calls[1]!;
    expect(String(path)).toContain("atpp_code=ATPP-02%2CATPP-04");
    expect(String(path)).toContain("cursor=signed");
    expect(request).toMatchObject({
      credentials: "include",
      redirect: "error",
      headers: { "Plane-Read": ATPP_READ },
      cache: "no-store",
    });
  });
  it.each([
    { policy_revision: 2 },
    { count: 2 },
    { next_page_results: true },
    { applied_atpp_filters: { atpp_kind: ["bug"] } },
    { selection: { ...page.selection, population: "regular" } },
  ])("does not publish an incomplete board %j", async (change) => {
    route(json({ ...page, ...change }));
    await expect(client.items(policy)).rejects.toThrow("scan_incomplete");
  });
  it("reads history in revision order and rejects a changed head after the final page", async () => {
    const event = {
      id: "event2",
      issue: item.id,
      revision: 2,
      created_at: item.created_at,
      actor: "member",
      before: grade,
      after: grade,
      policy: policy.atpp_contract,
    };
    const stream = {
      ...page,
      count: 2,
      selection: { ...page.selection, order_by: "-revision" },
      head_revision: 2,
      results: [event, { ...event, id: "event1", revision: 1, before: null }],
    };
    route(json(stream), json(item), json(stream), json({ ...item, atpp: { ...grade, revision: 3 } }));
    await expect(client.history(policy, item)).resolves.toEqual(stream.results);
    await expect(client.history(policy, item)).rejects.toThrow("scan_incomplete");
  });
  it("requires a complete, project-bound state catalog for native create", async () => {
    const record = { id: state, name: "Staging", group: "backlog", project, is_triage: false };
    const catalog = {
      ...page,
      selection: { ...page.selection, population: "regular", order_by: "id" },
      results: [record],
    };
    route(json(catalog), json({ ...catalog, results: [{ ...record, project: "foreign" }] }));
    await expect(client.states(policy)).resolves.toEqual([record]);
    await expect(client.states(policy)).rejects.toThrow("projection_incomplete");
  });
  it("retries lagging reads on the primary, but not an unconfirmed write", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = route(
        json({ ...item, atpp: { ...grade, revision: 1 } }),
        json(item),
        json(policy),
        new Response(JSON.stringify(item))
      );
      const detail = client.detail(policy, item.id, true, 2, 5);
      await vi.advanceTimersByTimeAsync(250);
      await expect(detail).resolves.toEqual(item);
      await expect(client.regrade(policy, item, bug, "reason", false)).rejects.toThrow("write_unconfirmed");
      expect(fetcher.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "GET", "GET", "PATCH"]);
    } finally {
      vi.useRealTimers();
    }
  });
  it("rejects a history gap rather than filling it from activities", async () => {
    route(
      json({
        ...page,
        selection: { ...page.selection, order_by: "-revision" },
        head_revision: 2,
        results: [{ id: "event", issue: item.id, revision: 1, created_at: item.created_at, actor: "member" }],
      })
    );
    await expect(client.history(policy, item)).rejects.toThrow("scan_incomplete");
  });
});

describe("execution overview and write recovery", () => {
  const pilot = { ...policy, execution_states: { Submitted: state } };
  const overview = {
    item,
    guard: { item: item.id, state, policy_revision: 3, basis_revision: 1 },
    fields: { approve: "points" },
    next: { action: "approve", owner: "producer" },
    dispatch: { eligible: false, reasons: [] },
    gap: null,
    state: { id: state, name: "Submitted" },
    complete: true,
    history: [],
    atpp: grade,
    role: "Execution",
    hierarchy: {},
    dependencies: {},
    estimate: null,
    approval: { budget: { rounds_used: 0, max_rounds: 1 } },
    holds: {},
    resolution: null,
    acceptance: {},
  };
  const requestId = "40000000-0000-4000-8000-000000000001";
  const submit = () =>
    client
      .execute(pilot, overview, "approve", { points: 3 }, requestId)
      .catch((error) => executionFailure(error, requestId));

  it("reads a pilot ticket by number in one work-item GET after policy discovery", async () => {
    const fetcher = route(json(pilot), json(overview));
    const result = await client.execution(await client.policy(), "RIDE-17");
    expect(result.item.id).toBe(item.id);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls[1][0]).toContain("work-items/RIDE-17/execution/");
    route(json({ ...overview, role: undefined }));
    await expect(client.execution(pilot, item.id)).rejects.toThrow("projection_incomplete");
  });

  it.each([
    [400, "invalid_input"],
    [403, "not_authorized"],
    [409, "execution_conflict"],
    [409, "budget_exhausted"],
    [409, "on_hold"],
  ] as const)("exposes a definite PATCH rejection: %i %s", async (status, code) => {
    const fetcher = route(json(pilot), json({ code }, status));
    await expect(submit()).resolves.toEqual({ status: "error", code });
    expect(fetcher.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "PATCH"]);
  });

  it.each(["write_unconfirmed", "server", "network", "read-back"] as const)(
    "keeps the request ID after %s and refreshes without resubmitting",
    async (scenario) => {
      const fetcher = route(json(pilot));
      if (scenario === "network") fetcher.mockRejectedValueOnce(new TypeError("offline"));
      else if (scenario === "read-back")
        fetcher
          .mockResolvedValueOnce(json({ item: item.id, request_id: requestId, id: "receipt", late: false }))
          .mockResolvedValueOnce(json({ code: "not_authorized" }, 403));
      else fetcher.mockResolvedValueOnce(json({ code: scenario }, scenario === "server" ? 503 : 409));
      await expect(submit()).resolves.toEqual({ status: "unconfirmed", requestId });
      const fresh = { ...overview, guard: { ...overview.guard, basis_revision: 2 } };
      fetcher.mockResolvedValueOnce(json(pilot)).mockResolvedValueOnce(json(fresh));
      await expect(client.execution(await client.policy(), item.id)).resolves.toEqual(fresh);
      expect(fetcher.mock.calls.map(([, init]) => init?.method)).toEqual([
        "GET",
        "PATCH",
        ...(scenario === "read-back" ? ["GET"] : []),
        "GET",
        "GET",
      ]);
    }
  );
});
