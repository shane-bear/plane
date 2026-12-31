/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export default async ({ page, capture }) => {
  const title = page.getByText("Boarding blocks main route").first();
  await title.waitFor();
  await page.mouse.click(1158, 64);
  await page.getByText("Priority", { exact: true }).first().waitFor({ timeout: 6000 });
  await capture("sheet");
  const d = page.getByRole("dialog", { name: "ATPP" });
  await page
    .getByRole("button", { name: /^ATPP-02/ })
    .first()
    .press("Enter");
  await d.getByText("Assessment history (2)").waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");
  console.log("PASS table keyboard");
};
