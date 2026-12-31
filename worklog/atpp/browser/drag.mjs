/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture, traces }) => {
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
  const d = page.getByRole("dialog", { name: "ATPP" });
  const src = await boarding.boundingBox();
  assert(src);
  console.log("source", src);
  await page.mouse.move(src.x + 76, src.y + 8);
  await page.mouse.down();
  await page.mouse.move(src.x + 50, src.y + 12, { steps: 9 });
  await page.mouse.move(493, 328, { steps: 26 });
  await page.mouse.move(460, 332, { steps: 8 });
  await page.mouse.up();
  await d.getByText("Assessment history (2)").waitFor({ timeout: 6200 });
  await capture("drag-editor");
  await page.keyboard.press("Escape");
  await d.waitFor({ state: "hidden" });
  assert(Math.abs((await boarding.boundingBox()).x - src.x) < 5);
  assert(!traces.some(([p, m]) => p.includes("/atpp/v1/") && m !== "GET"));
  console.log("PASS priority drag opens editor, cancel snaps back");
};
