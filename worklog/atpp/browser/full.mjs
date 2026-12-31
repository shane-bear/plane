/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture, traces }) => {
  const title = page.getByText("Boarding blocks main route", { exact: true }).first();
  await title.waitFor();
  await title.click();
  const d = page.getByRole("dialog", { name: "ATPP" });
  await page.getByText("RIDE-1", { exact: true }).last().waitFor();
  await page
    .getByRole("button", { name: /^ATPP-02/ })
    .nth(1)
    .waitFor({ timeout: 6000 });
  await capture("peek");
  await page.mouse.click(842, 67);
  await page.getByText("Properties", { exact: true }).last().waitFor();
  await capture("full");
  await page.keyboard.press("p");
  await d.getByText("Assessment history (2)").waitFor({ timeout: 4000 });
  await capture("shortcut");
  await page.keyboard.press("Escape");
  assert(!traces.some(([p, m]) => p.includes("/atpp/v1/") && m !== "GET"));
  console.log("PASS shortcut opens native editor");
};
