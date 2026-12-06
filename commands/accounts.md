---
description: View and manage your financial accounts (balances, allocations, add/update accounts)
allowed-tools:
  - Bash(jq *)
  - Bash(python3 *scripts/finplan.py *)
  - Skill(finplan)
  - Skill(finplan:read-state)
  - Skill(finplan:save-state)
argument-hint: [view | add | update <account-id>]
---

# Financial Accounts

View and manage the user's financial accounts.

## Step 1: Load current state

Use `/finplan:read-state accounts` to load accounts from the local state file. Also load the person profile with `/finplan:read-state person` to get owner IDs for new accounts.

If no state file exists, inform the user and suggest running `/finplan:setup` first to create a profile.

## Step 2: Display accounts

Present all accounts in a summary table:

| Column     | Source                                                                     |
| ---------- | -------------------------------------------------------------------------- |
| Name       | `name` or generated from account_type + institution                        |
| Type       | `account_type` formatted (e.g., `traditional_401k` → "Traditional 401(k)") |
| Balance    | `balance_cents` formatted as $XXX,XXX.XX                                   |
| Allocation | `stocks_pct / bonds_pct / cash_pct` (e.g., "60/30/10")                     |
| Tax        | `tax_treatment` formatted                                                  |

Show a total balance row at the bottom summing all account balances.

If `$ARGUMENTS` is `view` or empty, stop here after displaying accounts.

## Step 3a: Add a new account

If `$ARGUMENTS` is `add`, walk the user through creating a new account:

1. **Account type** — Present the common types grouped by category:
   - _Retirement_: `traditional_401k`, `roth_401k`, `traditional_ira`, `roth_ira`, `sep_ira`
   - _Tax-advantaged_: `hsa`, `plan_529`
   - _Taxable_: `taxable_brokerage`, `taxable_savings`, `taxable_checking`, `taxable_money_market`, `taxable_cd`
   - _Real estate_: `real_estate`, `mortgage`
   - _Other_: `ibonds`, `crypto_exchange`
2. **Balance** — Current balance in dollars (convert to cents)
3. **Allocation** — Asset-class percentages (must sum to 100): stocks, bonds, cash, and where relevant crypto, real estate, other. Ask what the account actually holds. FinPlan is asset-class only, so if the user names a fund, ask them for its rough asset-class breakdown rather than guessing at one.

   If they don't have the real numbers to hand, **don't send them off to find a statement** — drop in a typical placeholder so they can keep going, and say plainly that it's a placeholder to be corrected later, not a suggestion of what they should hold:

   - Retirement (young): 80/15/5
   - Retirement (near retirement): 60/30/10
   - HSA: 60/30/10
   - 529: 70/20/10
   - Savings/checking/CD/money market: 0/0/100 (structural — these types are cash-only, not a placeholder)

   Phrase it as _"I'll put 80/15/5 in as a placeholder so we can move on — swap in your real split whenever you have it, and the projection will update"_, never as _"you should hold 80/15/5."_ Flag any placeholder again in the summary so it doesn't quietly harden into a fact.
4. **Name** — Human-readable name (optional, suggest a default)
5. **Institution** — Financial institution (optional)
6. **Is current employer** — For 401k types only

Then:

1. Call `create_account(...)` with the collected parameters and `ownership_json={"ownership_type": "individual", "owner_ids": [<person_id>]}`
2. Call `manage_state(action="update_account", <state_json or state_ref: see Saving changes>, account_json=<result["account"]>)`
3. Call `/finplan:save-state`
4. Display the newly added account and updated totals

## Step 3b: Update an existing account

If `$ARGUMENTS` starts with `update`, extract the account ID and load that specific account with `/finplan:read-state account <id>`.

Display the current account details and ask what the user wants to update:

- **Balance** — New current balance
- **Allocation** — New asset-class split (stocks, bonds, cash, crypto, real estate, other)
- **Name** — Rename the account
- **Institution** — Update institution

To update, use `create_account(...)` with the full set of updated parameters, then:

1. Call `manage_state(action="update_account", <state_json or state_ref: see Saving changes>, account_json=<updated_account>)`
2. Call `/finplan:save-state`
3. Confirm the changes

## Saving changes

Every `manage_state` call in this command is one guarded edit:

1. Before the call, run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py check-saved <state file>` and, on `changed`, follow the skill's outside-edit steps before going on; then record the state file's hash: `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py hash <state file>`, or reuse the `metadata.result_hash` the previous save printed.
2. Call `manage_state` with the file's current state, by ref where you can, so the plan does not pass through your context:
   - Run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py ref <state file>`. If it exits 0, pass its `data.state_ref` and no `state_json`: it names exactly what the file holds now. If its `data.installed` is true, the server migrated the file on upload and the file was rewritten, so use its `metadata.result_hash` as the hash from step 1. If it fails with `fpt_unavailable` (no `fpt` with `ref` is installed), don't run it again this session. On any failure, use the next bullet.
   - Otherwise, if the last save of this file in this session saved a response that carried a `state_ref`, and step 1 found the file unchanged since that save, pass that `state_ref` and no `state_json`. Otherwise pass `state_json` exactly as it is on disk: load it with `jq -c . <state file>` and pass that output unchanged. read-state's jq-only rule governs display and queries, not this. A retyped or trimmed `state_json` drops fields, and the save then refuses with a hash mismatch.
   - If a call with `state_ref` fails with `state_ref_expired`, run `finplan.py ref <state file> --rejected <that ref>` once and redo the call with the ref it prints. If that fails too, redo the call with `state_json` loaded as above.

   Also pass `full_document: "download"`: a response that carries the whole document then arrives as a `urls.data` download that `/finplan:save-state` installs without the document entering your context. Delta responses are unchanged.
3. Call `/finplan:save-state` with no argument (its argument is a file path, not a hash). It passes the hash you recorded to `finplan.py save` as `--expect-hash` and writes the file through it. Never write the state file yourself.

## Important

- Always display monetary values formatted as dollars (divide cents by 100).
- When the user provides dollar amounts, convert to cents (multiply by 100) before calling tools.
- Allocation percentages must sum to exactly 100. Validate before calling tools.
- For 401k accounts, ask about employer match — note that employer match is configured separately via employer match tools, but it's a good prompt to help the user set it up.
- Group accounts by type when displaying (retirement, taxable, etc.) for readability.
