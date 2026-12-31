/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture }) => {
  await page
    .getByRole("button", { name: /ATPP · 视图/ })
    .first()
    .press("Enter");
  await page.getByRole("heading", { name: /已纳入 ·/ }).waitFor();
  const selected = page.getByRole("button", { name: /RIDE-1.*ATPP-02/ }).first();
  await selected.waitFor({ timeout: 3600 });
  assert.match(await selected.innerText(), /阶段内/);
  await capture("zh-queues");
  await selected.press("Enter");
  const d = page.getByRole("dialog", { name: "ATPP" });
  await d.getByText(/历史.*2/).press("Enter");
  await d
    .getByText(/run:expanded-sample/)
    .first()
    .waitFor();
  await capture("zh-detail");
  console.log("PASS zh-CN queue and keyboard history");
};
