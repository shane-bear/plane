/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture }) => {
  const card = page.getByRole("button", { name: /Boarding blocks/ });
  console.log(await card.innerText());
  assert.match(await card.innerText(), /ATPP-02/);
  await card.press("Enter");
  const d = page.getByRole("dialog", { name: "ATPP" });
  await d.getByText(/Assessment history \(2\)/).press("Enter");
  await d
    .getByText(/run:expanded-sample/)
    .first()
    .waitFor();
  await capture("restored");
};
