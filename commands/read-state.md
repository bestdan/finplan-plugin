---
description: Read FinPlan user state from a local JSON file using targeted jq queries to minimize token usage
allowed-tools:
  - Bash(jq *)
  - Bash(python3 *scripts/finplan.py *)
argument-hint: [section] [file-path]
---

# Read Financial Plan State

Read the user's financial plan state from the local JSON file with minimal token usage.

## State file location

Look for `*_finplan_state.json` or `finplan_state.json` in the current working directory. If multiple matches exist, use the most recently modified one.

## Check the file first

Before the first read of a session, run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py check-saved <state file>`. It compares the file with the copy `finplan.py save` keeps of what it last wrote (`<state file>.last-saved.json`).

- `data.status` is `match` or `no_record` (a file that predates the copy, or was never saved here): carry on. Neither is a change.
- `changed`, with exit code 3: the file was **changed outside FinPlan since the last save**. Stop, and show the user `data.changes`, each a JSON Pointer with the old and new value, for example `/accounts/6/balance_cents` from `29630000` to `1200000`. A value that looks like dollars in a `*_cents` field is the usual slip. Do not read from the file as though it were right, and do not fix it with a shell. Offer the user two ways out: send the file through `manage_state` and save it with `/finplan:save-state`, which accepts the edit, or restore the last-saved document with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py check-saved <state file> --restore`, which keeps the edited file as `<state file>.bak` and reports `data.status` `restored`. Restore only once the user has chosen it.

## Arguments

`$ARGUMENTS` controls what section to read:

| Argument           | What to return                                                                |
| ------------------ | ----------------------------------------------------------------------------- |
| _(empty)_          | Full state JSON                                                               |
| `person`           | Just the `person` object (including spouse and dependents)                    |
| `accounts`         | Just the `accounts` array                                                     |
| `goals`            | Just the `goals` array                                                        |
| `account <id>`     | Single account matching the given account_id                                  |
| `goal <id>`        | Single goal matching the given id                                             |
| `tax`              | Just the `tax_profile` object                                                 |
| `summary`          | A compact summary: person name/age, account names+balances, goal names+status |
| `sections <a,b,…>` | Multiple top-level sections in one object (e.g. `sections accounts,goals`)    |
| `balances-by-type` | Derived: total `balance_cents` + account count grouped by `account_type`      |
| `goals-by-status`  | Derived: goal count + summed `current_balance_cents` grouped by `status`      |
| `net-worth`        | Derived: financial-assets / real-estate / liabilities rollup + net worth      |
| `projection-input` | Derived: per account, the `run_projection` input slice (see below)            |

## Default file path

`./finplan_state.json` (override by passing a file path as the last argument)

## How to use

Based on `$ARGUMENTS`, run the appropriate `jq` command:

| Argument               | jq command                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| _(empty)_ or `summary` | `jq '{person_dob: .person.date_of_birth, income_cents: .person.annual_pretax_income_cents, marital_status: .person.marital_status, employment: .person.employment_status, zipcode: .person.zipcode, num_accounts: (.accounts \| length), account_types: [.accounts[] \| {account_id, account_type, balance_cents}], num_goals: (.goals \| length), goal_names: [.goals[] \| {id, name, goal_type}], created_at, last_updated}' FILE` |
| `person`               | `jq '.person' FILE`                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `accounts`             | `jq '.accounts' FILE`                                                                                                                                                                                                                                                                                                                                                                                                                |
| `goals`                | `jq '.goals' FILE`                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `tax`                  | `jq '.tax_profile' FILE`                                                                                                                                                                                                                                                                                                                                                                                                             |
| `account <id>`         | `jq '.accounts[] \| select(.account_id == "<id>")' FILE`                                                                                                                                                                                                                                                                                                                                                                             |
| `goal <id>`            | `jq '.goals[] \| select(.id == "<id>")' FILE`                                                                                                                                                                                                                                                                                                                                                                                        |

Where `FILE` is the state file path (default: `./finplan_state.json`).

## Multi-section fetch

Return several top-level sections in a single object instead of one call per
section. Pass the requested keys as a comma-separated list (any top-level key:
`person`, `accounts`, `goals`, `income_streams`, `expenses`, `tax_profile`, …).
Unknown keys are silently omitted rather than erroring.

```
jq --arg sections "accounts,goals" 'with_entries(select(.key as $k | ($sections | split(",") | map(gsub("^\\s+|\\s+$";""))) | index($k)))' FILE
```

Substitute the requested sections for `accounts,goals`. Example result shape:
`{"accounts": [...], "goals": [...]}`.

## Derived views (aggregations)

These compute rollups the agent would otherwise hand-roll after pulling whole
arrays. Each returns only the aggregated numbers, so the full document never
enters context. All amounts are integer cents.

| Argument           | jq command                                                                                                                                                                                |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `balances-by-type` | `jq '[.accounts[] \| {account_type, balance_cents}] \| group_by(.account_type) \| map({account_type: .[0].account_type, total_cents: (map(.balance_cents) \| add), count: length})' FILE` |
| `goals-by-status`  | `jq '[.goals[] \| {status, current_balance_cents}] \| group_by(.status) \| map({status: .[0].status, count: length, total_current_cents: (map(.current_balance_cents) \| add)})' FILE`    |
| `net-worth`        | (see the multi-line command below — it classifies each `account_type` into financial-asset / real-estate / liability and computes net worth)                                              |

The `net-worth` rollup classifies each account by `account_type`, mirroring
`finplan_core`'s asset/real-estate/liability taxonomy (liabilities are stored as
positive magnitudes and **subtracted**; net worth = financial assets + real
estate − liabilities):

```
jq '
  # Liability list mirrors finplan_core AccountCategory.LIABILITY (accounts/categories.py).
  # Keep in sync: a new liability AccountType added to core must be added here, or it
  # will fall through to "financial_asset" and inflate net worth.
  def category:
    if . == "real_estate" then "real_estate"
    elif IN("mortgage","credit_card","student_loan","auto_loan","personal_loan","other_loan") then "liability"
    else "financial_asset" end;
  [.accounts[] | {cat: (.account_type | category), balance_cents}]
  | { financial_assets_cents: (map(select(.cat=="financial_asset").balance_cents) | add // 0),
      real_estate_cents:      (map(select(.cat=="real_estate").balance_cents) | add // 0),
      liabilities_cents:      (map(select(.cat=="liability").balance_cents) | add // 0) }
  | . + {net_worth_cents: (.financial_assets_cents + .real_estate_cents - .liabilities_cents)}
' FILE
```

Where `FILE` is the state file path (default: `./finplan_state.json`).

## Projection-input extract

`projection-input` returns, per projectable account, the `run_projection` parameters
the state holds, plus the fields that identify the account and its `allocation`, so the
full document stays out of context. Each entry's `run_projection` object is handable to
the tool as-is once you add the return assumptions, which the state does not carry; the
entry's `allocation` is what picks them. Several entries' `run_projection` objects, each
with its return assumptions added, go into `run_projections` as its `projections`
array. Real-estate and liability accounts are projected by nothing and come back under
`skipped_accounts`, as `project_plan` reports them.

`$horizon` below is the `time_horizon_months` for every account, at most 1,200. Two things the
`jq` form cannot do are worth the dispatcher instead: dating each account's horizon from its
linked goal's `target_date`, and refusing the extract when an account it would project is
earmarked to a goal the document does not contain, or to one more than 1,200 months away,
which it names. It refuses a `--horizon-months` above 1,200 too. A stale earmark on a skipped
real-estate or liability account, or on an account outside the `--goal`/`--account`
slice, does not block it. It emits the same shape, with a `horizon_basis` on
each entry and the caveats in `warnings`, and it keeps the document out of context the
same way. `--goal` and `--account` are exclusive, and `--account` may be repeated:

```
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py projection-input --state FILE [--goal GOAL_ID | --account ACCOUNT_ID ...] [--horizon-months N] [--as-of YYYY-MM-DD]
```

<!-- BEGIN REFERENCE: jq projection-input -->

```
jq --arg as_of "$(date +%F)" --argjson horizon 360 '
  # Real estate plus every liability AccountType. The same set lives in four places:
  # finplan_core AccountCategory (accounts/categories.py), finplan.py
  # _NON_PROJECTED_ACCOUNT_TYPES, the net-worth rollup above, and here. Keep them in
  # sync — a liability missing here is handed to run_projection as a compounding asset.
  def projected:
    (.account_type | IN("real_estate","mortgage","credit_card","student_loan","auto_loan","personal_loan","other_loan")) | not;
  { as_of: $as_of,
    accounts: [ .accounts[] | select(projected) | {
        account_id, name, account_type, goal_id, allocation,
        horizon_basis: "option",
        run_projection: {
          initial_balance_cents: .balance_cents,
          # Both pin forms, scalar first: an account carries at most one, and reading
          # only the scalar reports a scheduled pin as zero. A schedule that ended
          # before as_of contributes nothing, and an amount_steps entry already in force
          # replaces the base. A schedule window, annual_growth_rate, real_terms frame and
          # later steps are otherwise lost in one constant figure.
          monthly_contribution_cents: (.monthly_contribution_cents // (.contribution_schedule | if . == null then null elif ((.end_date // "")[:10]) as $e | ($e != "" and $e < $as_of) then 0 else ([$as_of, (.start_date // "")[:10]] | max) as $on | (([.amount_steps[]? | select(.effective_date <= $on)] | max_by(.effective_date) | .amount_cents) // .monthly_amount_cents) end) // 0),
          time_horizon_months: $horizon } } ],
    skipped_accounts: [ .accounts[] | select(projected | not) | {account_id, account_type} ],
    # Present for shape. The caveats belong here — a flattened schedule, a goal whose
    # target_date has passed — and only the dispatcher form computes them.
    warnings: [] }
' FILE
```

<!-- END REFERENCE: jq projection-input -->

## Important

- If the file does not exist, tell the user no state file was found and suggest creating one with `manage_state(action="create")` and saving it with `/finplan:save-state`.
- Always use `jq` — never use `cat` or the Read tool on the state file, to avoid loading the full JSON into context.
- For the `summary` query, present the results in a readable format to the user.
