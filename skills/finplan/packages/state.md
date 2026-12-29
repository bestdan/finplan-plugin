# Profile & State Tools

Person profiles and user state management.

Persistence (save/load) is handled client-side via slash commands (`/finplan:read-state`, `/finplan:save-state`), not by the MCP server. These commands are bundled with the FinPlan plugin.

**Reading efficiently:** `/finplan:read-state` reads via targeted `jq` so the full document never enters context. Beyond single sections it supports **multi-section fetch** (`sections accounts,goals` → one object) and **derived rollups** — `balances-by-type`, `goals-by-status`, and `net-worth` (financial-assets / real-estate / liabilities). Prefer these over pulling whole `accounts`/`goals` arrays to compute a total by hand.

**State-ref reuse:** A tool response may include a `state_ref` (`st_…`) for its canonical state document. Pass it back as `state_ref`, or as `base.state_ref` for scenario tools, instead of inlining the full state again. Refs have an approximately 60-minute sliding TTL that refreshes on each successful use. If a call returns `state_ref_expired`, re-send the full `state_json` in that same call. For the state file itself, `finplan.py ref <state file>` prints a live `data.state_ref` for exactly what the file holds, uploading it through `fpt` (0.4.x, signed in) only when no ref is cached; after `state_ref_expired`, add `--rejected <ref>`. If it fails (`fpt_unavailable`, not signed in, server unreachable), pass `state_json`; after `fpt_unavailable`, don't run it again this session.

<!-- BEGIN GENERATED: tool-index state -->

## Tool index: state

| Tool                    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | Parameters                                                                                                                                                                                                                                                                                                                                  |
| ----------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `describe_state_schema` | Return the JSON Schema for a finplan_state document, including every nested $def (PeriodRate/ReturnPeriod rate types and enums such as property_type) plus the schema fingerprint. Fetch it once to author a valid state in a single pass instead of discovering required fields from validation errors.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | (no parameters)                                                                                                                                                                                                                                                                                                                             |
| `get_sample_profile`    | Load the Larsons fictional demo household (finplan_state document) via the file-response URL pattern, without the JSON entering context.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | (no parameters)                                                                                                                                                                                                                                                                                                                             |
| `manage_state`          | Manage user state: create and modify financial profiles (person, accounts, goals, income, expenses). update_account can earmark an account to a goal via goal_id and surfaces dangling/orphaned earmark warnings; update_income_stream backs a goal with income via goal_id + funding_role (contribution or offset, with an optional allocation slice), confirms the link, and warns when clearing one leaves the goal with no account or income backing; a goal is backed by a linked account or a linked income stream, and adding a goal via update_goal with no backing establishes a backing account (auto-creates a provisional savings account for dedicated-savings goals, or offers eligible accounts to link for retirement/education). update_goal also returns suggested_income_sources (Social Security, pension and annuity offsets for retirement, a salary contribution for dedicated-savings goals) with the existing streams that could be linked, without creating or linking anything. Account payloads are validated against the Account schema before they are persisted. New goals and changed goal dates must keep the target date and final payout within 1,200 months of today. | action (create\|update_account\|update_goal\|update_person\|update_income_stream\|update_expense\|update_notes), state_json?, state_ref?, person_json?, spouse_json?, account_json?, goal_json?, income_stream_json?, expense_json?, notes_json?, account_id?, goal_id?, income_stream_id?, expense_id?, return_full_state?, full_document? |
| `migrate_state`         | Upgrade a finplan_state document to the current schema once and return it as a downloadable file (urls.data) plus a compact summary, never inline. Re-stamps kind and schema_fingerprint so the persisted document stops re-migrating on every build_snapshot. Persist the download via /finplan:save-state; subsequent builds then report migrated: false.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | state_json                                                                                                                                                                                                                                                                                                                                  |

<!-- END GENERATED: tool-index state -->

<!-- BEGIN GENERATED: tool-index sync -->

## Tool index: sync

| Tool                      | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                         | Parameters                                                                                                                                                         |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `complete_synced_account` | Complete a held-back mortgage/real-estate account (needs_manual_input from reconcile_with_monarch) with user-supplied loan terms / property details plus ownership, then write it carrying source provenance. Re-identifies the candidate from the fresh Monarch pull by external_id; a no-op when already linked, not in the pull, or no longer held back; missing terms reported pending, never partially written. confirm=False previews; confirm=True persists. | monarch_accounts_json, external_id, ownership_json, mortgage_terms_json?, property_details_json?, state_json\|state_path\|state_ref, system?, confirm?, synced_on? |
| `exclude_account`         | Record external accounts as knowingly excluded from the modeled state (batch): write each {external_id, label, reason, last_seen_balance_cents?} onto UserState.excluded_external_accounts so snapshots surface 'seen in Monarch, not modeled' and a later reconcile stops re-proposing it. Idempotent (re-excluding a key refreshes its record).                                                                                                                   | exclusions, state_json\|state_path\|state_ref, system?                                                                                                             |
| `link_account`            | Persist external-sync crosswalk links onto FinPlan accounts (batch): set or extend each account's AccountSource (system + external_ids) so a Monarch↔FinPlan link is confirmed once and every later sync matches on external_id. Idempotent; many-to-one (several source ids → one FinPlan account).                                                                                                                                                                | links, state_json\|state_path\|state_ref, system?                                                                                                                  |
| `reconcile_with_monarch`  | Reconcile a Monarch account pull against FinPlan state: dry-run the diff (matched balance deltas, only-in-Monarch adds, only-in-FinPlan accounts, held-back items) then, on confirm, apply the matched deltas honoring each account's sync_policy (live overwrite, estimate flagged-noisy, manual skipped) and persist a new state. Idempotent re-sync via the persisted crosswalk.                                                                                 | monarch_accounts_json, state_json\|state_path\|state_ref, confirm?, synced_on?                                                                                     |
| `unlink_account`          | Remove some or all external-sync crosswalk links from a FinPlan account: drop the given external_ids (or clear the account's AccountSource entirely). Scoped to one source system.                                                                                                                                                                                                                                                                                  | finplan_account_id, state_json\|state_path\|state_ref, external_ids?, system?                                                                                      |

<!-- END GENERATED: tool-index sync -->

## Tool notes

### manage_state

**Response shape:** `action="create"` returns the full UserState JSON (plus `success`, `message`, `state_hash`). The `update_*` actions return a **compact delta by default** — only the changed section plus a verification hash — instead of echoing the whole document back on every edit:

```json
{
  "success": true,
  "message": "...",
  "action": "update_account",
  "changed": { "section": "accounts", "item": { "...": "the changed entity" } },
  "state_hash": "sha256:...",
  "last_updated": "YYYY-MM-DD"
}
```

You already hold the full state (you passed it in as `state_json`). To rebuild the document, apply `changed.item` to the section named in `changed.section`: for list sections (`accounts`, `goals`, `income_streams`, `expenses`) update-or-append by id (`account_id` for accounts; `id` for the rest); for `person` replace `.person`. A `remove_*` response carries only the removed item's id as `changed.item` (`{"account_id": "…"}` or `{"id": "…"}`): delete that item instead. `/finplan:save-state` does this for you, through [`finplan.py save`](#saving-with-finplanpy-save). `state_hash` is a SHA-256 over the resulting full document so you can verify the rebuild. Pass `return_full_state=true` to get the full UserState returned inline instead; every mutating action honors it, and `create` ignores it.

**Inputs:**

- `state_json` is required for every action except `create`.
- Each action has its own payload: `person_json` (create, update_person), `spouse_json` (set_spouse), `account_json`, `goal_json`, `income_stream_json`, `expense_json` (the matching `update_*`). Each `create_*` tool's result field is what goes in; see the [mutation sequence](#how-to-integrate-accounts-and-goals).
- The `remove_*` actions take the id of the thing to remove: `account_id`, `goal_id`, `income_stream_id`, `expense_id`.
- `person_json` carries `date_of_birth` (YYYY-MM-DD), `employment_status`, `annual_pretax_income_cents`, `marital_status`, `zipcode`, optionally `number_of_dependents`. For computed income tax it may carry `filing_status`, `residence_state` (two-letter code) and `residence_locality` (such as `"nyc"`), each null to derive (the locality is never derived; see [projection.md](projection.md#project_plan)), and `covered_by_workplace_plan` (true/false, whether a retirement plan at work covers them; it can limit the IRA deduction). It may also carry `pia_cents_today_dollars` and `pia_source`, supplied together: `estimate_social_security_pia_from_earnings_record` returns both, under the keys `pia_cents_today_dollars` and `source`.
- `spouse_json` takes the same fields as a person, the PIA pair included; spousal and survivor benefits are computed against the spouse's own PIA. Unlike `person_json`, it fully **replaces** the stored spouse: one that omits the PIA pair or `covered_by_workplace_plan` drops it, so carry them forward when editing a saved spouse. Omitting `id` keeps the existing spouse's id; pass an explicit `id` to swap in a different person.

**Actions:**

- **update_account** — If the account has an `account_id` matching an existing account, it replaces it; otherwise adds new. Refuses (error `"Missing beneficiary"`) to add a `plan_529`, or move one off beneficiary ownership, unless `ownership_type` is `"beneficiary"`; a saved 529 that already lacked a beneficiary stays editable.
- **update_goal** — If the goal has an `id` matching an existing goal, it replaces it; otherwise adds new. A goal is backed by **≥1 linked account OR ≥1 linked income stream** — a goal already backed on either channel establishes nothing and gets no warning. **Adding a new goal with no backing establishes a backing account** (its funded amount is account-derived): dedicated-savings types (emergency fund, vacation, …) auto-create a provisional Taxable Savings account linked to the goal (returned as `provisional_account` with `assumptions` to confirm; an auto-create returns the full document, not a delta); retirement/education and ambiguous types instead return `eligible_accounts` to link plus a `warnings` entry that the goal has no backing (account or income). A multi-owner household defers the auto-create with a `warnings` entry + `candidate_owner_ids`. Editing an existing goal that is still unbacked re-runs establishment too, but only auto-creates an account when the edit changed the goal's type into a dedicated-savings (auto-create) type; a routine edit of an unbacked goal returns a `warnings` entry instead.
  - For a new goal or a change to its dates, the target date and final payout must be within 1,200 months of today. A saved goal beyond the limit can still be edited with its dates intact, or corrected to fit.
- **update_income_stream** — Replace by matching `id`; otherwise add new. **Back a goal with this income** by setting `goal_id` plus `funding_role` — `contribution` (accumulates toward the goal) or `offset` (reduces its spend-phase withdrawals, e.g. Social Security against a retirement drawdown) — optionally pinning the slice with `allocation_amount_cents` **or** `allocation_percentage` (at most one, contribution only; an offset carrying either is rejected, and leaving both unset means the whole stream backs the goal, unsliced). The payload replaces the whole stream, so resend `goal_id` to keep an existing link and omit it to clear one (the linkage keys are pruned). A link comes back as `income_link`: `{goal_id, goal_name, funding_role, allocation_basis (amount|percentage|unspecified|none), backing_after}`. Unlike an account earmark, an income link is a slice and never feeds the goal's funded amount, so `warnings` flags a stream pointing at a missing goal (dangling) and a cleared link only when it leaves the goal with **no account and no income** backing.
- **remove_income_stream** — Never cascades; removing a stream that backed a goal reports the same `warnings` entry as clearing its link, and only when the goal is left with **no account and no income** backing.
- **update_expense** — Replace by matching `id`; otherwise add new.
- **update_person** — `person_json` carries only the fields to change.
- **set_spouse** — The primary person must be married; setting a spouse on a non-married person returns a structured "Only married persons can have spouse information" validation error and leaves state unchanged. Omitting the spouse's `id` keeps the existing id, so editing spouse fields never changes identity and never orphans accounts that reference it.
- **clear_spouse** — Idempotent (clearing when there is no spouse still succeeds); does not cascade to the spouse's linked accounts.

### describe_state_schema

Fetch it **once** to author a valid state in a single pass, instead of discovering required fields by submitting and reading validation errors. Every nested shape is under `json_schema["$defs"]`. The result is static for a given server version and safe to cache; `schema_fingerprint` identifies the schema version a document must match.

### Dated cashflows

Money that arrives, stops or changes on a known date has a typed field. Put it there, never in `notes`: projections ignore `notes`, so a date written there has no effect.

| Case                                          | Field (links to its full shape)                                                                                                                     | Frame                                                 |
| --------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| A bonus or other one-off sum paid into a goal | goal [`deposit_schedule`](goals.md#create_goal)                                                                                                     | nominal (face value on that date)                     |
| A goal contribution that runs for a window    | goal [`contribution_schedule`](goals.md#create_goal)                                                                                                | nominal, or today's dollars when `real_terms` is true |
| A contribution that changes on a date         | `amount_steps` in the goal's [`contribution_schedule`](goals.md#create_goal) or the account's [`contribution_schedule`](accounts.md#create_account) | the schedule's own `real_terms`                       |
| A raise, or an expense that changes on a date | income stream or expense [`amount_steps`](budget.md#dated-amount-changes-amount_steps)                                                              | the item's own `price_level`                          |

A tax-savings goal funded at $1,293/mo from Sep 2026 through Apr 2027, plus two $10,800 bonus deposits, and a salary that rises to $209,000 on 2026-10-02:

```jsonc
// goal
"contribution_schedule": {"monthly_amount_cents": 129300, "start_date": "2026-09-01", "end_date": "2027-04-30"},
"deposit_schedule": [{"deposit_date": "2026-10-31", "amount_cents": 1080000},
                     {"deposit_date": "2027-01-31", "amount_cents": 1080000}]

// income stream, frequency "annual", price_level "nominal"
"amount_cents": 19500000,
"amount_steps": [{"effective_date": "2026-10-02", "amount_cents": 20900000}]
```

- **Enter a bonus once.** A bonus paid into a goal is either a goal `deposit_schedule` entry or income (a `one_time` income stream, optionally linked to the goal with `goal_id` and `funding_role`), not both. Entering it both ways puts the same dollars in the plan twice.
- `contribution_schedule` replaces `contribution_amount_cents` and `contribution_percentage`: a goal with a `contribution_schedule` carries neither scalar.
- Projections skip a deposit dated before today (it is already in the balance), and list in `schedule_warnings` any deposit, or a `contribution_schedule` start or step, beyond the projection's horizon.
- Each field's full shape and rules are in [goals.md](goals.md#create_goal) (the two goal fields), [accounts.md](accounts.md#create_account) (the account's `contribution_schedule`) and [budget.md](budget.md#dated-amount-changes-amount_steps) (income stream and expense `amount_steps`).

### get_sample_profile

Returns a `FileResponse` (the state at `urls.data`, a schema + jq examples at `urls.schema`), so the state document never enters context. `note` flags the data as fictional. Never merge this document into a real user's state.

### migrate_state

An unstamped or stale document makes every `build_snapshot` re-migrate it. This runs the shared ingest path once and returns a download, never the full document inline. The migrated document is at `urls.data` and its hash is `content_hash`: persist it with `/finplan:save-state`, which saves it through `finplan.py save --from-url` without the document entering context. Subsequent `build_snapshot` calls then report `migrated: false`. An error envelope with structured `errors` comes back when the document cannot validate.

## Monarch sync tools

The sync tools take the state as exactly one of `state_json`, `state_ref` (`state_path` is local transport only and not accepted on the hosted server). `system` (on `link_account`, `unlink_account`, `exclude_account`, and `complete_synced_account`) defaults to `monarch`, and `synced_on` (YYYY-MM-DD, on `reconcile_with_monarch` and `complete_synced_account`) defaults to today. Tools that persist return a new `state_ref`, which passes the new state to the next tool, and the same state as a `urls.data` download with its `content_hash`. Save that with `/finplan:save-state`, which installs it through `finplan.py save --from-url`; never rebuild the state from the response yourself. An `unlink_account` that changed nothing returns no download, because there is nothing new to save.

### link_account

Confirms a Monarch↔FinPlan link **once**, so every later sync matches deterministically on `external_id`. Batch and many-to-one (several source ids onto one FinPlan account); appending an already-linked id is a no-op. The whole batch fails (nothing persisted) if any `finplan_account_id` is unknown, if an id is already linked to a different account, or if the account is already linked to a different `system`.

### unlink_account

With `external_ids`, only those ids are removed; omitting them clears the account's link entirely. A no-op (wrong system, or ids not present) succeeds without churning state.

### reconcile_with_monarch

Reports four buckets: `matched` balance deltas, `only_in_monarch` (READY adds with no FinPlan link), `only_in_finplan` (accounts no candidate carried — reported, never touched), and `held_back` (items the gate couldn't accept, e.g. an unmodeled mortgage — surfaced, never dropped). With `confirm=False` (default) it writes nothing and returns an `apply_preview`; with `confirm=True` it applies the matched deltas per each account's `sync_policy` (`live` overwritten, `estimate` overwritten but flagged noisy, `manual` skipped), persists, and returns the `apply_report`. A re-run dry run after a confirm shows no residual drift on the applied accounts (idempotent).

### exclude_account

Use it when an `only_in_monarch` (or held-back) account is one the user deliberately won't model — a mortgage, a spouse's account, an extra card. Each exclusion is keyed on `(system, external_id)`, so every snapshot/check-in surfaces "seen in Monarch, not modeled" and a later `reconcile_with_monarch` stops re-proposing it. Idempotent: re-excluding the same key refreshes its record.

### complete_synced_account

Completes a held-back account (`needs_manual_input` in `reconcile_with_monarch`'s `held_back` bucket) with the loan terms / property details and ownership the source omits. The candidate is re-identified from the fresh `monarch_accounts_json` by `external_id` (never a stale copy). `ownership_json` is required; `mortgage_terms_json` is required for a `mortgage` and `property_details_json` for a `real_estate` account, in the same shape as `create_account`. A mortgage missing its terms (or real estate missing its details) is reported pending, never partially written. It is a no-op (writes nothing) when the id is already linked, knowingly excluded, not in the latest pull, or not held back anymore. `confirm=False` (default) returns an `account_preview` and writes nothing; `confirm=True` appends the account and persists.

## Typical workflow

1. `/finplan:read-state` to load existing state from local file (or skip if starting fresh)
2. `manage_state` with `action: "create"` and `person_json` to set up the profile, then `/finplan:save-state`
3. Integrate each account, goal, income stream, and expense with the [mutation sequence](#how-to-integrate-accounts-and-goals) below
4. `/finplan:read-state` to resume in future sessions

## State Persistence Rules

**CRITICAL**: Save the user state file after EVERY change using `/finplan:save-state`. The local state file is the source of truth.

### When to save

Call `/finplan:save-state` immediately after:

- Creating a new user state
- Adding or updating an account in the state (via `action="update_account"`)
- Adding or updating a goal in the state (via `action="update_goal"`)
- Adding or updating an income stream in the state (via `action="update_income_stream"`)
- Adding or updating an expense in the state (via `action="update_expense"`)
- Updating person information (via `action="update_person"`)
- Setting or clearing the spouse (via `action="set_spouse"` / `action="clear_spouse"`)
- Removing an account, goal, income stream or expense (via the `remove_*` actions)
- Any sync tool that changed the state: `link_account`, `unlink_account`, `exclude_account`, a confirmed `reconcile_with_monarch` or `complete_synced_account`
- Any time the user provides new financial information

### Saving with `finplan.py save`

`finplan.py save`, from the helper script that ships with the Claude Code plugin (`${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py`), merges a `manage_state` response into the local state file and writes it only if the result reproduces the response's `state_hash`. It handles every response shape: an `update_*` delta, a `remove_*` delta, a person change (`update_person`, `set_spouse`, `clear_spouse`), and a full document (`create`, `return_full_state`, a migrated input, an edit that moves a goal's derived balance). `apply-delta` is an older name for the same command. When the `fpt` CLI is installed at a version the plugin supports, `finplan.py save` runs `fpt save` in its place; the arguments, output and exit codes are the same either way, so nothing here changes.

```bash
H=$(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py hash <name>_finplan_state.json)   # before the manage_state call
# ... call manage_state, write its response to response.json ...
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py save --state <name>_finplan_state.json --response response.json --expect-hash "$H" [--dry-run]

# create (no state file yet): no hash to record, so no flag
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py save --state <name>_finplan_state.json --response response.json

# a full document served as a download (urls.data): no response file
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py save --state <name>_finplan_state.json --from-url <urls.data> --state-hash <content_hash> --expect-hash "$H"
```

- **Downloads (`--from-url`):** `manage_state` with `full_document: "download"`, and `migrate_state` always, return a full document as `urls.data` plus `content_hash` instead of inline. Pass both to `save` in place of `--response`; never download the document into context or write it yourself. `save` fetches it only from the FinPlan server's `/files/` (or a local server's download directory, `FINPLAN_DATA_DIR`), refuses any other URL, follows no redirect, checks the hash, and installs it with the same stale-write guard. A hosted-server link lasts 15 minutes and can be fetched once (a local server's download file stays readable for about an hour): a network failure exits 6, an HTTP error (an expired or already-fetched link) exits 7, and either way nothing is written and the fix is to redo the tool call, not the save. A retried save whose result the file already holds succeeds without downloading again.

- **Outside edits:** `save` keeps a copy of what it wrote as `<file>.last-saved.json` (the bytes written, so keys FinPlan does not define are in it too and never read as a change). `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py check-saved <file>` compares the file with it and prints one envelope: `data.status` is `match`, `no_record` (no copy: a file that predates it or was never saved here, which is not a change) or `changed`. `changed` exits 3 and lists up to 20 `data.changes`, each a JSON Pointer with `before` and `after` values, and `data.more_changes` counts the rest. Run it before reading the state file and before recording its hash for an edit. On `changed`, tell the user the file was changed outside FinPlan since the last save, show the changes, and let them choose: send the file through `manage_state` and save the result (that makes the file the new record), or restore the last-saved document with `check-saved <file> --restore` (it reports `restored`, and the edited file is kept as `<file>.bak`). A hook denies Write and Edit on the state file, but a shell edit is not blocked: this check is how one gets seen. A save run by an older `fpt` writes no copy, so `finplan.py` records the file after it.
- **Stale writes:** a response can verify and still be stale, computed against a file that has changed since. So when the state file exists, `--expect-hash` is required: the file's hash recorded **before** the `manage_state` call, from `finplan.py hash` or the `result_hash` the previous save printed. The file is replaced only if it still has that hash. For `create` (no file yet) leave the flag off; the file must still be absent when the new one is installed. Both checks run under a per-file lock (`<file>.lock`, left in place). On a conflict the file is left untouched, the response is kept as `<file>.pending.json`, and `save` exits 3 with `error: stale_write`: re-read the state file and redo the edit against it. Do not write the state file directly, and do not copy the pending response over it.
- **The response file:** write the response unedited with the Write tool, to a new file named after its `state_hash`, so no save reads an earlier one; `/finplan:save-state` gives the path. Do not pass the JSON through a shell heredoc or `echo`: Claude Code's Bash check refuses commands that mix braces and quotes.
- **`--out`:** the stale-write guard checks the file being written, so with `--out` it checks the `--out` destination, not `--state`. `--state` is covered only by the `state_hash` check on the rebuilt document.
- **Notes, and keys FinPlan does not keep:** the user's commentary has fields the server keeps: on an account, goal, income stream or expense, `notes` (a narrative string) and `field_notes` (strings keyed by the field they explain, such as `{"balance": "rounded"}`), set on the item's own payload. Unlike `goal_id`, which an omitted key clears, an `update_*` payload that leaves either key out keeps the stored value, and `null` clears it. On the plan, `notes` (any JSON), replaced whole by `manage_state` with `action="update_notes"` and `notes_json` (`{}` clears it), which always returns the full document. Projections read none of them. Any other key of the state file's own (a top-level `_notes`, an account's `balance_note`) can never round-trip: move it into those fields. A full-document save that lacks keys the state file holds would delete them, so it exits 2 with `error: dropped_keys`, naming them in `dropped_keys`, and writes nothing. A delta save over such a file exits 3 with `hash_mismatch`, and names the keys too when removing them reproduces the hash. Either way, redoing the edit will not help: stop and tell the user which keys they are. Pass `--allow-dropped-keys` only once the user has said those keys may go; the save then deletes them and lists them in `warnings`.
- **Duplicate delivery:** a response whose result the file already holds succeeds without writing (`data.duplicate: true`, `change: unchanged`).
- **Backup:** a successful write keeps the replaced file as `<file>.bak` (one version). The new file is written through a unique temporary file in the same directory and renamed into place, so an interrupted save leaves the previous file intact. The new file carries the server's `last_updated`, so the bytes written are the bytes verified.
- **Permissions:** the state file and its `.bak` are written readable and writable by their owner only (mode `0600`), whatever mode the file had before. A state file holds a household's whole financial plan.
- **Removals** delete the one item with the response's id. If the state file holds no item with that id, or more than one, the file is not the document the server edited: it exits with the validation code and writes nothing.
- **Output:** standard output carries one JSON object and nothing else. `data` names the `action`, the `change` (`added`, `updated`, `removed`, `replaced`, or `unchanged` for a duplicate), the `section`, the `item_id`, the `path` and whether it was `written`. `metadata` carries `input_hash` (the state file before the save; `null` when the file was absent or could not be read as a JSON object), `result_hash` (the server's `state_hash`) and the server's `warnings`.
- **Errors** go to standard error as one JSON object: `error`, `exit_code`, `message`, `source` (the response or the state file), a JSON Pointer `pointer` to the field at fault, a `hint` saying what to change, and, where they apply, these fields, each with one meaning in every error that carries it:
  - `section`: the section `changed.section` named; `allowed_sections`: the sections a delta may change; `expected_section`: the section a removal must change.
  - `id_key`: the section's id field (`account_id`, `id`); `id`: the id a removal targets; `item`: the response's `changed.item`; `match_count`: how many state-file entries carry that id.
  - `expected_hash`: the hash the save required (`null` when it required no file); `found_hash`: the hash it found (`null` when there was no file). On `hash_mismatch` they are the server's `state_hash` and the rebuilt document's; on `stale_write`, the `--expect-hash` and the file's.
  - `pending`: where the response was kept (`null` if it could not be); `url`: the `--from-url` value; `http_status`: the status the download got; `server_message`: the response's `message`; `dropped_keys`: JSON Pointers to the state-file keys the server does not keep, in the file's order (on `dropped_keys`, and on a `hash_mismatch` they explain).

  On any error the state file is unchanged. Do not write the state file by hand to get around one.
- **`--dry-run`** verifies everything, adds the item that would change to `data.item` (the removed item, for a removal), and writes nothing.

**Exit codes.** One table for `finplan.py` and the `fpt` CLI that takes its commands over; branch on the code, not the text. Codes 5–7 are reserved for the commands that call the server.

| Code | Meaning                                                                                                                                                                   |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0    | Success                                                                                                                                                                   |
| 1    | Internal error (an uncaught exception; a bug)                                                                                                                             |
| 2    | Validation: bad arguments, a malformed response or state file, a removal with a missing/ambiguous target, or a full document that would delete the file's own keys        |
| 3    | Hash mismatch or stale write: the document does not match `state_hash`, or the file changed since `--expect-hash` was recorded; nothing was written (`error` names which) |
| 4    | Local I/O: a file could not be read or written                                                                                                                            |
| 5    | Authentication (reserved)                                                                                                                                                 |
| 6    | Network (reserved)                                                                                                                                                        |
| 7    | Server error (reserved)                                                                                                                                                   |

### How to integrate accounts and goals

Every object a `create_*` tool returns is lost until it is integrated into state. For each one:

1. **Create** — call the `create_*` tool.
2. **Integrate** — call `manage_state` with the matching `update_*` action, your current full state as `state_json`, and the created object under its key:

   | Create with            | `action`                 | Pass the created object as                       |
   | ---------------------- | ------------------------ | ------------------------------------------------ |
   | `create_account`       | `"update_account"`       | `account_json` ← its `account` field             |
   | `create_goal`          | `"update_goal"`          | `goal_json` ← its `goal` field                   |
   | `create_income_stream` | `"update_income_stream"` | `income_stream_json` ← its `income_stream` field |
   | `create_expense`       | `"update_expense"`       | `expense_json` ← its `expense` field             |

3. **Save** — call `/finplan:save-state` with no argument; it passes the hash recorded before step 2 to `finplan.py save` as `--expect-hash`. It applies the response with [`finplan.py save`](#saving-with-finplanpy-save), whether it is a delta or a full document; do not rebuild the state yourself. The next object's `state_json` is the saved file.

For example, integrating a new account — `manage_state` with these arguments:

```json
{
  "action": "update_account",
  "state_json": { "...": "your current full state" },
  "account_json": { "...": "the account field from create_account" }
}
```

### Common mistakes

1. **Creating accounts/goals/income/expenses without adding to state** - They will be lost
2. **Forgetting to save after changes** - Changes won't persist between sessions. Always call `/finplan:save-state`.
3. **Saving only at the end** - If session ends early, data is lost
