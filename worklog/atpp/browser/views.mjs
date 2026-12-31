/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture, base, route, traces }) => {
  const signal = page.getByRole("button", { name: /Signal flickers/ }),
    d = page.getByRole("dialog", { name: "ATPP" });
  const openViews = async () => {
    await page.getByRole("button", { name: /ATPP ·/ }).press("Enter");
    await page.getByRole("heading", { name: /Admitted ·/ }).waitFor();
  };
  await page.reload();
  await openViews();
  assert.match(await signal.innerText(), /ATPP-03/);
  await signal.press("Enter");
  await d.getByText(/Assessment history \(2\)/).press("Enter");
  await d
    .getByText(/run:repeated-signal/)
    .first()
    .waitFor();
  await capture("refresh-03");
  await d.getByLabel(/^Evidence/).fill("discard this");
  await page.keyboard.press("Escape");
  await d.waitFor({ state: "hidden" });
  await signal.press("Enter");
  await d.getByText("Assessment history (2)").waitFor();
  assert.equal(await d.getByLabel(/^Evidence/).inputValue(), "run:repeated-signal");
  await page.keyboard.press("Escape");
  const details = page.locator("details").filter({ hasText: "Filters (" });
  const summary = details.locator("summary");
  await summary.press("Enter");
  await details.locator("select").first().selectOption("ATPP-03");
  await page.getByRole("heading", { name: /Admitted · 1/ }).waitFor();
  await signal.waitFor();
  const name = details.locator("form input").first();
  await name.fill("Signal review");
  await name.press("Enter");
  await details.getByText("Signal review").waitFor();
  await page.reload();
  await openViews();
  await summary.press("Enter");
  await details.getByText("Signal review").press("Enter");
  await page.getByRole("heading", { name: /Admitted · 1/ }).waitFor();
  assert.match(await signal.innerText(), /ATPP-03/);
  await capture("saved-view");
  await page.goto(base + route.replace("000000000001", "000000000002"));
  await openViews();
  await summary.press("Enter");
  assert.equal(await details.getByText("Signal review").count(), 0);
  assert.equal(await signal.count(), 0);
  await page
    .getByText(/REEF · Build/)
    .first()
    .waitFor();
  await capture("second-project");
  assert.equal(traces.filter(([p, m]) => p.includes("/atpp/v1/") && m !== "GET").length, 0);
  console.log("PASS reload + keyless + cancel + keyboard + saved views + switch");
};
