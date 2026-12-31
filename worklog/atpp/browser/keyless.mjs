/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export default async ({ page, capture }) => {
  const add = page.getByRole("button", { name: /Add work item/i }).last();
  await add.press("Enter");
  const d = page.getByRole("dialog", { name: "ATPP" });
  await d.locator("input:not([type])").first().fill("Signal flickers");
  await d.locator("select").first().selectOption({ label: "Backlog · backlog" });
  /* eslint-disable no-await-in-loop -- Replay recorded browser interactions in order. */
  for (const [k, v] of [
    ["Severity", "S2"],
    ["Exposure", "P2"],
  ])
    await d.locator("label").filter({ hasText: k }).locator("select").selectOption(v);
  await d.getByLabel("Untested").check();
  await d.getByLabel(/^Evidence/).fill("run:signal-one");
  await d
    .getByText(/Add work item/i)
    .last()
    .press("Enter");
  await d.getByText("Assessment history (1)").waitFor({ timeout: 9000 });
  await capture("keyless");
};
