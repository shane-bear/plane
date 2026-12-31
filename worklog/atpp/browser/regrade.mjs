/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export default async ({ page, capture }) => {
  const card = page.getByRole("button", { name: /Boarding blocks/ });
  const d = page.getByRole("dialog", { name: "ATPP" });
  console.log("before", await card.innerText());
  await card.press("Enter");
  await d.getByText("Assessment history (1)").waitFor();
  await d.locator("label").filter({ hasText: "Exposure" }).locator("select").selectOption("P1");
  await d.getByLabel(/^Evidence/).fill("run:expanded-sample");
  await d.getByLabel(/^Reason for change/).fill("Common route confirmed");
  await d.getByText("Save changes").scrollIntoViewIfNeeded();
  await capture("web-before");
  await d.getByText("Save changes").press("Enter");
  await d.getByText(/Assessment history \(2\)/).waitFor({ timeout: 8000 });
  await page.reload();
  await page.getByRole("button", { name: /ATPP · Views/ }).press("Enter");
  await card.press("Enter");
  await d.getByText("Assessment history (2)").click();
  await d.getByText("run:expanded-sample", { exact: false }).first().waitFor();
  console.log("after", await card.innerText());
  await capture("web-after");
};
