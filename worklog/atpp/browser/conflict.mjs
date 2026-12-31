/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
export default async ({ page, capture, context, traces }) => {
  const second = await context.newPage();
  await second.goto(page.url(), { waitUntil: "domcontentloaded" });
  await second
    .getByRole("button", { name: /ATPP · Views/ })
    .first()
    .press("Enter");
  const dialogs = [];
  /* eslint-disable no-await-in-loop -- Replay recorded browser interactions in order. */
  for (const [p, input] of [
    [page, "run:keep-my-draft"],
    [second, "run:other-editor"],
  ]) {
    await p
      .getByRole("button", { name: /Signal flickers/ })
      .first()
      .press("Enter");
    const d = p.getByRole("dialog", { name: "ATPP" });
    await d.getByText("Assessment history (2)").waitFor({ timeout: 7000 });
    await d.getByLabel(/^Evidence/).fill(input);
    await d.getByLabel(/^Reason for change/).fill("Fresh observation");
    dialogs.push(d);
  }
  const [mine, theirs] = dialogs;
  await theirs.getByText("Save changes").press("Enter");
  await theirs.getByText("Assessment history (3)").waitFor();
  await mine.getByText("Save changes").press("Enter");
  await mine.getByText(/A newer version exists/).waitFor();
  assert.equal(await mine.getByLabel(/^Evidence/).inputValue(), "run:keep-my-draft");
  await mine.getByText("Assessment history (3)").waitFor();
  assert(traces.some(([p, m, s]) => p.includes("/atpp/v1/") && m === "PATCH" && s === 409));
  await capture("conflict");
  console.log("PASS stale rev 2 got 409, retained draft and loaded rev 3");
  await second.close();
};
