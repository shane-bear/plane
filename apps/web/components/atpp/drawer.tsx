/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { observer } from "mobx-react";
import { useLocation, useParams } from "react-router";
import { API_BASE_URL } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { AtppClient, AtppError, canAtpp, executionFailure } from "@plane/services";
import type { ExecutionFailure } from "@plane/services";
import type { TAtppEvent, TAtppInputs, TAtppItem, TAtppPolicy } from "@plane/types";
import { useUser } from "@/hooks/store/user";
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
import { action, atppName } from "./common";
import { ExecutionPanel } from "./execution";
import { AssessmentFacts, AssessmentForm } from "./assessment-form";
import { ATPP_CHANGED, ATPP_OPEN } from "./events";
import type { TAtppTarget } from "./events";

export const AtppDrawerHost = observer(function AtppDrawerHost() {
  const { data: user } = useUser();
  const { workspaceSlug } = useParams();
  const { pathname } = useLocation();
  if (!workspaceSlug || !user) return null;
  return <Host key={JSON.stringify([user.id, pathname])} workspaceSlug={workspaceSlug} />;
});
function Host({ workspaceSlug }: { workspaceSlug: string }) {
  const [target, setTarget] = useState<TAtppTarget>();
  useEffect(() => {
    const open = (e: Event) => {
      const detail = (e as CustomEvent<TAtppTarget>).detail;
      if (detail.workspaceSlug === workspaceSlug) setTarget((prev) => prev ?? detail);
    };
    window.addEventListener(ATPP_OPEN, open);
    return () => window.removeEventListener(ATPP_OPEN, open);
  }, [workspaceSlug]);
  return target && <Drawer target={target} close={() => setTarget(undefined)} />;
}
type Snapshot = {
  policy: TAtppPolicy;
  item?: TAtppItem;
  states: Awaited<ReturnType<AtppClient["states"]>>;
  history?: TAtppEvent[];
  historyFailed?: boolean;
  execution?: Awaited<ReturnType<AtppClient["execution"]>>;
};
async function load(client: AtppClient, target: TAtppTarget): Promise<Snapshot> {
  const policy = await client.policy(target.policyRevision);
  if (!canAtpp(policy, "read")) throw new AtppError("unsupported_contract");
  if (!target.issueId) return { policy, states: await client.states(policy) };
  if (policy.execution_states && canAtpp(policy, "history")) {
    const execution = await client.execution(policy, target.issueId, target.minimum, target.stateRevision);
    return { policy, item: execution.item, states: [], execution };
  }
  const item = await client.detail(policy, target.issueId, true, target.minimum, target.stateRevision);
  const snapshot: Snapshot = { item, policy, states: [] };
  if (canAtpp(policy, "history")) {
    try {
      snapshot.history = await client.history(policy, item);
    } catch {
      snapshot.historyFailed = true;
    }
  }
  return snapshot;
}
function Drawer({ target, close }: { target: TAtppTarget; close: () => void }) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  const { rootIssueStore } = useIssueDetail();
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [status, setStatus] = useState<
    "saving" | "conflict" | "error" | "unsupported" | "unconfirmed" | "success" | "loading"
  >("loading");
  const [failure, setFailure] = useState<ExecutionFailure>();
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [controller] = useState(() => new AbortController());
  const [client] = useState(
    () => new AtppClient(API_BASE_URL, target.workspaceSlug, target.projectId, controller.signal)
  );
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  useEffect(() => {
    const initial = new AbortController();
    async function readSnapshot() {
      try {
        const value = await load(
          new AtppClient(API_BASE_URL, target.workspaceSlug, target.projectId, initial.signal),
          target
        );
        if (!initial.signal.aborted) {
          setSnapshot(value);
          setStatus("success");
        }
      } catch {
        if (!initial.signal.aborted) setStatus("unsupported");
      }
    }
    void readSnapshot();
    return () => initial.abort();
  }, [target]);
  const { policy, item, history, historyFailed, states = [] } = snapshot ?? {};
  const [saved, setSaved] = useState(false);
  const [showHistory, setShowHistory] = useState<boolean>();
  const refreshExecution = async () => {
    if (!failure || !snapshot?.execution || status === "loading" || status === "saving") return;
    setStatus("loading");
    setRefreshFailed(false);
    try {
      const fresh = await load(client, {
        ...target,
        issueId: snapshot.execution.item.id,
        minimum: snapshot.execution.item.atpp?.revision,
        stateRevision: snapshot.execution.item.state_revision,
        policyRevision: snapshot.policy.atpp_contract.policy_revision,
      });
      if (!fresh.execution) throw new AtppError("unsupported_contract");
      setSnapshot(fresh);
      // A fresh overview permits a new manual decision, not an automatic retry or proof of the last write.
      if (failure.status === "error") setFailure(undefined);
      setStatus("success");
    } catch {
      setRefreshFailed(true);
      setStatus(failure.status);
    }
  };
  const save = async (input: TAtppInputs, reason: string, confirm: boolean, name: string, state: string) => {
    if (!policy || status === "saving") return;
    setFailure(undefined);
    setRefreshFailed(false);
    setStatus("saving");
    try {
      const result = item
        ? await client.regrade(policy, item, input, reason, confirm)
        : await client.create(policy, name, state, input);
      const stored = rootIssueStore.issues.getIssueById(result.id);
      if (
        stored &&
        stored.project_id === target.projectId &&
        (stored.policy_revision ?? 0) <= result.policy_revision &&
        result.atpp &&
        (stored.atpp?.revision ?? 0) <= result.atpp.revision
      ) {
        // The shared map backs copy and draft forms. Keep private evidence and references in this drawer only.
        const {
          kind,
          subtype,
          severity,
          probability,
          task_anchor,
          direct_requirement,
          has_decision,
          code,
          status: gradeStatus,
          scope,
          rules_version,
          revision,
        } = result.atpp;
        const patch = {
          atpp: {
            kind,
            subtype,
            severity,
            probability,
            task_anchor,
            direct_requirement,
            has_decision,
            code,
            status: gradeStatus,
            scope,
            rules_version,
            revision,
          },
          priority: result.priority,
          policy_revision: result.policy_revision,
        };
        rootIssueStore.projectIssues.updateIssueList({ ...stored, ...patch }, stored);
        rootIssueStore.issues.updateIssue(result.id, patch);
      }
      window.dispatchEvent(new CustomEvent(ATPP_CHANGED, { detail: target }));
      setSaved(true);
      setSnapshot({ policy, item: result, states: [] });
      setSnapshot(
        await load(client, {
          ...target,
          issueId: result.id,
          minimum: result.atpp?.revision,
          stateRevision: result.state_revision,
        })
      );
      setStatus("success");
    } catch (error) {
      if (error instanceof AtppError && error.status === 409) {
        try {
          setSnapshot(await load(client, target));
          setStatus("conflict");
        } catch {
          setStatus("unsupported");
        }
      } else setStatus(error instanceof AtppError && error.status && error.status < 500 ? "error" : "unconfirmed");
    }
  };
  const regular = !item || (!item.is_draft && !item.archived_at && item.state_group !== "triage");
  const disputed = item?.atpp?.status === "review_required";
  const editable =
    policy &&
    regular &&
    canAtpp(policy, item ? "regrade" : "create") &&
    (!item?.atpp || item.atpp.rules_version === policy.atpp_contract.rules_version);
  const blocked =
    status === "loading" ||
    status === "conflict" ||
    status === "unconfirmed" ||
    status === "unsupported" ||
    status === "saving" ||
    (disputed && (!history || !item?.band_history?.length));
  const dismiss = () => {
    if (status !== "saving") {
      controller.abort();
      close();
    }
  };
  return (
    <dialog
      ref={dialog}
      aria-label={atppName}
      onCancel={(e) => {
        e.preventDefault();
        dismiss();
      }}
      className="shadow-xl fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-dvh w-full max-w-2xl overflow-y-auto bg-surface-1 text-body-sm-regular text-primary backdrop:bg-black/30"
    >
      <header className="sticky top-0 z-10 flex items-center justify-between border-b border-subtle bg-surface-1 p-4">
        <strong>
          {atppName} · {policy?.identifier}
          {item && "-" + item.sequence_id}
        </strong>
        <button type="button" className={action} disabled={status === "saving"} onClick={dismiss}>
          {t("close")}
        </button>
      </header>
      <div className="grid gap-4 p-5">
        {target.stateError && (
          <p role="alert">
            {t(`atpp.${target.stateError}`)} · {t("common.state")} {item?.state} → {target.requestedState}
          </p>
        )}
        {policy && (
          <p>
            {policy.atpp_contract.development_phase ?? t("atpp.unfiltered")} · {policy.atpp_contract.phase_ref} ·{" "}
            {policy.atpp_contract.rules_version} · {t("version")} {policy.atpp_contract.policy_revision}
          </p>
        )}
        {item && (
          <section className="grid gap-2 rounded-lg border border-subtle p-3">
            <h2 className="text-body-lg-medium break-words">{item.name}</h2>
            {item.legacy_title_conflict && <p role="alert">{t("atpp.title_conflict")}</p>}
            <AssessmentFacts grade={item.atpp} />
            <p>
              {t("common.state")} · {item.state_group} · {t("version")} {item.state_revision}
            </p>
            {item.band_history?.map((edit) => (
              <p key={edit.id}>
                {new Date(edit.created_at).toLocaleString()} · {edit.actor} · {edit.before} → {edit.after}
              </p>
            ))}
          </section>
        )}
        {failure && snapshot?.execution && (
          <div className="grid gap-2" role="alert">
            {failure.status === "error" ? (
              <code>{failure.code}</code>
            ) : (
              <p>
                {t("atpp.history")} · <code>{failure.requestId}</code>
              </p>
            )}
            {refreshFailed && <p>{t("atpp.unsupported")}</p>}
            <button
              type="button"
              className={action}
              disabled={status === "loading" || status === "saving"}
              onClick={refreshExecution}
            >
              {t("refresh_status")}
            </button>
          </div>
        )}
        {policy && snapshot?.execution && (
          <ExecutionPanel
            key={snapshot.execution.guard.basis_revision}
            client={client}
            policy={policy}
            snapshot={snapshot.execution}
            disabled={blocked}
            onBusy={() => {
              setFailure(undefined);
              setRefreshFailed(false);
              setStatus("saving");
            }}
            onError={(error, requestId) => {
              const result = executionFailure(error, requestId);
              setFailure(result);
              setStatus(result.status);
            }}
            onUpdate={(execution) => {
              setSnapshot({ policy, execution, item: execution.item, states: [] });
              setStatus("success");
            }}
          />
        )}
        {historyFailed && (
          <p role="alert">
            {t("atpp.history")} · {t("atpp.unsupported")}
          </p>
        )}
        {history && (
          <section>
            <button
              type="button"
              className={action}
              aria-expanded={showHistory ?? disputed}
              onClick={() => setShowHistory(!(showHistory ?? disputed))}
            >
              {t("atpp.history")} ({history.length})
            </button>
            {(showHistory ?? disputed) &&
              history.map((event) => (
                <article key={event.id} className="my-2 space-y-2 rounded-md border border-subtle p-3 break-words">
                  <p>
                    {t("version")} {event.revision} · {new Date(event.created_at).toLocaleString()} · {event.actor}
                  </p>
                  <p>
                    {event.policy.development_phase ?? t("atpp.unfiltered")} · {event.policy.phase_ref} · {event.reason}
                  </p>
                  <AssessmentFacts grade={event.before} />→<AssessmentFacts grade={event.after} />
                </article>
              ))}
          </section>
        )}
        {status !== "success" && (
          <div role="alert" className="sticky top-16 z-10 border border-strong bg-surface-1 p-3">
            {status === "loading" || status === "saving"
              ? t("loading")
              : status === "error"
                ? t("something_went_wrong")
                : t(`atpp.${status}`)}
            {status === "conflict" && (
              <button type="button" className={action} onClick={() => setStatus("success")}>
                {t("confirm")} · {t("version")} {item?.atpp?.revision ?? policy?.atpp_contract.policy_revision}
              </button>
            )}
          </div>
        )}
        {saved && status === "success" && <p role="status">{t("success")}</p>}
        {policy && !saved && (editable || status === "conflict" || status === "unsupported") && (
          <AssessmentForm policy={policy} item={item} states={states} disabled={blocked || !editable} onSave={save} />
        )}
      </div>
    </dialog>
  );
}
