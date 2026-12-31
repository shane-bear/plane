/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";

// Run in a new synthetic session before visiting any project list.
export default async ({ page, base, id, capture }) => {
  const response = page.waitForResponse((r) => r.request().method() === "GET" && r.url().endsWith("/issue-relation/"));
  await page.goto(base + "/sandbox/browse/RIDE-1/", { waitUntil: "domcontentloaded" });
  const listing = await response;
  assert.equal(listing.status(), 200);
  assert.equal(listing.request().headers()["plane-read"], "atpp-v1-primary");
  assert.equal(listing.headers()["plane-read"], "atpp-v1-primary");
  const { relates_to: cards } = await listing.json();
  assert.equal(cards.length, 2);
  const native = cards.find((card) => card.name === "Cold native target");
  const standard = cards.find((card) => card.name === "Cold standard target");
  assert.equal(native.atpp.code, "ATPP-04");
  assert(native.policy_revision > 0 && native.state_revision === 1);
  assert(standard.policy_revision > 0 && standard.state_revision === 1 && !Object.hasOwn(standard, "atpp"));
  const row = page.getByText(native.name, { exact: true }).first();
  const relations = page.getByText("Relations", { exact: true }).first();
  await relations.waitFor();
  if (!(await row.isVisible())) await relations.click();
  await row.waitFor();
  await page.getByText(standard.name, { exact: true }).first().waitFor();
  const badge = page.getByRole("button", { name: /ATPP-04.*S1\/P2/ }).first();
  await badge.waitFor();
  await capture("cold-relations");
  await badge.press("Enter");
  const dialog = page.getByRole("dialog", { name: "ATPP" });
  await dialog
    .getByText(/REEF-1/)
    .first()
    .waitFor();
  await dialog.getByText(native.name, { exact: true }).waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  console.log("PASS primary cold relation and cross-project drawer");

  await page.goto(`${base}/sandbox/projects/${id}/issues/`, { waitUntil: "domcontentloaded" });
  await page
    .getByRole("button", { name: /ATPP · Views/ })
    .first()
    .press("Enter");
  const admitted = page.getByRole("heading", { name: /Admitted · 1/ });
  await admitted.waitFor();
  const current = page.getByRole("button", { name: /Current sample.*ATPP-02/ });
  await current.waitFor();
  const historical = page.getByRole("button", { name: /Historical sample.*ATPP-1.0/ });
  await historical.waitFor();
  assert.equal(await admitted.locator("..").getByText("Historical sample").count(), 0);
  await historical.scrollIntoViewIfNeeded();
  await capture("mixed-rules");
  await historical.press("Enter");
  await dialog
    .getByText(/ATPP-1.0/)
    .first()
    .waitFor();
  assert.equal(await dialog.locator("form, input, textarea").count(), 0);
  await capture("historical-read-only");
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await current.press("Enter");
  await dialog
    .getByLabel(/^Evidence/)
    .first()
    .waitFor();
  console.log("PASS separate historical scale, read-only drawer and editable current item");
};
