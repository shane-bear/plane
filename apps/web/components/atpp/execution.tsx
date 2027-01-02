/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { useTranslation } from "@plane/i18n";
import type { AtppClient, ExecutionOverview } from "@plane/services";
import type { TAtppPolicy } from "@plane/types";
import { action, control } from "./common";

type Props = {
  client: AtppClient;
  policy: TAtppPolicy;
  snapshot: ExecutionOverview;
  disabled: boolean;
  onBusy: () => void;
  onUpdate: (next: ExecutionOverview) => void;
  onError: () => void;
};

const lists = new Set(["authors", "collaborators", "observers"]);
const flags = new Set(["human_required", "playable", "playtest"]);
const numbers = new Set(["points", "max_rounds"]);

// Field names and enum values are the exact pilot protocol, also used in the CLI.
export function ExecutionPanel({ client, policy, snapshot, disabled, onBusy, onUpdate, onError }: Props) {
  const { t } = useTranslation();
  const { approval, dispatch, next, fields } = snapshot;
  const [op, select] = useState(Object.hasOwn(fields, next.action) ? next.action : "");
  const [requestId, setRequestId] = useState("");
  const keys = fields[op]?.split(" ") ?? [];
  return (
    <section className="grid gap-3 rounded-lg border border-subtle p-3">
      <strong>
        {snapshot.state.name} · {approval.budget.rounds_used}/{approval.budget.max_rounds}
      </strong>
      <p className="break-words">
        {t("next")} · {next.action} · {next.owner}
      </p>
      <p>{dispatch.reasons.join(" · ")}</p>
      {!snapshot.complete && (
        <p role="alert">
          {t("atpp.unsupported")} · {snapshot.gap}
        </p>
      )}
      <details>
        <summary>
          {t("atpp.history")} ({snapshot.history.length})
        </summary>
        <pre className="max-h-96 overflow-auto break-all whitespace-pre-wrap">{JSON.stringify(snapshot, null, 2)}</pre>
      </details>
      <form
        className="grid gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!op || disabled) return;
          const values = new FormData(e.currentTarget);
          const data: Record<string, unknown> = {};
          for (const k of keys) {
            const value = String(values.get(k) ?? "").trim();
            data[k] = flags.has(k)
              ? value === "true"
              : numbers.has(k)
                ? Number(value)
                : lists.has(k)
                  ? value
                      .split(",")
                      .map((s) => s.trim())
                      .filter(Boolean)
                  : value;
          }
          const id = crypto.randomUUID();
          setRequestId(id);
          onBusy();
          try {
            onUpdate(await client.execute(policy, snapshot, op, data, id));
          } catch {
            onError();
          }
        }}
      >
        <select
          className={control}
          value={op}
          aria-label={t("next")}
          disabled={disabled}
          onChange={(e) => select(e.target.value)}
        >
          <option value="">—</option>
          {Object.keys(fields).map((key) => (
            <option key={key} value={key}>
              {key}
            </option>
          ))}
        </select>
        {keys.map((k) => (
          <label key={op + ":" + k} className="grid gap-1">
            {k}
            {flags.has(k) || k === "result" ? (
              <select className={control} name={k} disabled={disabled} required defaultValue="">
                <option value="">—</option>
                {(k === "result" ? ["passed", "failed", "incomplete"] : ["true", "false"]).map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            ) : (
              <input
                className={control}
                name={k}
                type={numbers.has(k) ? "number" : "text"}
                disabled={disabled}
                required={!lists.has(k) || k === "authors"}
                defaultValue={k === "candidate" ? snapshot.acceptance.candidate : undefined}
                // i18n-ignore: UUID list syntax; the protocol requires ASCII commas in every locale.
                placeholder={lists.has(k) ? "UUID, UUID" : undefined}
              />
            )}
          </label>
        ))}
        <button className={action} type="submit" disabled={!op || disabled}>
          {t("confirm")} · {op}
        </button>
        {requestId && <code>{requestId}</code>}
      </form>
    </section>
  );
}
