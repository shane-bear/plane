/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture }) => {
  await page.getByText("Boarding blocks main route").first().waitFor();
  await page.getByText("Signal flickers").first().waitFor();
  assert.equal(await page.getByRole("button", { name: /ATPP ·/ }).count(), 0);
  assert.equal(await page.getByText(/ATPP-0/).count(), 0);
  await capture("standard");
  console.log("PASS Standard no badges");
};
