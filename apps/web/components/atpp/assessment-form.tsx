/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { useTranslation } from "@plane/i18n";
import { ATPP_ANCHORS, canAtpp, estimateAtpp } from "@plane/services";
import type { AtppClient } from "@plane/services";
import type { TAtppAssessment, TAtppInputs, TAtppItem, TAtppPolicy, TAtppTR } from "@plane/types";
import { action, control, GradeText } from "./common";

const textKeys = [
  "rationale",
  "evidence",
  "needed_evidence",
  "smoke_block",
  "smoke_ref",
  "requirement_ref",
  "decision_ref",
  "change_reason",
] as const;
const fields = ["revision", "environment", "setup", "successes", "attempts"] as const;
const emptyTR = { revision: "", environment: "", setup: "", successes: 0, attempts: 1 };

export function AssessmentFacts({ grade }: { grade: TAtppAssessment | null }) {
  const { t } = useTranslation();
  const tr = grade?.tr;
  return (
    <div className="space-y-1 break-words">
      <strong>
        <GradeText grade={grade} />
      </strong>
      {grade && (
        <>
          <p>
            {t(`atpp.${grade.kind}`)} · {grade.rules_version} · {t("version")} {grade.revision}
          </p>
          {textKeys.map(
            (key) =>
              grade[key] && (
                <p className="whitespace-pre-wrap" key={key}>
                  <b>{t(`atpp.${key}`)}</b> {grade[key]}
                </p>
              )
          )}
          {tr && (
            <p>
              <b>{t("atpp.tr")}</b>{" "}
              {"untested" in tr
                ? t("atpp.untested")
                : fields.map((key) => [t(`atpp.${key}`), tr[key]].join(": ")).join(" · ")}
            </p>
          )}
        </>
      )}
    </div>
  );
}

type FormProps = {
  policy: TAtppPolicy;
  item?: TAtppItem;
  states: Awaited<ReturnType<AtppClient["states"]>>;
  disabled: boolean;
  onSave: (input: TAtppInputs, reason: string, confirm: boolean, name: string, state: string) => Promise<void>;
};

export function AssessmentForm({ policy, item, states, disabled, onSave }: FormProps) {
  const { t } = useTranslation();
  const previous = item?.atpp;
  const [draft, setDraft] = useState<TAtppInputs>(() => ({
    kind: "bug",
    ...previous,
    evidence: previous?.evidence ?? "",
  }));
  const [name, setName] = useState("");
  const [state, setState] = useState("");
  const [reason, setReason] = useState("");
  const [reviewed, setReviewed] = useState<string>();
  const edit = (patch: Partial<TAtppInputs>) => setDraft({ ...draft, ...patch });
  const disputed = previous?.status === "review_required";
  const reviewKey = `${policy.atpp_contract.policy_revision}:${previous?.revision}`;
  const confirmed = disputed && reviewed === reviewKey;
  const conversion = !!previous && previous.kind !== draft.kind;
  const estimate = estimateAtpp(draft, policy.atpp_contract.development_phase);
  const [measurements, setMeasurements] = useState(() => (draft.tr && !("untested" in draft.tr) ? draft.tr : emptyTR));
  const changeTr = (tr: TAtppTR) => {
    if (!("untested" in tr)) setMeasurements(tr);
    edit({ tr });
  };
  const tested = draft.tr && !("untested" in draft.tr);
  const p0 = draft.probability === "P0";
  const missing = !draft.severity || !draft.probability;
  const text = (key: Exclude<(typeof textKeys)[number], "change_reason"> | "subtype", required = true) => (
    <label className="grid gap-1">
      {t(`atpp.${key}`)}
      {required && " *"}
      <textarea
        className={control}
        required={required}
        rows={key === "evidence" || key === "rationale" ? 3 : 1}
        value={draft[key] ?? ""}
        onChange={(e) => edit({ [key]: e.target.value })}
      />
    </label>
  );
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!disabled) void onSave(draft, reason, confirmed, name, state);
      }}
    >
      <fieldset disabled={disabled} className="grid gap-3">
        {!item && (
          <>
            <label className="grid gap-1">
              {t("issue.title.label")}
              <input required className={control} value={name} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="grid gap-1">
              {t("common.state")}
              <select className={control} required value={state} onChange={(e) => setState(e.target.value)}>
                <option value="">—</option>
                {states.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} · {s.group}
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
        <label className="grid gap-1">
          {t("atpp.kind")}
          <select
            className={control}
            value={draft.kind}
            onChange={(e) => edit({ kind: e.target.value as TAtppInputs["kind"], decision_ref: "" })}
          >
            <option value="bug">{t("atpp.bug")}</option>
            <option value="task">{t("atpp.task")}</option>
            {(canAtpp(policy, "idea") || draft.kind === "idea") && (
              <option disabled={!canAtpp(policy, "idea")} value="idea">
                {t("atpp.idea")}
              </option>
            )}
          </select>
        </label>
        {draft.kind === "bug" && (
          <>
            <div className="grid grid-cols-2 gap-2">
              <label className="grid gap-1">
                {t("atpp.severity")}
                <select
                  className={control}
                  value={draft.severity ?? ""}
                  onChange={(e) => edit({ severity: (e.target.value as TAtppInputs["severity"]) || null })}
                >
                  <option value="">—</option>
                  {["S1", "S2", "S3"].map((s) => (
                    <option key={s}>{s}</option>
                  ))}
                </select>
              </label>
              <label className="grid gap-1">
                {t("atpp.probability")}
                <select
                  className={control}
                  value={draft.probability ?? ""}
                  onChange={(e) => edit({ probability: (e.target.value as TAtppInputs["probability"]) || null })}
                >
                  <option value="">—</option>
                  {["P0", "P1", "P2", "P3"].map((p) => (
                    <option key={p} disabled={p === "P0" && draft.severity !== "S1"}>
                      {p}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {missing && text("needed_evidence")}
            {p0 && (
              <>
                {text("smoke_block")}
                {text("smoke_ref")}
              </>
            )}
            <fieldset className="grid gap-2 rounded-md border border-subtle p-3">
              <legend>{t("atpp.tr")}</legend>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="tr"
                  checked={!!draft.tr && "untested" in draft.tr}
                  required
                  onChange={() => changeTr({ untested: true })}
                />
                {t("atpp.untested")}
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="tr" checked={!!tested} required onChange={() => changeTr(measurements)} />
                {t("atpp.tr")}
              </label>
              {tested &&
                fields.map((key) => {
                  const numeric = key === "attempts" || key === "successes";
                  return (
                    <label key={key} className="grid gap-1">
                      {t(`atpp.${key}`)}
                      <input
                        required
                        className={control}
                        type={numeric ? "number" : "text"}
                        min={key === "attempts" ? 1 : 0}
                        max={key === "successes" ? measurements.attempts : undefined}
                        value={Number.isNaN(measurements[key]) ? "" : measurements[key]}
                        onChange={(e) =>
                          changeTr({ ...measurements, [key]: numeric ? e.target.valueAsNumber : e.target.value })
                        }
                      />
                    </label>
                  );
                })}
            </fieldset>
          </>
        )}
        {draft.kind === "task" && (
          <>
            <label className="grid gap-1">
              {t("atpp.anchor")}
              <select
                className={control}
                value={draft.task_anchor ?? ""}
                required
                onChange={(e) => edit({ task_anchor: e.target.value as TAtppInputs["task_anchor"] })}
              >
                <option value="">—</option>
                {ATPP_ANCHORS.map((code) => (
                  <option key={code}>{code}</option>
                ))}
              </select>
            </label>
            {text("subtype", false)}
            {text("rationale")}
          </>
        )}
        {draft.kind !== "idea" && (
          <>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={!!draft.direct_requirement}
                onChange={(e) => edit({ direct_requirement: e.target.checked })}
              />
              {t("atpp.direct")}
            </label>
            {draft.direct_requirement && text("requirement_ref")}
          </>
        )}
        {(draft.kind === "task" || conversion || previous?.decision_ref) && text("decision_ref", conversion)}
        {text("evidence")}
        {item && (
          <label className="grid gap-1">
            {t("atpp.change_reason")} *
            <textarea className={control} required value={reason} onChange={(e) => setReason(e.target.value)} />
          </label>
        )}
        {disputed && (
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              required
              checked={confirmed}
              onChange={(e) => setReviewed(e.target.checked ? reviewKey : undefined)}
            />
            {t("atpp.confirm_review")}
          </label>
        )}
        <div aria-live="polite" className="rounded-md bg-surface-2 p-3">
          <b>{t("atpp.preview")}</b>
          <p>
            {item && (
              <>
                <GradeText grade={item.atpp} /> →{" "}
              </>
            )}
            {estimate ? <GradeText grade={{ ...draft, ...estimate, has_decision: !!draft.decision_ref }} /> : "—"}
          </p>
        </div>
        <button
          className={action}
          type="submit"
          disabled={
            !estimate ||
            !draft.evidence.trim() ||
            (!!item && !reason.trim()) ||
            (draft.kind === "idea" && !canAtpp(policy, "idea"))
          }
        >
          {item ? t("save_changes") : t("issue.add.label")}
        </button>
      </fieldset>
    </form>
  );
}
