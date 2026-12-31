/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export default async ({ page, capture, first, id }) => {
  const mode = process.env.MODE ?? "atpp";
  const p = id.endsWith("1") ? "Explore" : "Build";
  const section = page.locator("section").filter({ hasText: "Standard hides grades" }).last();
  await section.locator("select").first().selectOption(mode);
  await section.locator("select").nth(1).selectOption(p);
  await section.getByLabel("Phase source").fill("policy:07");
  await section.getByLabel("Decision reference").fill("owner:pilot");
  await section.getByLabel("Idea").setChecked(id.endsWith("1"));
  await section.getByText("Save changes").press("Enter");
  await section.getByText(/success/i).waitFor({ timeout: 8500 });
  await page.reload();
  await first(new RegExp("Priority · " + (mode === "atpp" ? "ATPP" : "Standard") + " · " + p)).waitFor();
  await section.scrollIntoViewIfNeeded();
  await capture(mode + "-policy-" + p);
};
