/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ATPP_READ } from "@plane/services";
import { AtppDrawerHost } from "./drawer";
import { openAtpp } from "./events";

vi.mock("@plane/i18n", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("@/hooks/store/user", () => ({ useUser: () => ({ data: { id: "actor" } }) }));
vi.mock("@/hooks/store/use-issue-detail", () => ({ useIssueDetail: () => ({}) }));
vi.mock("@/hooks/store/use-project", () => ({ useProject: () => ({}) }));
vi.mock("react-router", () => ({
  useParams: () => ({ workspaceSlug: "sandbox" }),
  useLocation: () => ({ pathname: "/" }),
}));

const actions = ["read", "history", "create"];
const policy = {
  id: "project",
  workspace_slug: "sandbox",
  identifier: "TRN",
  priority_mode: "atpp",
  allowed_actions: actions,
  execution_states: { Open: "open" },
  atpp_contract: {
    schema: 1,
    rules_version: "ATPP-1.1",
    phase_ref: "policy:1",
    development_phase: "Explore",
    policy_revision: 1,
    capabilities: actions,
  },
};
const overview = (revision: number) => ({
  item: {
    id: "item",
    project: policy.id,
    sequence_id: 1,
    name: `Transit ${revision}`,
    policy_revision: 1,
    state: "open",
    state_revision: 1,
    state_group: "unstarted",
    created_at: "2026-01-01T00:00:00Z",
    atpp: null,
    is_draft: false,
    archived_at: null,
    external_source: null,
    external_id: null,
    priority: "none",
  },
  guard: { item: "item", policy_revision: 1, basis_revision: revision, state: "open" },
  state: { id: "open", name: "Open" },
  next: { action: "claim", owner: "pm" },
  fields: { claim: "reason" },
  dispatch: { eligible: true, reasons: [] },
  complete: true,
  atpp: null,
  role: "Execution",
  hierarchy: {},
  dependencies: {},
  estimate: null,
  approval: { budget: { rounds_used: 0, max_rounds: 1 } },
  holds: {},
  resolution: null,
  acceptance: {},
  history: [],
});
const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Plane-Read": ATPP_READ } });

async function submit(response: Response) {
  // jsdom does not implement native dialog methods.
  Object.assign(HTMLDialogElement.prototype, { showModal: vi.fn(), close: vi.fn() });
  const fetcher = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(json(policy))
    .mockResolvedValueOnce(json(overview(1)))
    .mockResolvedValueOnce(json(policy))
    .mockResolvedValueOnce(response);
  vi.stubGlobal("fetch", fetcher);
  render(<AtppDrawerHost />);
  act(() => openAtpp({ workspaceSlug: "sandbox", projectId: policy.id, issueId: "item" }));
  fireEvent.change(await screen.findByLabelText("reason"), { target: { value: "ready" } });
  fireEvent.click(screen.getByText("confirm · claim"));
  await screen.findByText("refresh_status");
  return fetcher;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it.each([
  [400, "invalid_input"],
  [403, "not_authorized"],
  [409, "execution_conflict"],
] as const)("shows the %i rejection and keeps the form editable", async (status, code) => {
  const fetcher = await submit(json({ code }, status));
  expect(screen.getByText(code)).toBeDefined();
  expect(screen.queryByText("atpp.unconfirmed")).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>("reason").disabled).toBe(false);
  expect(screen.getByLabelText<HTMLInputElement>("reason").value).toBe("ready");
  fetcher.mockResolvedValueOnce(json(policy)).mockResolvedValueOnce(json(overview(2)));
  fireEvent.click(screen.getByText("refresh_status"));
  await screen.findByText("Transit 2");
  expect(screen.queryByText(code)).toBeNull();
  expect(fetcher.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "GET", "GET", "PATCH", "GET", "GET"]);
});

it("keeps the request ID during failed and successful read-only refresh, including a panel remount", async () => {
  const fetcher = await submit(json({ code: "unavailable" }, 503));
  const { request_id: id } = JSON.parse(String(fetcher.mock.calls[3][1]?.body));
  expect(screen.getByText(id)).toBeDefined();
  expect(screen.getByLabelText<HTMLInputElement>("reason").disabled).toBe(true);
  fetcher.mockResolvedValueOnce(json(policy)).mockResolvedValueOnce(json({ code: "not_authorized" }, 403));
  fireEvent.click(screen.getByText("refresh_status"));
  await screen.findByText("atpp.unsupported");
  expect(screen.getByText(id)).toBeDefined();
  expect(screen.getByText("atpp.unconfirmed")).toBeDefined();
  expect(screen.getByLabelText<HTMLInputElement>("reason").disabled).toBe(true);
  fetcher.mockResolvedValueOnce(json(policy)).mockResolvedValueOnce(json(overview(2)));
  fireEvent.click(screen.getByText("refresh_status"));
  await waitFor(() => expect(screen.getByText("Transit 2")).toBeDefined());
  expect(screen.getByText(id)).toBeDefined();
  expect(screen.getByLabelText<HTMLInputElement>("reason").disabled).toBe(false);
  expect(fetcher.mock.calls.map(([, init]) => init?.method)).toEqual([
    "GET",
    "GET",
    "GET",
    "PATCH",
    "GET",
    "GET",
    "GET",
    "GET",
  ]);
});
