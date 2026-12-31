/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useState } from "react";
import { runInAction } from "mobx";
import { observer } from "mobx-react";
import { API_BASE_URL } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { AtppClient, AtppError, canAtpp } from "@plane/services";
import type { TAtppPhase, TAtppPolicy, TAtppPolicyEdit } from "@plane/types";
import { useProject } from "@/hooks/store/use-project";
import { useUser } from "@/hooks/store/user";
import { action, atppName, control, phases } from "./common";

export const AtppSettings = observer(function AtppSettings({
  workspaceSlug,
  projectId,
}: {
  workspaceSlug: string;
  projectId: string;
}) {
  const { data: user } = useUser();
  return (
    user && (
      <Settings
        key={[workspaceSlug, projectId, user.id].join(":")}
        workspaceSlug={workspaceSlug}
        projectId={projectId}
      />
    )
  );
});
function Settings({ workspaceSlug, projectId }: { workspaceSlug: string; projectId: string }) {
  const { t } = useTranslation();
  const { getProjectById } = useProject();
  const [policy, setPolicy] = useState<TAtppPolicy>();
  const [draft, setDraft] = useState<TAtppPolicyEdit>();
  const [status, setStatus] = useState<"saving" | "conflict" | "unsupported" | "error" | "success" | "unconfirmed">();
  const [client] = useState(() => new AtppClient(API_BASE_URL, workspaceSlug, projectId));
  const accept = useCallback(
    (value: TAtppPolicy) => {
      const { priority_mode, atpp_contract, atpp_ideas } = value;
      setPolicy(value);
      setDraft({
        priority_mode,
        development_phase: atpp_contract.development_phase,
        phase_ref: atpp_contract.phase_ref,
        atpp_ideas,
        decision_ref: "",
      });
      const project = getProjectById(projectId);
      if (project) runInAction(() => Object.assign(project, { priority_mode, atpp_contract }));
    },
    [getProjectById, projectId]
  );
  useEffect(() => {
    let active = true;
    async function loadPolicy() {
      try {
        const value = await client.policy();
        if (active) accept(value);
      } catch {
        if (active) setStatus("unsupported");
      }
    }
    void loadPolicy();
    return () => {
      active = false;
    };
  }, [client, accept]);
  if (!policy || !draft) return <p role="status">{status ? t("atpp.unsupported") : t("loading")}</p>;
  const current = policy.atpp_contract;
  const edit = (next: Partial<TAtppPolicyEdit>) => {
    setDraft({ ...draft, ...next });
    if (status === "success") setStatus(undefined);
  };
  const save = async () => {
    setStatus("saving");
    try {
      accept(await client.updatePolicy(policy, draft));
      setStatus("success");
    } catch (error) {
      if (error instanceof AtppError && error.status === 409) {
        setStatus("conflict");
        try {
          setPolicy(await client.policy(current.policy_revision));
        } catch {
          setStatus("unconfirmed");
        }
      } else setStatus(error instanceof AtppError && error.status && error.status < 500 ? "error" : "unconfirmed");
    }
  };
  return (
    <section className="my-6 space-y-3 border-t border-subtle pt-5 text-body-sm-regular">
      <h3 className="text-heading-sm-semibold">
        {t("common.priority")} · {policy.priority_mode === "atpp" ? atppName : t("atpp.standard")} ·{" "}
        {current.development_phase ?? t("atpp.unfiltered")} · {current.phase_ref} · {t("version")}{" "}
        {current.policy_revision}
      </h3>
      <p>{t("atpp.switch_mode")}</p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <fieldset
          disabled={!canAtpp(policy, "policy") || status === "saving" || status === "unconfirmed"}
          className="grid gap-3 sm:grid-cols-2"
        >
          <label className="grid gap-1">
            {t("common.priority")}
            <select
              className={control}
              value={draft.priority_mode}
              onChange={(e) => edit({ priority_mode: e.target.value === "atpp" ? "atpp" : "standard" })}
            >
              <option value="standard">{t("atpp.standard")}</option>
              <option value="atpp">{atppName}</option>
            </select>
          </label>
          <label className="grid gap-1">
            {t("atpp.phase")}
            <select
              className={control}
              value={draft.development_phase ?? ""}
              onChange={(e) => edit({ development_phase: (e.target.value as TAtppPhase) || null })}
            >
              <option value="">{t("atpp.unfiltered")}</option>
              {phases.map((phase) => (
                <option key={phase}>{phase}</option>
              ))}
            </select>
          </label>
          <label className="grid gap-1">
            {t("atpp.source")}
            <input
              required
              className={control}
              value={draft.phase_ref}
              onChange={(e) => edit({ phase_ref: e.target.value })}
            />
          </label>
          <label className="grid gap-1">
            {t("atpp.decision_ref")}
            <input
              required
              className={control}
              value={draft.decision_ref}
              onChange={(e) => edit({ decision_ref: e.target.value })}
            />
          </label>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={!!draft.atpp_ideas}
              onChange={(e) => edit({ atpp_ideas: e.target.checked })}
            />
            {t("atpp.idea")}
          </label>
          {canAtpp(policy, "policy") && (
            <button
              type="submit"
              className={action}
              disabled={!draft.decision_ref.trim() || !draft.phase_ref.trim() || status === "conflict"}
            >
              {t("save_changes")}
            </button>
          )}
          {status === "conflict" && (
            <div role="alert" className="col-span-full">
              {t("atpp.conflict")}{" "}
              <button type="button" className={action} onClick={() => setStatus(undefined)}>
                {t("confirm")} · {current.policy_revision}
              </button>
            </div>
          )}
          {status && status !== "conflict" && (
            <p role="status">
              {status === "success"
                ? t("success")
                : status === "saving"
                  ? t("loading")
                  : status === "unconfirmed"
                    ? t("atpp.unconfirmed")
                    : t("something_went_wrong")}
            </p>
          )}
        </fieldset>
      </form>
    </section>
  );
}
