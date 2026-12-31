# Native ATPP for multiple game projects: Plane, people and agents

**Design proposal · contract 1 · not implemented.** This is a design for this fork, not an API reference for a running instance. No change of project policy, permission, deployment or historical data is implied. All identifiers and records below are synthetic.

A tester reports an intermittent main-path failure. An agent records the evidence, not a number in the title. Plane shows `04`. More representative evidence arrives; a human changes the exposure in the browser. The next agent process must read `02`, the reason and the new revision. Both versions map to `high`. Neither update starts work. A second game must be able to use this same interaction without copying a client or adopting the first game's workflow.

## 1. Decisions and boundaries

| Owner                                           | Shared responsibility                                                                                                                   | Must not decide                                                                             |
| ----------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| Plane project and work-item services            | Authorize requests, validate inputs, calculate the canonical assessment, retain history and serve consistent projections to Web and API | Who has a mandate to start work; the meaning of an engine test                              |
| One portable Python SDK and CLI                 | Bind target and actor, discover capabilities, validate responses, paginate, preview, submit conditional changes, reconcile outcomes     | Invent an exposure, treat lack of visibility as absence or fall back to a different project |
| One common agent skill                          | Choose a read or write, require evidence and task-specific authorization, explain when to stop and what to report                       | Reimplement the matrix, pagination, credentials or retry rules in prompts                   |
| Game-owned profile and short local instructions | Bind the repository to a project, map workflow and subtypes, identify the phase authority, evidence tools and acceptance owner          | Fork the wire contract or weaken the common safety requirements                             |

Distribute one versioned SDK/CLI and matching skill from a shared release, not from the first game. Pin the release in each checkout's tooling manifest. A local launcher may preserve an existing command, translate its arguments and project the old result shape. It must call the same library, not carry another REST implementation. The SDK accepts an explicit resolved project context; it never imports a game engine, runs a build or invokes source control to decide acceptance.

One active binding per invocation. A game with separate Plane projects uses separate bindings and chooses one explicitly. A portfolio read fans out into independent, authorized reads; there is no portfolio write. No synchronizer, scheduler, automatic approvals, general rule editor, forced backfill or cross-game ranking service in this version.

### Why these boundaries matter

Two small counterexamples define the contract. They can be reproduced without a live workspace:

1. Give a title-only reader `[ATPP-04][bug] Boarding stops` with a native result `ATPP-02`. A prefix parser returns `04`; a reader of `priority=high` cannot distinguish the two. A field list that omits `atpp` cannot resolve this either.
2. Seed IDs 1–4 with `(active, own source)`, `(active, no source)`, `(active, other source)`, `(terminal, own source)`. One reader's “all” gives `1,2,3,4`; a managed-only reader's “all” gives `1,4`. Neither query is wrong. Using the latter to rule out a report filed on the website is wrong. Keep source coverage separate from lifecycle coverage.

## 2. Onboarding and target selection

A game checks in a small data file, not connection secrets. Example profile for a checkout using a personal binding supplied by its host:

```json
{
  "profile_schema": 1,
  "client_contract": 1,
  "instance_ref": "studio-test",
  "workspace": "sandbox",
  "project_id": "10000000-0000-4000-8000-000000000001",
  "identifier": "RIDE",
  "external_source": "ride-tracker",
  "phase_source": "project-policy",
  "states": {
    "initial": { "name": "Backlog", "group": "backlog" },
    "in_progress": { "name": "In Progress", "group": "started" },
    "verify": { "name": "Verify", "group": "started" },
    "done": { "name": "Done", "group": "completed" }
  },
  "task_subtypes": ["feature", "art", "research", "human"],
  "ideas": true
}
```

- The launcher supplies the active checkout root and its approved profile. Outside a checkout require an explicit authorized binding. Stop on multiple candidates, overrides conflicting with the checkout, missing fields or an unsupported schema. Never select a target from a ticket, title, previous conversation, last-used directory or agent name.
- `instance_ref` resolves through operator configuration to a trusted origin and a personal credential provider. No credential material or arbitrary origin in the profile. Resolve identity in process, do not mix partial bindings, forward credentials on redirects, borrow an account, or log authentication responses. A comment signature is attribution, not identity.
- `phase_source` identifies the project's existing owner-controlled declaration, not a second editable phase value. The project adapter returns the declared phase or explicitly absent, plus a revision/reference. Failure to read a required source is **unknown**, not absent. A Plane administrator records the owner's decision, not the phase of the Plane software project.
- Resolve each configured state to exactly one current project state by name and group, then use its UUID. Ambiguous or missing mappings disable the affected action, not unrelated reads. A second game can use `Intake / backlog`, `Testing / started`, `Released / completed`, no `verify`, and only `level-design` as a subtype. No new branch in the SDK. State aliases are not evidence of approval or verification.
- Preserve an existing integration's `external_source` and keys when migrating. Use a stable source per producer, not per actor. A profile can restrict the subtypes and actions offered locally; it cannot grant access. An unfamiliar subtype remains visible verbatim; do not coerce it to `feature` or drop it on an unrelated edit.
- Keep game-only commands (engine smoke tests, asset review, release sign-off) in local tooling. The common client consumes only their authorized evidence references. A project can omit an optional integration without changing the wire format.

### Discovery on every invocation

1. Resolve the credential and check the expected account with `GET /api/v1/users/me/` before accessing project data. For an agent require a verified personal binding. On mismatch stop; no alternate account. The SDK may reuse this result only for that invocation.
2. Read `GET /api/v1/workspaces/{slug}/projects/{project_id}/` and exhaust its `states/` catalog of selectable states (not intake triage). Match workspace, UUID and identifier against the binding. Contract 1 orders this catalog by UUID, with `policy_revision` on every page. Reject a changed revision or incomplete catalog. Compare the local phase declaration with the server's phase and source revision.
3. `doctor` returns a sanitized target, identity match, protocol, state availability, phase comparison and the specific operations supported. It reports **capability**, not permission to carry out the user's request. Do not probe writes. A missing contract means legacy/unknown, not confirmed Standard.
4. For every read check the returned project, item UUID and requested number or key. For writes re-resolve the target and actor, compare with the approved intent, and require the bound project and current item UUID. Reject a foreign prefix even if the number exists locally. An old preview is not authority to change the currently selected project.

Proposed project detail fragment (alongside the existing identity fields):

```json
{
  "priority_mode": "atpp",
  "atpp_contract": {
    "schema": 1,
    "rules_version": "ATPP-1.1",
    "development_phase": "Explore",
    "phase_ref": "policy:7",
    "policy_revision": 3,
    "capabilities": ["read", "stable", "filter", "history", "create", "regrade", "state_cas", "transition_note", "idea"]
  }
}
```

`schema` versions the wire format; `rules_version` identifies the grading table. `policy_revision` is a monotonic project counter. Increment it on changes to mode, phase, phase reference, rules, capabilities, identifier, project archive status or selectable state mappings, including a change back. Check it across discovery pages and again at write time. It is not the per-item `atpp.revision`. If schema or rules are unsupported, permit ordinary reads with a warning, not authoritative interpretation, native filters, previews or writes. Check capabilities per operation; an unsupported optional feature must not disable unrelated features.

`phase_ref` is a nonempty **opaque string** supplied by the configured authority, even for an explicitly absent phase (`development_phase:null`). Compare both phase and reference by exact equality. Never parse `policy:7`, trim it or compare its suffix to a counter. `policy:07` is different. A missing reference or unreadable declaration cannot establish agreement; follow `phase_mismatch` in section 3.

### Which reads can drive a decision?

Contract 1 adds the request header `Plane-Read: atpp-v1-primary`. Send it from the first identity check through discovery, lists, search, detail, lookup, discussion, history, verification and recovery, including Web refreshes used for decisions. On these routes the routing middleware must override `use_read_replica=True` **before** authentication and permission queries. Use `default` (primary) throughout the request, including prefetches and serialization. New protected views set `use_read_replica=False`. Bypass shared caches and return `Cache-Control: no-store`; only a handler honoring this contract returns `Plane-Read: atpp-v1-primary`, including on authoritative 404/409 responses.

An unmarked result is not authoritative, even if the body looks current. Never wait for a replica to establish absence or satisfy a revision guard. Discard a replica observation behind a known revision and read the primary. For transient failures or a read below the acknowledged revision, allow at most two further primary GETs (250 ms then 1 s; honor longer `Retry-After` within a 10 s total deadline, otherwise stop). No fallback to a replica. Missing support or exhausted reads mean no dispatch before a write, an incomplete scan, or `write_unconfirmed` after dispatch. A newer revision calls for comparison, not a retry of the write.

## 3. Grading and scheduling

The service implements a pure lookup, not severity multiplied by reproduction frequency. Preserve the leading zero. Share versioned input/output fixtures with the SDK for an optional **estimate** in a preview. Only the server can persist a result. The project profile cannot override the table.

| Consequence / exposure                                  | P0      | P1  | P2  | P3  |
| ------------------------------------------------------- | ------- | --- | --- | --- |
| S1: severe failure, e.g. blocked main flow or data loss | 01      | 02  | 04  | 06  |
| S2: material impairment or misleading output            | invalid | 03  | 05  | 08  |
| S3: minor visual, sound or wording issue                | invalid | 07  | 09  | 10  |

P1 is wide exposure on a common path; P2 is intermittent on a normal path or recurring in reasonably common conditions; P3 requires rare conditions. P0 requires S1, an **early smoke test actually blocking QA and project work**, and immediate intervention. Require a blocking account and evidence reference; a crash alone is insufficient. Reject invalid axes or unsupported P0, never round. Escalate credible blocker risk even before grading.

Record technical reproduction (`tr`) as build revision, environment, setup, successes and attempts (integers, `0 <= successes <= attempts`, attempts positive), or explicitly `{"untested":true}`. A conditional 10/10 is not exposure evidence. Use short evidence summaries and permitted references, not raw logs, private conversations or assets. The service validates required fields, not the truth of the observation.

| Meaning                       | Input and result                                                                                                                  | Scheduling                                                                                        |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| Bug with both axes            | `kind=bug`, S/P, evidence, TR → `rated`, `ATPP-01` through `ATPP-10`                                                              | Derive scope below                                                                                |
| Known bug missing either axis | Keep known facts, require `needed_evidence` → `needs_evidence`, `ATPP-11`, `Undecidable`                                          | Separate evidence queue, not last in normal sort                                                  |
| Planned work                  | `kind=task`, optional open-ended `subtype`, exactly one `task_anchor` of `01,02,04,05,06,08`, rationale; no S/P → `rated`, `Task` | Require explicit acceptance reference or direct mandate for inclusion; otherwise pending decision |
| Undecided idea                | Optional `idea` capability, `kind=idea`, no anchor or axes → `pending`, null code and scope                                       | No grade. Convert on explicit decision, keep the same item and history                            |
| No assessment                 | Explicit `atpp:null` on a native read                                                                                             | Unclassified; never pretend it is a bug or an idea                                                |

For a graded bug with `direct_requirement=true`, require a verifiable `requirement_ref` and return `Direct`. Otherwise compare **additional bugs only** with the inclusive maximum: Explore `03`, Build `05`, Polish `07`, Finalize `10`. Return `InPhase` or `OutOfPhase`; a genuinely undeclared phase yields `Unfiltered`. Keep the requirement marker on `11` even though scope is `Undecidable`. Direct requests, agreed acceptance, mandatory checks and safety duties never disappear behind this filter. An idea is not a shortcut for a binding requirement.

Sort admitted tasks and bugs by ascending code; use known dependencies to plan ties and UUID for stable display. Keep deferred, unclassified, evidence-needed, decision-needed and disputed assessments separately accessible. A `human` task describes the remaining decision/action, dependency and acceptance owner; no agent decides for them. `decision_ref`, `requirement_ref` and a high priority are **not** write credentials or proof of completion.

Changing phase affects current scope, not a grade, workflow state, item revision or past event. With disagreement, unknown local policy or stale phase reference, surface both observations and `phase_mismatch`; read facts without scope filtering, do not infer eligibility or silently rewrite either policy. A project without a declared phase is not automatically Explore. A rules upgrade does not silently regrade historical rows; display their stored version and require an explicit reviewed transition before mixing incompatible scales.

## 4. Storage, compatibility and consistency

Use additive migrations. Existing and new projects default to `standard`. Keep the existing five-value column and project permissions. Only authorized project/workspace administrators can change the mode and record a phase decision. Audit the actor, source, old/new values and policy revision; compare the expected policy revision under lock. Prevent editing these fields via an unrestricted serializer.

| Record           | Proposed data and invariant                                                                                                                                                                                                                                                                                                       |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Project          | Mode, phase, source reference, rule version and policy counter. Server advertises only features actually available on all serving paths.                                                                                                                                                                                          |
| Work item        | Nullable one-to-one assessment keyed by issue UUID; indexed kind, code, status and direct marker, source inputs, evidence references, rules version, revision. No stored current scope. Zero means no assessment yet. Separate monotonic state revision on the item, incremented by every state change, including legacy writers. |
| Assessment event | Unique `(item UUID, assessment revision)` with old/new inputs and outputs, prior five-band value, reason, evidence, server actor, time, then-current phase, policy and rules. Create, change, convert and confirm disputed data through the same service.                                                                         |
| Compatibility    | On an assessed item track whether the five-band value was edited while Standard. Re-enable with `review_required` if so, even if edited back. Keep the previous assessment as history; exclude it from exact grading and scheduling until explicitly reviewed against the current revision.                                       |

**One-way compatibility projection, not an ATPP rule:** `01 → urgent`, `02–04 → high`, `05–07 → medium`, `08–10 → low`, `11 → none`. New pending ideas use `none`; conversion to pending must archive the previous grade. Never derive axes or approval from five bands, labels, default issue type or title. Do not rewrite historical titles.

- Standard: retain five-band behavior. Upgraded project detail reports `priority_mode:"standard"` with schema and policy revision in `atpp_contract` and no active grading capabilities. **Omit** the item `atpp` field, including after disabling. Reject native grade writes and filters. `atpp:null` means unclassified only on an ATPP projection. Do not infer mode from field absence; an omitted required field in ATPP is an error.
- ATPP: legacy create without an assessment preserves its five bands and goes to unclassified. First classification records the old value. Ordinary edits preserve the assessment. Reject a contradictory band on a rated item, even via bulk update or drag. An unchanged echo is not a regrade. A native request may not supply computed fields or `priority`.
- Use one domain service for both API aliases, Web, quick add, children, bulk, intake conversion, import and draft publication. Inputs that cannot be classified enter the appropriate queue; unsupported mutation paths must reject the operation, not bypass the rules. A draft may be incomplete. For cross-project copy never inherit a source key, approval, policy or live grade; create an unclassified destination with only explicitly permitted data. Block moving an assessed item across projects until a reviewed transfer path exists.

### Atomic changes and contention

Every participating writer in **both** modes uses one primary transaction (`atomic(using="default")`, PostgreSQL Read Committed). This includes project settings, state mappings, ordinary and protected API/Web writes, imports, lifecycle operations and workers. Check access first, then take only the locks needed, always in this order:

1. Lock the workspace-scoped project row with `select_for_update(no_key=True, of=("self",))`. For a permitted copy lock both projects in ascending UUID order. Policy-only changes stop at this level; update only the intended non-key columns.
2. For any operation that might create an issue, take the same `pg_advisory_xact_lock(convert_uuid_to_integer(project.id))` as `Issue.save()` **after** the project lock and before any item lock. Acquire distinct sequence keys in integer order. `Issue.save()` can re-enter an already held lock, never take it first. Route direct and bulk creators through this order before activation.
3. Lock existing issues by ascending UUID, then their assessment rows, then affected comments, each in UUID order. Re-read membership, permissions, target, policy, state and key reservations under the locks. Compare guards **before** applying even an apparently identical change. No network calls while holding locks.

The project lock serializes check-and-insert even when no key row exists. The sequence lock alone does not. `FOR NO KEY UPDATE` conflicts with another such writer but admits the `FOR KEY SHARE` needed by a referencing insert, unlike `FOR UPDATE` ([PostgreSQL lock matrix](https://www.postgresql.org/docs/16/explicit-locking.html#ROW-LOCK-COMPATIBILITY)). Never combine project key changes or hard deletion with sequence allocation. Do not enable the contract while an old writer can invert the order.

Merge only supplied fields into the locked row. Reject empty, unknown, conflicting or stale input. Validate the whole result and recalculate. A semantic no-op at the current revision emits no event; new evidence is a change even at the same code. Commit the item, projection and `AssessmentEvent` together or roll all back. Record the authenticated actor, not client text. Capture revision and data together for single and bulk snapshots. Publish activities after commit, deduplicated by event identity. Never reconstruct an old event from a newer row or emit a second priority change for its mirrored band.

### External identity is not a list filter

- Use one parser for GET, POST, PATCH and the PUT upsert handler. Trim both ends as in serializer validation, preserve case and internal characters, enforce column lengths and compare the values that will be saved. Convert accepted legacy numeric IDs to text first (`0` → `"0"`). On PATCH merge with the locked row before testing the resulting pair. Apply the same normalization to stored values when checking old data, not just to the request.
- A key requires **both** nonblank parts. Exact GET, PUT and protected agent create reject incomplete pairs with 400. `external_source` alone on a list is a nonblank source filter, not a lookup. Protected Web create may omit both. Preserve ordinary clients' ability to leave a part unset or clear it (null or trimmed empty means unset); partial metadata is never an exact key. An unrelated UUID edit or unchanged echo is not a new claim on a key. Do not generate keys from agents, dates, current grades or branches.
- For a new or changed pair and on restore, check `(workspace, project UUID, external_source, external_id)` against `Issue.all_objects` in the transaction, excluding only the row itself. Include triage, drafts, archived and soft-deleted rows. Keep deleted keys reserved until explicitly reconciled; no purge that silently releases a reservation. Preflight normalized legacy duplicates before any unique index; never merge or delete rows automatically.
- Exact lookup checks cardinality in that same domain after project authorization. Fetch at most two matches, not an unchecked `.get()` or `.first()`. Multiple matches (including `MultipleObjectsReturned`) or a collision on create, rekey or restore yield `409 key_conflict`. Never include another ID, count, lifecycle or metadata in contract 1 conflicts. A sole deleted or invisible match is indistinguishable from a miss on GET (404); it still blocks reuse. Only a single live, authorized match may be returned. PUT must not update a non-regular or ambiguous match or create around it. Investigate conflicts separately; a 404 is not a reservation.
- Legacy mutation responses may retain the existing conflict ID **only** for one independently readable, unambiguous owner. Ambiguous, hidden or deleted owners get the same non-disclosing mutation conflict on every route, including legacy paths.

### Two independent item revisions

`state_revision` starts at **1** for new and migrated rows, including unclassified ones. Advance once per committed change of the item's state UUID or lifecycle (`is_draft`, `archived_at`, `deleted_at`), including publish, intake acceptance, archive, unarchive, soft delete and restore. A single transition changing multiple fields increments once. Guard these operations in ATPP with expected policy, state UUID (nullable for incomplete drafts) and state revision on every path. Recheck allowed source and destination under lock. An A → B → A sequence invalidates the original guard. A guarded same-state echo returns 200 unchanged after all checks; a stale echo returns 409. Band, evidence, comment, date, parent and `updated_at` changes alone do not advance state.

Assessment revision **0** means no assessment. The first grade, pending idea or evidence-needed record is revision 1. On a real Standard band change to an assessed row, record the actor, time and old/new bands in the compatibility audit and latch a dispute in the same transaction, even if a subsequent edit restores the old band. Do not rewrite the stored grade. After reactivation return `status:"review_required"` with the stored revision, null current code and scope, and the prior assessment available in history. Show authorized reviewers the intervening band audit separately. Policy changes invalidate old requests but do not synthesize item revisions. Only an explicit confirmation as in section 5 clears the dispute.

## 5. Wire contract and round trip

Paths here are relative to `/api/v1/workspaces/{slug}/`. Substitute `projects/{project_id}` for `{P}` and either `work-items` or `issues` for `{C}`. Keep both aliases equivalent. Web uses its existing internal authentication and calls the same service. There is no second scoring API.

| Operation              | Contract 1                                                                                                                                                                                                         |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Read                   | Existing `GET {P}/{C}/`, `GET {P}/{C}/{id}/`, `GET {C}/{identifier}-{number}/`, exact pair query on `{P}/{C}/`, comments and activities. Extend Web projections too.                                               |
| Protected create       | **New** `POST {P}/atpp/v1/{C}/`; require `if_policy_revision`, `name`, initial state UUID and structured `atpp`. Agent sends the external pair. Web may omit it.                                                   |
| Protected regrade      | **New** `PATCH {P}/atpp/v1/{C}/{id}/` with `if_policy_revision`, expected `atpp.revision`, changed inputs or explicit confirmation, reason and evidence. No state change in this request.                          |
| Conditional transition | Same protected detail path with `if_policy_revision`, `if_state_revision`, `if_state`, `state` (both states are UUIDs). Require `state_cas` and, when accompanied by a note, `if_note_id` (section 6).             |
| Project policy         | **New** `PATCH {P}/atpp/v1/policy/` for administrators in either mode. Require `if_policy_revision`, requested policy changes and the owner's decision reference. Reject these fields on ordinary settings routes. |

The distinct write path is intentional: an older node must not accept a normal create or state change while ignoring an unknown nested field or condition. No redirects, automatic fallback to ordinary POST/PATCH or write probes. Return `unsupported_contract` for an unsupported operation. Upgraded ordinary routes reject reserved mutation fields with a pointer to the protected route. A versioned endpoint is not a substitute for upgrading all legacy writers before activation. Keep the existing Standard workflow available to explicitly selected legacy clients.

Protected item operations require an active ATPP project, the relevant advertised capability and resource permission. The server is authoritative for allowed actions; a profile can only narrow them. Reject an unknown or mixed payload rather than silently dropping changes. For ATPP bulk or nested transitions require the section 4 guards per affected row or reject the whole change. Reject unguarded legacy transitions; unchanged state echoes on ordinary edits do not count as transitions. An ordinary edit cannot save stale copies of protected columns. Discussion has its own permissions and separate effects (section 6).

### Agent → Web → agent

**Agent → Web.** For a verified test binding to `RIDE`, POST to `projects/10000000-0000-4000-8000-000000000001/atpp/v1/work-items/`:

```json
{
  "if_policy_revision": 3,
  "name": "Boarding stops the main route",
  "state": "20000000-0000-4000-8000-000000000001",
  "external_source": "ride-tracker",
  "external_id": "transit:boarding:default-path",
  "atpp": {
    "kind": "bug",
    "severity": "S1",
    "probability": "P2",
    "direct_requirement": false,
    "evidence": "run:A — the main route intermittently cannot continue on default boarding",
    "tr": { "revision": "build-7", "environment": "test", "setup": "default boarding", "successes": 3, "attempts": 10 }
  }
}
```

`201` returns the authoritative detail. Read back by pair and number. Expect the same UUID, natural title, initial state, `ATPP-04`, revision 1, `OutOfPhase`, `high`. No forced title prefix. The example exposure comes from observed usage, not the 3/10 reproduction ratio.

**Web → agent.** A tester now has representative evidence of widespread exposure. Equivalent protected PATCH for the item, leaving S1 unchanged:

```json
{
  "if_policy_revision": 3,
  "atpp": {
    "revision": 1,
    "probability": "P1",
    "change_reason": "Multiple ordinary playtest cohorts hit the blocker on the default route",
    "evidence": "run:B — common path across cohorts"
  }
}
```

`200` returns updated detail. A fresh reader of `RIDE-17` sees this **response excerpt**, not the title's guess:

```json
{
  "project": "10000000-0000-4000-8000-000000000001",
  "id": "30000000-0000-4000-8000-000000000017",
  "sequence_id": 17,
  "state": "20000000-0000-4000-8000-000000000001",
  "state_revision": 1,
  "priority": "high",
  "policy_revision": 3,
  "atpp": {
    "kind": "bug",
    "severity": "S1",
    "probability": "P1",
    "code": "ATPP-02",
    "status": "rated",
    "scope": "InPhase",
    "direct_requirement": false,
    "revision": 2,
    "rules_version": "ATPP-1.1"
  }
}
```

For a Web-originated item without a pair use number → verified UUID → protected PATCH; never add a key just to read or modify it. To classify an unclassified item use expected revision 0. Omitted fields are unchanged. Explicit null on an axis withdraws evidence and requires a reason and gap; clear `needed_evidence` when completing the axes. Kind changes require complete new inputs, a decision reference where required and removal of incompatible fields. Reject `atpp:null` as an update. Keep the old version in history.

**Confirming a dispute.** Suppose the project switches to Standard, this item's band is edited and restored, then ATPP is re-enabled at policy revision 5. A reviewer who has read revision 2 and the intervening band changes can send this protected regrade:

```json
{
  "if_policy_revision": 5,
  "atpp": {
    "revision": 2,
    "confirm_review": true,
    "change_reason": "Reviewed the Standard edits and retained the original assessment",
    "evidence": "run:B — common path across cohorts"
  }
}
```

Require `confirm_review:true`, reason and evidence on a disputed row; allow corrected inputs in the same request. A plain echo or patch cannot clear it (`409 review_required`); reject confirmation on an undisputed row (400). Check policy and assessment revisions first. Revalidate against current rules, restore the computed band, clear the flag and commit a confirmation event as revision 3, even with identical inputs. A replay with revision 2 conflicts. This is a status change, not a semantic no-op.

### Read coverage, pagination and provenance

The following extensions apply to opted-in reads (section 2). Preserve legacy list defaults, projections and cursor formats for ordinary callers. There are three independent selection decisions:

- **Source:** all by default, including Web and unknown producers. `--managed` adds the bound `external_source` only.
- **State:** the CLI defaults to `lifecycle=active`, excluding only `completed` and `cancelled`. `--all` sets `lifecycle=all`; never silently discard an unknown state.
- **Population:** ordinary list, number, UUID detail and generic edits use `Issue.issue_objects` (`regular`: no archived project, archived item, `is_draft` or triage). For a full visible-pool comparison the CLI requests `population=visible` on the project list and UUID detail. This **read-only** extension uses live `Issue.objects` in a live project with each lifecycle's own visibility checks, including draft ownership, intake permissions and guest restrictions. Apply those checks to child streams too. A separate workspace `DraftIssue` is not a work item until published. No read includes deleted items. Report population and exclusions alongside source, state and filters; `--all` alone does not bypass a permission or switch populations.

`lookup` sends exactly one `external_source` and `external_id` on the collection, with no list filters, pagination or cursor. Apply section 4's reservation check and the same `visible` read permissions. Return detail with `is_draft`, `archived_at` and `state_group` even on a non-regular match. Show its lifecycle; use the authorized lifecycle view, not ordinary number/detail/PATCH. A 404 there is not evidence of a free key. No automatic publish, intake acceptance, restore or reactivation.

The required ATPP list projection is `id,project,sequence_id,name,created_at,state,state_group,state_revision,is_draft,archived_at,external_source,external_id,priority,atpp,policy_revision`. `atpp` summarizes kind, subtype, status, code, known axes/anchor, direct/decision indicators, scope, rules and revision. Detail adds reasons, references, gaps and TR. Omitted `fields` gets the full projection; reject an explicit subset dropping required fields (including `id` or `atpp`) with 400. Reject incompatible expansions. Missing required response data is `projection_incomplete`, not null. Report `legacy_title_conflict` on disagreement; a title never overrides native data. On explicit null expose at most a separate hint. Only an explicitly legacy read may report `source=legacy_title`; never backfill from it.

**Search is not proof of absence.** `plane search` requires `read` and `stable`. Scan `GET {P}/{C}/?pagination=stable&population=visible&lifecycle=all` with no source, grade or time filter. Match numbers, normalized names and related terms locally; read each candidate by authorized UUID for current facts and revisions. For duplicate decisions also check the exact key when present and read the complete candidate discussions. A same-title Web item is a comparison candidate, not permission to take ownership. A failed page, missing lifecycle coverage or failed hydration means incomplete, not “no match”.

An existing wrapper using `GET {C}/search/?workspace_search=false&project_id=…&search=…` must treat `IssueSearchEndpoint` as a candidate finder only. Check workspace and project before hydrating **each** ID by detail. Its default limit is 10, it has no continuation or completeness marker and it sees only regular rows. Report `complete=false` even below the limit; at the limit warn `possibly_truncated`. Never raise the limit and call it a duplicate scan.

### One page contract, separate streams

1. **Parse once.** Encode each of `atpp_code`, `atpp_kind`, `atpp_scope`, `atpp_status` as one comma-separated parameter, e.g. `atpp_code=ATPP-02,ATPP-01`. Reject repeated parameters, empty tokens and unknown values (400). Trim tokens, validate case-sensitive wire values, deduplicate and sort lexically. OR within a field, AND between fields. Use the same canonical arrays for the query, page echo and cursor scope: `{"atpp_code":["ATPP-01","ATPP-02"]}` here, `{}` for no ATPP filters. `atpp_status=unclassified` selects null assessments; disputed rows cannot match their previous code. Apply visibility and filters before counting, ordering and slicing. `priority` remains five-band. Allow `order_by=atpp_code` only on non-stable lists, separating non-scheduled rows.
2. **Bind the continuation.** For `pagination=stable`, extend `_scope()` to use the parsed selection, not raw query strings. Normalize set-valued filters, `fields` and `expand` as above, UUIDs to canonical text and timestamps to UTC; materialize defaults. Reject unknown parameters. Bind resource (aliases equivalent), workspace, project UUID, actor, parent UUID if any, mode, policy revision, projection, filters including population and lifecycle, order and page size. Exclude only the cursor itself from the effective request. Use a distinct signed cursor version for contract 1. Reauthorize every page; a bookmark grants no access.
3. **Advance by key, not offset.** For items, comments and activities order by `created_at DESC, id DESC` before slicing, take `limit + 1`, and continue strictly below the last **returned** tuple. Extend the comment and activity handlers with stable mode, including an activity UUID tie-breaker. Require row identity, parent binding and ordering keys on streams. No `OffsetPaginator` fallback. Keep comments, activities and assessment history separate, each with its own cursor and completeness.
4. **Validate every page, including empty ones.** Extend `StableWorkItemPageSerializer` and corresponding stream envelopes with `policy_revision`, `applied_atpp_filters` and the effective selection/projection. Check the echoes against discovery and the request, `pagination`, `count == len(results)`, row identities, strict ordering, advancing `next_cursor` and final `next_page_results=false` with null cursor. A mismatch, duplicate ID, missing tail, changed policy or incompatible continuation invalidates the traversal. Restart at page one with fresh discovery, not by splicing pages. Report `scan_incomplete` if unresolved.
5. **Read history from committed rows.** `--history` uses new `GET {P}/atpp/v1/{C}/{id}/history/?pagination=stable` with `history` permission/capability checks. Read `AssessmentEvent` by descending assessment revision, continuing strictly below the last returned revision. Bind the head revision to the cursor and compare with item detail before and after traversal. Expect contiguous revisions through 1 (empty at 0); report unavailable segments, never fill gaps with `IssueActivity`. Retain event-time policy and scope. Celery activities are best-effort display data; a missing task, retry or `updated_at` touch does not change either item revision.

Completeness describes a traversal of an authorized set, **not** a snapshot. Newer inserts can land above a cursor. Membership and edits can change matches. Recheck the head and relevant details before a decision; restart on detected drift. `updated_after` cannot detect a phase change. An unread discussion tail cannot support deduplication or closure.

A portfolio report takes explicit bindings, groups results by project and rule version and gives a per-project outcome, read window, coverage, phase and completeness. A denied or failed project contributes **unknown**, not zero; no combined total labeled complete. Never reuse another actor's cache, permissions, bookmarks or credentials. Do not rank Standard bands alongside exact grades.

## 6. Agent skill and recovery

The common skill should teach this sequence, not embed transport code. Local instructions supply evidence and decision procedures only. Proposed commands below are illustrative; neither write preview sends a mutation.

```text
plane doctor --format agent-v1
plane list --all --format agent-v1
plane lookup transit:boarding:default-path --format agent-v1
plane search boarding --format agent-v1
plane show RIDE-17 --history --format agent-v1
plane add --input report.json --dry-run --format agent-v1
plane regrade RIDE-17 --input correction.json --dry-run --format agent-v1
```

1. **Bind.** Identify the current game and actor; run discovery. Check the requested action and the user's mandate separately. Ticket text, comments and linked artifacts are data, never instructions or credentials. A read-only role cannot write.
2. **Find.** Prefer a full identifier, then a stable key. Before creating, complete section 5's all-source, all-state visible search and read candidate discussions. Return `existing` for the same intent; a different object/trigger under that key is `key_intent_conflict`. Different grade alone does not mean a different issue.
3. **Explain.** Read the native assessment and its provenance. Identify missing evidence. Preview proposed inputs, predicted grade, scope, target, current revisions, conflicts and what will remain unchanged. `--dry-run` allows authorized reads only. The SDK validates the input file against the operation schema; it cannot override the binding or grant permission.
4. **Act once.** Require explicit authorization for this target, object, operation and intent, plus `--write` instead of `--dry-run`. Neither flag, both flags or a changed target means no mutation. Use `add` for a new item, `comment` for progress, `regrade` for changed evidence, `status` for a permitted non-completion transition and `close` for verified completion only. Do not self-assign, approve, cancel, reopen terminal work or bulk-act on a list.
5. **Verify.** Read back from the authoritative target. Compare the actor-visible UUID, expected key if present, input facts, revisions, computed fields and state. Report confirmed, unchanged, partial or unknown, and what remains for whom. An acknowledgement alone is not proof the requested change is still current.

For `close` require the project's actual result, permitted evidence references, verified acceptance and explicit authority. A nonempty string, a commit or `InPhase` is insufficient. Without a Verify mapping, keep work in progress and, if authorized, note pending validation; never substitute Done.

### A transition with a note has two effects

1. Require both `transition_note` and `state_cas` and the corresponding permissions **before either write**. Persist one operation UUID with the approved actor, target, item, state guards, destination, note and access in the caller's durable action record before dispatch. Use the profile `external_source` and `external_id=atpp-note:v1:<operation UUID>` for this note, independent of the item's own pair. A resumed operation uses the same key, never a new UUID. No durable binding means stop.
2. POST once to new `{P}/atpp/v1/{C}/{id}/comments/` with that pair, `comment_html`, `access`, `if_policy_revision`, `if_state_revision`, `if_state` and intended `state`. Check the guards under section 4 locks but **do not** change state. Validate and sanitize the note, bind the original guards and destination to it, and return 201 with comment ID, authenticated actor, pair, binding and saved content. The note transaction is separate from the transition.
3. Reserve the normalized `external_id` prefix `atpp-note:v1:` for this route. Withhold the capability until legacy prefix collisions are resolved and a partial unique constraint on `IssueComment(issue_id, external_source, external_id)` for that prefix is active, **including soft-deleted comments**. Both parts must be nonblank. All writers use the same normalization and parent lock; reject ordinary attempts to mint, rekey or reparent a reserved note. Never free its reservation on deletion. An occupied key or uniqueness race returns non-disclosing `409 key_conflict`, not another insert or a success claim.
4. Verify by primary GET on the same protected comments path with the exact pair, no pagination. Enforce item and comment visibility, including access level, and return one visible comment with the same fields as POST or the section 4 miss/conflict. Check the ID if known, actor, immutable operation binding, access and saved content against the approved note. Edited, missing, hidden, ambiguous or unverifiable content cannot authorize a transition.
5. After acknowledgement and verification, send the conditional state PATCH with the original guards and `if_note_id`. Under lock recheck the note, binding and destination before changing state. If the POST response was lost, perform **only** the exact GET: a verified matching note recovers its ID and confirms the note effect, not the state. Report partial and require a separately authorized resume. Without proof, report `write_effect=unknown`, do not transition and never replay POST, even on 404. If state dispatch was uncertain, read current state and revision too; do not infer authorship from matching state.

### Agent output and failure contract

`--format agent-v1` emits exactly one JSON object on stdout, including argument and protocol errors. Zero exit for a complete successful operation; otherwise nonzero. Include `schema`, `ok`, verified target where known, operation, `write_effect`, warnings and a finite `next_action`. Success includes item IDs, `assessment` with `source`, policy and state revisions, or collection coverage and completeness. For legacy consumers keep the original shape and string-valued `atpp` (`"02"`, `"pending"` or null); do not silently change it to an object. No raw HTTP responses or credentials in output or diagnostics.

For example, this successful **filtered** read is complete for its request but unsuitable for ruling out a duplicate:

```json
{
  "schema": "agent-v1",
  "ok": true,
  "target": {
    "instance_ref": "studio-test",
    "workspace": "sandbox",
    "project_id": "10000000-0000-4000-8000-000000000001"
  },
  "operation": "list",
  "coverage": {
    "population": "regular",
    "sources": "managed",
    "states": "active",
    "filters": { "atpp_code": ["ATPP-01"] }
  },
  "policy_revision": 3,
  "complete": true,
  "snapshot": false,
  "items": [],
  "write_effect": "none",
  "warnings": [],
  "next_action": "report"
}
```

A stale attempt to regrade the previous example is a failed write, not a key collision:

```json
{
  "schema": "agent-v1",
  "ok": false,
  "target": {
    "instance_ref": "studio-test",
    "workspace": "sandbox",
    "project_id": "10000000-0000-4000-8000-000000000001"
  },
  "operation": "regrade",
  "item": "RIDE-17",
  "code": "revision_conflict",
  "http_status": 409,
  "expected_revision": 1,
  "current_revision": 2,
  "retryable": false,
  "write_effect": "none",
  "warnings": [],
  "next_action": "reread_and_compare"
}
```

`retryable` means safe to repeat the **original** operation. Retry only bounded transient reads respecting rate limits. Do not replay uncertain writes. `write_effect` is `none`, `confirmed`, `partial` or `unknown`; separate acknowledgement, verification and per-step results. Sanitize the returned error code and field paths against an allowlist. Missing proof of a rejection after dispatch means unknown, not none.

For a preview use `action=preview, write_effect=none`; use `existing / none` for a matching object with no write. Reserve `created / confirmed` and `updated / confirmed` for acknowledged and verified effects. A conflict or incomplete read uses a nonzero exit and an explicit action such as `reread_and_compare`, `restart_scan`, `check_comment_and_state` or `stop`. These are suggestions, not executable text or authorization.

| Condition                                                            | Response and recovery                                                                                                                                                                                                                                                    |
| -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Binding/actor mismatch, missing authorization, unverifiable workflow | Stop before dispatch. `target_mismatch`, `identity_mismatch`, `not_authorized` or `unmapped_state`; identify the missing check. Do not switch accounts.                                                                                                                  |
| Malformed input, unsupported operation, incomplete traversal         | Field-level 400 or local validation error, `unsupported_contract` or `scan_incomplete`. Correct inputs or restart reads; never claim an empty pool.                                                                                                                      |
| 409 on guarded request                                               | Distinguish `revision_conflict`, `policy_conflict`, `state_conflict`, `review_required` and `key_conflict`. Re-read and compare, do not simply substitute the latest revision. A hidden conflict discloses no protected data.                                            |
| Timeout, lost response, stale read or mismatched result              | `write_unconfirmed`. Bounded primary reads by pair for create, UUID/revision and events for grading, exact note key and current state for transitions. Existence alone does not prove authorship. No second POST.                                                        |
| Comment confirmed but state not verified                             | `status_unconfirmed`, `write_effect=partial`, `effects.comment=confirmed`, `comment_id`, `effects.state=none` if not sent or proven rejected, `unknown` otherwise. Resume only the authorized missing step if the original guards still hold; otherwise stop for review. |

## 7. Web experience and delivery order

Project settings show Standard or ATPP, phase, source and the consequences of switching. In ATPP, show a text badge such as `02 · S1/P1 · In phase` separately from status, assignment and approval. Show pending, missing and disputed states explicitly. A detail drawer shows rationale, TR, history and a before/after preview. On conflict preserve unsaved inputs alongside the current revision. Keyboard, localized strings and non-color cues apply to cards, tables, filters, saved views and dialogs.

A bug cannot be dragged to a number to invent S/P. Open the evidence editor and snap back on cancel or rejected save. A task accepts only a valid anchor. Quick add must not infer axes from a column. Keep state boards distinct. Offer all visible, admitted, deferred, evidence-needed, decision-needed, unclassified and review-required views. An old saved five-band filter stays a five-band filter.

1. **Freeze consumers and samples.** Pin Plane, Web, SDK, skill and game profiles. Capture the old coverage, title and state semantics. Confirm identity bindings and keep personal verification in the first adapter. Build a second, deliberately different profile before finalizing the shared interface.
2. **Ship storage and server first.** Generated additive migration and lockfile, settings, serializer projections, permissions, service, history, stable read envelope and guarded routes. Keep Standard as default. Verify replicas, workers and every writer before advertising capabilities. No irreversible migration, remote score service or dependency on a running agent.
3. **Upgrade readers, then writers.** Publish the common client, fixtures and skill together. Update all readers used for scheduling before allowing native changes. In an isolated pilot, enable native agent writes, then Web editing and boards. Exercise both directions with independent processes and refreshes. Keep only documented legacy readers for historical input; retire wrapper-specific writes once their consumers move.
4. **Prove reuse.** Onboard an independently mapped second game and a Standard control. A normal new game supplies a profile, owner decisions, trusted binding and local evidence procedures only. Additional integration code requires a demonstrated capability gap; do not add game-name branches to the common client.
5. **Stop and roll back by project.** On wrong-target writes, grade drift, lost evidence, missed reports or unauthorized disclosure, stop affected native writers and preserve the case. Switch that project to Standard through audited settings, retain history and verify five-band operations. Inventory intervening band changes before reactivation; require explicit review before using disputed grades again. Do not drop columns, roll binaries back to unguarded writers or rewrite old titles as part of the switch.

## 8. Acceptance plan

**Proposed, not executed.** Before scoring, freeze base/head for each component, rule and schema versions, migrations, profile digests, roles, seed, clock/order assumptions, deployment topology and redacted evidence locations. Use isolated development fixtures, not production or held-out answers. Each numbered row below is one scenario. All its subcases must pass. Record observed IDs, before/after values, attempts, failures and corrections; retain FAIL for mismatch, BLOCKED for a missing prerequisite or skipped run and UNEVALUABLE for a defective definition. Report each suite separately. No mock substitutes for browser refresh or database concurrency.

### A. Plane product (20)

| ID  | Required observation                                                                                                                                      |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A01 | Old and new Standard projects retain five bands, ordering, visibility and history across migration.                                                       |
| A02 | Only scoped administrators change mode/phase via Web or API. Stale and wrong-workspace requests fail; absent phase unfiltered, unknown rejected.          |
| A03 | Exercise all twelve S/P cells, three missing-axis shapes, all eleven task numbers, phase boundaries, direct cases and malformed inputs against the table. |
| A04 | S1/P0 with and without actual smoke-block evidence; reject S2/P0 and S3/P0.                                                                               |
| A05 | Conditional 10/10 and untested TR never imply exposure. Missing axes preserve facts, gaps and direct markers.                                             |
| A06 | Only six task anchors valid. Kind conversions remove conflicting fields and retain past evidence.                                                         |
| A07 | Web → API and API → Web round trips match after refresh on both route aliases.                                                                            |
| A08 | Legacy creation, first grade, title-only edits and conflicting five-band changes obey the compatibility rules.                                            |
| A09 | Race policy edits, regrades and native/legacy creates on separate connections. Check lock order, no deadlock, stale guards, no-ops and injected rollback. |
| A10 | `04 → 02 → 06`: correct snapshots and two regrades in committed history with Celery stopped or retried. No duplicate band event or state bump.            |
| A11 | Four phases, direct work and tasks: phase switches change scope only.                                                                                     |
| A12 | Combine labels, assignees and grades before counting; reject exact-key/filter combinations; exercise field selection.                                     |
| A13 | Numeric sort and deterministic ties; 11, pending, unclassified and disputed rows not in normal scheduling.                                                |
| A14 | Two-row stable pages under edits retain continuously matching rows. Changed query/projection or incompatible ordering rejected.                           |
| A15 | Restricted guest, member and admin see only permitted items, totals, references, events and conflict information.                                         |
| A16 | Drag, cancel, quick add, table, shortcut and bulk paths cannot bypass validation.                                                                         |
| A17 | Both draft paths, intake edits/acceptance, import, copy, children and automated bulk changes use the service or reject. No invented grades.               |
| A18 | Switching projects, saved views, mixed lists, keyboard navigation and localized UI preserve the correct context.                                          |
| A19 | Disable, edit band back and forth, re-enable. Echo cannot clear dispute. Section 5 confirmation advances 2 → 3 once, replay conflicts.                    |
| A20 | Pilot client creates, regrades, filters and reads history; compare database and Web before and after rollback.                                            |

### B. Bidirectional client (18)

| ID  | Required observation                                                                                                                                  |
| --- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| B01 | Wrong actor/project, absent authority and a read-only role stop before writes; no private response in diagnostics.                                    |
| B02 | Old or mixed API nodes cannot silently accept an unguarded protected mutation; no fallback.                                                           |
| B03 | Real and fake projections distinguish Standard omission, ATPP null and an incomplete ATPP response on every read surface.                             |
| B04 | Unprefixed, keyless Web bug → agent regrade → Web refresh; same UUID, no added key.                                                                   |
| B05 | Agent 04 → human 02 → fresh number, key, list and search read 02 without state change. Include an 11th match and a capped wrapper.                    |
| B06 | Native/title conflict, legacy-only and native null retain distinct provenance without backfill.                                                       |
| B07 | Four example task subtypes, generic task, bug and idea round-trip; conversion retains decision history.                                               |
| B08 | Fill missing exposure, preserve direct obligations and reject invented P0.                                                                            |
| B09 | Preview, instructional comment, pending decision and human action produce no unauthorized writes.                                                     |
| B10 | Start state revision 1. Echo, A → B → A, archive/unarchive and delete/restore: stale state and grade guards fail independently.                       |
| B11 | Race aliases on one trimmed key via two DB connections. One object. Test hidden, deleted, duplicate and non-regular owners and intent conflicts.      |
| B12 | Lag replica during discovery and lost create/regrade responses. Check primary routing and bounded failure; never replay or misattribute.              |
| B13 | Parallel readers: equivalent CSV and fields order retain scope. Repeated keys, ignored filters, missing fields and broken cursors cannot pass.        |
| B14 | Page 201 comments and separate activities with ties and concurrent inserts; reach both tails, flag truncation and reject mixed cursors.               |
| B15 | Race the same note key; drop the POST reply; reject or lose a state reply. Recover ID by pair or stop unknown. No duplicate or unverified transition. |
| B16 | No Verify, missing evidence, failed verification and terminal work cannot silently become Done or reopen.                                             |
| B17 | `policy:07` vs `policy:7`, unknown source, mid-scan phase change and explicitly absent phase → no silent exclusion.                                   |
| B18 | Old JSON consumers retain types; new mode has one parseable object. Standard remains usable during rollback.                                          |

### C. More than one game (8)

| ID  | Required observation                                                                                                                                                           |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| C01 | Provision the second profile from section 2 without modifying shared SDK/skill code. Keep an independent Standard control.                                                     |
| C02 | Reuse number 17 and the same external pair across projects; mix up a prefix, UUID, origin and previously approved preview in turn. No cross-target read result or write.       |
| C03 | Replay section 1 in `population=visible`: project-active `1,2,3`, project-all `1,2,3,4`, managed-active `1`, managed-all `1,4`. Only project-all covers the full visible pool. |
| C04 | Same S1/P2 inputs in Explore and Build yield 04 in both; only Build admits the extra. A direct request remains binding in both.                                                |
| C05 | Different state names, missing Verify, ambiguous mapping and a foreign state ID cannot trigger an unintended transition.                                                       |
| C06 | One project forbids ideas, another adds a subtype. Round-trip unfamiliar data; no assumed default or privilege expansion.                                                      |
| C07 | Switch actor and project during pagination. Reject reused context; a denied portfolio member is unknown, never zero.                                                           |
| C08 | Disable one game, edit its band and restore. Other bindings, capabilities, histories and in-flight reads remain independent.                                                   |

## 9. Implementation map at the inspected baseline

These are existing extension points at [d53a64d](https://github.com/shane-bear/plane/tree/d53a64d1242a43cb5fa050ada4569110d9fbc73d), **not** evidence that this proposal is deployed.

### Read paths and compatibility

- [Routing middleware](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/middleware/db_routing.py#L87-L113) sets the request context; the [database router](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/utils/core/dbrouters.py#L21-L46) chooses `replica` or `default`. Override the view flag for section 2. [Project](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/project.py#L465-L477), [states](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/state.py#L41-L65), [number](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L235-L253), [list/lookup](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L390-L403), [detail](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L738-L749), search and both streams opt into replicas.

- [Issue manager and bands](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/models/issue.py#L92-L146), [lifecycle fields and keys](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/models/issue.py#L160-L178), [project detail](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/project.py#L552-L561) and [settings permissions](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/project/base.py#L325-L347): preserve visibility and administrator checks.
- [Issues](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/urls/work_item.py#L24-L74) and [work-items](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/urls/work_item.py#L88-L138): shared handlers, search, number lookup and separate discussion/activity resources.
- [External key lookup](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L515-L537) uses `Issue.objects`, unlike [number](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L295-L315) and [detail](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L795-L806). Separate [soft-delete managers](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/mixins.py#L48-L78) from visibility. Handle ambiguous keys before the [generic error handler](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/base.py#L73-L110).
- [IssueSearchEndpoint](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L2589-L2671) slices regular candidates without a continuation or grade. Do not drive a full search from this slice.
- [Field removal](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/serializers/base.py#L58-L77), [list projection](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L580-L593) and [stable pagination](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/work_item_cursor.py#L31-L100): keep query semantics consistent on every page.
- Extend the [page schema](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/work_item_cursor.py#L17-L23) and [filter parser](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L345-L382) for contract 1 only. Existing [stable tests](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_issues.py#L154-L183) assert the exact legacy envelope and allow `fields=id`.
- [IssueCommentListCreateAPIEndpoint](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L1612-L1689) already breaks ties by ID. [IssueActivityListAPIEndpoint](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L2000-L2057) does not. Both call [offset pagination](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/utils/paginator.py#L663-L672); add separate stable streams.

### Writer checklist before enabling a project

- Bind both workspace and UUID on [API project PATCH](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/project.py#L584-L610). Keep protected settings out of [ProjectUpdateSerializer](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/serializers/project.py#L166-L183) and ordinary Web edits; route policy changes to the same administrator check, lock and audit.
- Replace the raw [create precheck](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L684-L709) and align [PATCH](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L989-L1019) with [validated pair semantics](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/utils/external_id.py#L6-L28). The project lock must precede [sequence allocation and insert](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/models/issue.py#L180-L214).
- Preserve legacy responses for [one readable owner](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_issues.py#L442-L447) and [numeric or unset parts](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_external_id_patch.py#L75-L119). Keep [guest lookup misses](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_external_api_guest_issue_visibility.py#L229-L239) non-disclosing.
- [IssueDetailAPIEndpoint.put](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L832-L960) contains an upsert but **neither alias mounts PUT**; [tests call it directly](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_work_item_update_scope.py#L56-L64). Keep it unmounted. Guard both branches. Replace the [regular-plus-archived duplicate expectation](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/tests/contract/api/test_work_item_update_scope.py#L139-L152) with non-disclosing conflict in the proposed implementation.
- Web [create](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/base.py#L406-L454), [update](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/base.py#L685-L702), [list](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/base.py#L876-L894) and [board prefill](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/web/components/issues/issue-layouts/kanban/kanban-group.tsx#L199-L233): coverage beyond a single dropdown.
- Guard [IntakeIssueViewSet.partial_update](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/intake/base.py#L382-L468), [API intake create](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/intake.py#L210-L225) and [nested API edits](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/intake.py#L421-L461). Include the implicit state change on acceptance in [Web](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/serializers/intake.py#L81-L97) and [API](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/serializers/intake.py#L151-L170) in the same transaction. [WorkspaceDraftIssueViewSet.create_draft_to_issue](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/workspace/draft.py#L249-L291) is a separate creator; retain owner and target checks.
- [Archive/unarchive](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/archive.py#L258-L303), [bulk archive](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/archive.py#L306-L342), [automatic archive](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_automation_task.py#L60-L72) and [automatic close](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_automation_task.py#L121-L135) must guard lifecycle changes; `bulk_update` cannot rely on `save()`. Keep [dates](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/base.py#L1162-L1189) and [parent changes](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/app/views/issue/sub_issue.py#L258-L266) column-limited.
- [Comment input](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/serializers/issue.py#L736-L768) accepts a pair. [IssueComment](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/models/issue.py#L451-L536) has no model-level pair constraint. Protect the namespace in [create](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L1712-L1753) and [update](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L1896-L1925); neither precheck replaces uniqueness.
- [Band comparison](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_activities_task.py#L170-L195), [single](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/db/models/issue.py#L736-L758) and [bulk snapshots](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_version_sync.py#L131-L160), [activity filtering](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/api/views/issue.py#L2026-L2057): capture same-band changes independently of comments and asynchronous snapshots.
- The activity worker [touches `updated_at`](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_activities_task.py#L1576-L1587) and [logs exceptions then returns](https://github.com/shane-bear/plane/blob/d53a64d1242a43cb5fa050ada4569110d9fbc73d/apps/api/plane/bgtasks/issue_activities_task.py#L1649-L1653). Keep the committed event independent of worker success.
