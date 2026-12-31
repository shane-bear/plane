/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useMemo, useState } from "react";
import { observer } from "mobx-react";
import { API_BASE_URL } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { ATPP_CODES, ATPP_QUEUES, AtppClient, atppQueue, canAtpp, compareAtppItems } from "@plane/services";
import type { TAtppQueue } from "@plane/services";
import type { TAtppFilters, TAtppItem, TAtppPolicy, TAtppScope } from "@plane/types";
import { LabelSelect } from "@/components/dropdowns/label/label-select";
import { MemberSelect } from "@/components/dropdowns/member/member-select";
import { useUser } from "@/hooks/store/user";
import { action, atppName, control, GradeText, scopeKeys } from "./common";
import { ATPP_CHANGED, openAtpp } from "./events";
import type { TAtppTarget } from "./events";

type Props = { workspaceSlug: string; projectId: string; children: React.ReactNode };
export const AtppViews = observer(function AtppViews(props: Props) {
  const { data: user } = useUser();
  if (!user) return null;
  const storageKey = JSON.stringify(["plane.atpp.v1", props.workspaceSlug, props.projectId, user.id]);
  return <ViewSwitcher key={storageKey} storageKey={storageKey} {...props} />;
});
function ViewSwitcher({ workspaceSlug, projectId, children, storageKey }: Props & { storageKey: string }) {
  const { t } = useTranslation();
  const [board, setBoard] = useState(false);
  return (
    <div className="flex h-full flex-col">
      <div className="flex gap-2 border-b border-subtle p-2">
        <button type="button" className={action} aria-pressed={!board} onClick={() => setBoard(false)}>
          {t("issue.label", { count: 2 })}
        </button>
        <button type="button" className={action} aria-pressed={board} onClick={() => setBoard(true)}>
          {atppName} · {t("views")}
        </button>
      </div>
      <div className="min-h-0 grow">
        {board ? <Board workspaceSlug={workspaceSlug} projectId={projectId} storageKey={storageKey} /> : children}
      </div>
    </div>
  );
}

type Selection = { queue: TAtppQueue | "visible"; filters: TAtppFilters };
type Saved = Selection & { name: string };
const all: Selection = { queue: "visible", filters: {} };
const queues = ["visible", ...ATPP_QUEUES] as const;
const kinds = ["bug", "task", "idea"] as const;
const statuses = ["rated", "needs_evidence", "pending", "unclassified", "review_required"] as const;
const scopes = Object.keys(scopeKeys) as TAtppScope[];
const options = { atpp_code: ATPP_CODES, atpp_kind: kinds, atpp_scope: scopes, atpp_status: statuses };
function readViews(key: string): Saved[] {
  try {
    const values: Saved[] = JSON.parse(localStorage.getItem(key) ?? "[]");
    return values.filter(
      (view) =>
        typeof view.name === "string" &&
        queues.includes(view.queue) &&
        Object.entries(view.filters).every(
          ([field, ids]) =>
            Array.isArray(ids) &&
            ids.every((id) =>
              field === "label" || field === "assignee"
                ? typeof id === "string" && /^[0-9a-f-]{36}$/.test(id)
                : Object.hasOwn(options, field) &&
                  (options[field as keyof typeof options] as readonly string[]).includes(id)
            )
        )
    );
  } catch {
    return [];
  }
}
function Board({ workspaceSlug, projectId, storageKey }: Omit<Props, "children"> & { storageKey: string }) {
  const { t } = useTranslation();
  const [selection, select] = useState(all);
  const { queue, filters } = selection;
  const [saved, setSaved] = useState(() => readViews(storageKey));
  const [name, setName] = useState("");
  const [storageError, setStorageError] = useState(false);
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState<{ policy: TAtppPolicy; rows: TAtppItem[] }>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const client = new AtppClient(API_BASE_URL, workspaceSlug, projectId, controller.signal);
    setResult(undefined);
    setFailed(false);
    const read = async () => {
      const policy = await client.policy();
      const rows = await client.items(policy, filters);
      if (!controller.signal.aborted) {
        // This traversal owns the entire array. Sort before publishing to avoid copying the visible pool.
        // oxlint-disable-next-line unicorn/no-array-sort
        rows.sort(compareAtppItems);
        setResult({ policy, rows });
      }
    };
    void read().catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    const refresh = (event: Event) => {
      const target = (event as CustomEvent<TAtppTarget>).detail;
      if (target.workspaceSlug === workspaceSlug && target.projectId === projectId) setReload((v) => v + 1);
    };
    window.addEventListener(ATPP_CHANGED, refresh);
    return () => {
      controller.abort();
      window.removeEventListener(ATPP_CHANGED, refresh);
    };
  }, [workspaceSlug, projectId, filters, reload]);
  function persist(views: Saved[]) {
    try {
      localStorage.setItem(storageKey, JSON.stringify(views));
      setSaved(views);
      setName("");
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  }
  const update = (key: keyof TAtppFilters, values: string[]) => {
    const next = { ...filters };
    if (!values.length) delete next[key];
    else Object.assign(next, { [key]: values });
    select({ queue, filters: next });
  };
  const groups = useMemo(() => {
    const grouped = new Map<TAtppQueue, TAtppItem[]>();
    for (const row of result?.rows ?? []) {
      const key = atppQueue(row.atpp);
      const group = grouped.get(key);
      if (group) group.push(row);
      else grouped.set(key, [row]);
    }
    return grouped;
  }, [result]);
  const target = { workspaceSlug, projectId };
  const sections = ATPP_QUEUES.filter((q) => q !== "unsupported" || queue === q || groups.has(q));
  const visibleSections = sections.filter((q) => queue === "visible" || queue === q);
  return (
    <section className="flex h-full flex-col gap-3 overflow-auto p-4 text-body-sm-regular text-primary">
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label={t("views")}
          className={control}
          value={queue}
          onChange={(e) => select({ queue: e.target.value as Selection["queue"], filters })}
        >
          {(["visible", ...sections] as const).map((value) => (
            <option key={value} value={value}>
              {t(`atpp.${value}`)}{" "}
              {result && (value === "visible" ? result.rows.length : (groups.get(value)?.length ?? 0))}
            </option>
          ))}
        </select>
        <button type="button" className={action} onClick={() => select(all)}>
          {t("common.clear")}
        </button>
        <button type="button" className={action} onClick={() => setReload((v) => v + 1)}>
          {t("notification.options.refresh")}
        </button>
        {result && canAtpp(result.policy, "create") && (
          <button
            type="button"
            className={action}
            onClick={() => openAtpp({ ...target, policyRevision: result.policy.atpp_contract.policy_revision })}
          >
            {t("issue.add.label")}
          </button>
        )}
        {result && (
          <span>
            {result.policy.identifier} · {result.policy.atpp_contract.development_phase ?? t("atpp.unfiltered")} ·{" "}
            {result.policy.atpp_contract.phase_ref}
          </span>
        )}
      </div>
      <details className="rounded-md border border-subtle p-2">
        <summary className="cursor-pointer">
          {t("common.filters")} ({Object.keys(filters).length}) · {t("views")} ({saved.length})
        </summary>
        <fieldset
          disabled={!!result && !canAtpp(result.policy, "filter")}
          className="mt-2 flex flex-wrap items-start gap-4"
        >
          {(Object.keys(options) as (keyof typeof options)[]).map((key) => (
            <label key={key} className="grid gap-1">
              {key === "atpp_code"
                ? atppName
                : key === "atpp_kind"
                  ? t("atpp.kind")
                  : key === "atpp_scope"
                    ? t("atpp.scope")
                    : t("common.status")}
              <select
                multiple
                className={control}
                value={filters[key] ?? []}
                onChange={(e) =>
                  update(
                    key,
                    Array.from(e.target.selectedOptions, (x) => x.value)
                  )
                }
              >
                {options[key].map((value) => (
                  <option key={value} value={value}>
                    {value.startsWith("ATPP-")
                      ? value
                      : Object.hasOwn(scopeKeys, value)
                        ? t(scopeKeys[value as TAtppScope])
                        : t(`atpp.${value as (typeof kinds)[number] | (typeof statuses)[number]}`)}
                  </option>
                ))}
              </select>
            </label>
          ))}
          <MemberSelect
            variant="pill-md"
            projectId={projectId}
            placeholder={t("common.assignees")}
            multiple
            value={filters.assignee ?? []}
            onChange={(ids) => update("assignee", ids)}
          />
          <LabelSelect
            variant="pill-md"
            projectId={projectId}
            placeholder={t("common.labels")}
            value={filters.label ?? []}
            onChange={(ids) => update("label", ids)}
          />
        </fieldset>
        <form
          className="mt-3 flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            persist([...saved, { ...selection, name: name.trim() }]);
          }}
        >
          <input
            required
            className={control}
            placeholder={t("name")}
            aria-label={t("name")}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <button
            className={action}
            type="submit"
            disabled={!name.trim() || saved.some((view) => view.name === name.trim())}
          >
            {t("save")}
          </button>
          {saved.map((view) => (
            <span key={view.name}>
              <button className={action} type="button" onClick={() => select(view)}>
                {view.name}
              </button>
              <button className={action} type="button" onClick={() => persist(saved.filter((v) => v !== view))}>
                {t("delete")}
              </button>
            </span>
          ))}
          {storageError && <p role="alert">{t("something_went_wrong")}</p>}
        </form>
      </details>
      {!result ? (
        <p role="status">{failed ? t("atpp.unsupported") : t("loading")}</p>
      ) : (
        <div className="flex min-h-64 grow gap-4 overflow-x-auto">
          {visibleSections.map((q) => (
            <section key={q} className="w-80 shrink-0 overflow-auto rounded-lg bg-surface-2 p-3">
              <h3 className="mb-3 font-medium">
                {t(`atpp.${q}`)} · {groups.get(q)?.length ?? 0}
              </h3>
              {groups.get(q)?.map((row) => (
                <button
                  type="button"
                  key={row.id}
                  className={action + " mb-2 grid w-full gap-2 text-left break-words"}
                  onClick={() =>
                    openAtpp({
                      ...target,
                      issueId: row.id,
                      minimum: row.atpp?.revision,
                      stateRevision: row.state_revision,
                      policyRevision: row.policy_revision,
                    })
                  }
                >
                  <span>
                    {result.policy.identifier}-{row.sequence_id} · {row.state_group}
                    {row.archived_at && " · " + t("archive")}
                    {row.is_draft && " · " + t("drafts")}
                  </span>
                  <strong>{row.name}</strong>
                  <span>
                    <GradeText grade={row.atpp} />
                  </span>
                </button>
              ))}
            </section>
          ))}
        </div>
      )}
    </section>
  );
}
