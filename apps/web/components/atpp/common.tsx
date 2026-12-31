/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { useParams } from "react-router";
import { useTranslation } from "@plane/i18n";
import { supportsAtpp } from "@plane/services";
import type { TAtppAssessment, TAtppInputs, TIssue } from "@plane/types";
import { useProject } from "@/hooks/store/use-project";
import { openAtpp } from "./events";

export const control =
  "min-w-0 rounded-md border border-subtle bg-surface-1 px-2 py-1.5 text-body-sm-regular text-primary focus-visible:outline-2 focus-visible:outline-accent-strong disabled:opacity-60";
export const action = control + " cursor-pointer hover:bg-surface-2 disabled:cursor-not-allowed";
export const phases = ["Explore", "Build", "Polish", "Finalize"] as const;
export const atppName = "ATPP";
export const scopeKeys = {
  Direct: "atpp.direct",
  Task: "atpp.task",
  InPhase: "atpp.in_phase",
  OutOfPhase: "atpp.deferred",
  Unfiltered: "atpp.unfiltered",
  Undecidable: "atpp.needs_evidence",
} as const;

type Grade = Partial<TAtppInputs> &
  Pick<TAtppAssessment, "code" | "status" | "scope"> & { rules_version?: string; has_decision?: boolean };
export function GradeText({ grade }: { grade: Grade | null | undefined }) {
  const { t } = useTranslation();
  if (grade === undefined) return <>{t("atpp.unsupported")}</>;
  if (!grade) return <>{t("atpp.unclassified")}</>;
  if (grade.rules_version && grade.rules_version !== "ATPP-1.1")
    return (
      <>
        {grade.rules_version} · {t("atpp.unsupported")}
      </>
    );
  if (grade.status === "review_required") return <>{t("atpp.review_required")}</>;
  const labels = [
    grade.code,
    grade.kind === "bug" ? [grade.severity ?? "?", grade.probability ?? "?"].join("/") : grade.subtype,
    grade.scope && t(scopeKeys[grade.scope]),
    grade.direct_requirement && grade.scope !== "Direct" && t("atpp.direct"),
    (grade.status === "pending" ||
      (grade.kind === "task" && !grade.decision_ref && !grade.has_decision && !grade.direct_requirement)) &&
      t("atpp.pending"),
  ];
  return <>{labels.filter(Boolean).join(" · ")}</>;
}

export const AtppBadge = observer(function AtppBadge({
  issue,
  children,
}: {
  issue: Pick<TIssue, "id" | "project_id" | "atpp" | "policy_revision" | "state_revision">;
  children?: React.ReactNode;
}) {
  const { workspaceSlug } = useParams();
  const { getProjectById } = useProject();
  const project = getProjectById(issue.project_id);
  if (project?.priority_mode !== "atpp") return <>{children}</>;
  const valid = supportsAtpp(project.atpp_contract) && issue.policy_revision === project.atpp_contract?.policy_revision;
  return (
    <button
      type="button"
      className="clickable inline-flex max-w-full shrink-0 cursor-pointer items-center rounded-md border border-subtle bg-surface-2 px-2 py-1 text-left text-body-xs-medium text-primary hover:border-strong focus-visible:outline-2"
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (workspaceSlug)
          openAtpp({
            workspaceSlug,
            projectId: project.id,
            issueId: issue.id,
            minimum: issue.atpp?.revision,
            stateRevision: issue.state_revision,
            policyRevision: issue.policy_revision,
          });
      }}
    >
      <GradeText grade={valid ? issue.atpp : undefined} />
    </button>
  );
});
