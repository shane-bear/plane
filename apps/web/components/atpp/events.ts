/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type TAtppTarget = {
  workspaceSlug: string;
  projectId: string;
  issueId?: string;
  minimum?: number;
  stateRevision?: number;
  policyRevision?: number;
  stateError?: "conflict" | "unconfirmed";
  requestedState?: string;
};
export const ATPP_OPEN = "plane:atpp:open";
export const ATPP_CHANGED = "plane:atpp:changed";
export function openAtpp(target: TAtppTarget) {
  window.dispatchEvent(new CustomEvent(ATPP_OPEN, { detail: target }));
}
