/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export default async ({ page, base, capture }) => {
  page.on("response", (r) => {
    const url = new URL(r.url());
    if (url.pathname.includes("issues/") || url.pathname.includes("work-items/"))
      console.log("feed", url.pathname, r.status(), r.headers()["plane-read"]);
  });
  await page.goto(base + "/sandbox/workspace-views/all-issues/");
  await page.getByText("Boarding blocks main route", { exact: true }).first().waitFor({ timeout: 9400 });
  await capture("mixed");
  /* eslint-disable no-await-in-loop -- Replay recorded browser interactions in order. */
  for (const text of ["Reef render", "Control probe", "ATPP-02", "ATPP-04"])
    await page.getByText(text, { exact: false }).first().waitFor({ timeout: 2200 });
  const d = page.getByRole("dialog", { name: "ATPP" });
  await page
    .getByRole("button", { name: /ATPP-04/ })
    .first()
    .press("Enter");
  await d
    .getByText(/REEF-1/)
    .first()
    .waitFor({ timeout: 3500 });
  await capture("mixed-detail");
  console.log("PASS mixed ATPP/Standard");
};
