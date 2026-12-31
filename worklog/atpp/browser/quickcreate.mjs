/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture }) => {
  const boarding = page.getByText("Boarding blocks main route").first();
  await boarding.waitFor();
  await page.mouse.click(1096, 64);
  await page.getByText("Drop here to delete the work item.").first().waitFor({ state: "attached", timeout: 6000 });
  await page
    .getByRole("button", { name: /^Display/ })
    .first()
    .click();
  const group = page.getByText("Group by", { exact: true }).first();
  await group.waitFor();
  await group.hover();
  await page.getByText("Priority", { exact: true }).nth(1).waitFor({ timeout: 2500 });
  await page.getByText("Priority", { exact: true }).nth(1).click();
  await page.mouse.click(567, 95);
  await page
    .getByText(/^Urgent$/)
    .first()
    .waitFor({ timeout: 4800 });
  await boarding.waitFor();
  await page.getByText("Group by", { exact: true }).first().waitFor({ state: "hidden" });
  const src = await boarding.boundingBox();
  assert(src);
  console.log("source", src);
  const label = "Unclassified gate";
  assert.equal(await page.getByText(label, { exact: true }).count(), 0);
  await page.mouse.click(351, 226);
  const input = page.getByPlaceholder("Work item title");
  await input.fill(label);
  const resp = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().includes("/issues/") && r.request().postData()?.includes(label),
    { timeout: 7000 }
  );
  await input.press("Enter");
  const r = await resp;
  const body = await r.json();
  console.log("created", r.status(), body.id, body.priority, body.atpp);
  assert.equal(r.status(), 201);
  assert.equal(body.atpp, null);
  assert.equal(body.priority, "none");
  await page.reload();
  await page.getByText(label, { exact: true }).first().waitFor();
  await page.getByRole("button", { name: "Unclassified", exact: true }).first().waitFor();
  await capture("quick-done");
  console.log("PASS quick from Urgent unclassified");
};
