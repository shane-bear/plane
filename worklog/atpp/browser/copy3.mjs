/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture }) => {
  const title = page.getByText("Boarding blocks main route", { exact: true }).first();
  await title.waitFor();
  await title.click({ button: "right" });
  await page
    .getByText(/Make a copy/)
    .first()
    .waitFor({ timeout: 3000 });
  await capture("copymenu");
  await page
    .getByText(/Make a copy/)
    .first()
    .click();
  const save = page.getByRole("button", { name: "Save", exact: true });
  await save.waitFor();
  await capture("copyform");
  const resp = page.waitForResponse(
    (r) =>
      r.request().method() === "POST" && r.url().includes("/issues/") && r.request().postData()?.includes("(copy)"),
    { timeout: 7000 }
  );
  await save.click();
  const r = await resp;
  const body = await r.json();
  console.log("created", r.status(), body.id, body.priority, body.atpp);
  assert.equal(r.status(), 201);
  assert(!("atpp" in r.request().postDataJSON()));
  assert.equal(body.atpp, null);
  assert.equal(body.priority, "none");
  assert(!body.external_source && !body.external_id);
  await page.getByText("Boarding blocks main route (copy)", { exact: true }).first().waitFor();
  await capture("copy-result");
  console.log("PASS unclassified duplicate");
};
