---
description: Guided interview to set up your complete financial profile, accounts, and goals from scratch
allowed-tools:
  - Bash(jq *)
  - Bash(python3 *scripts/finplan.py *)
  - Bash(echo *)
  - Bash(curl *)
  - Bash(mkdir *)
  - Skill(finplan)
  - Skill(finplan:login)
  - Skill(finplan:read-state)
  - Skill(finplan:save-state)
  - Skill(finplan:profile)
  - Skill(finplan:accounts)
  - Skill(finplan:goals)
---

# Financial Setup Interview

Walk the user through a complete financial profile setup in a guided, conversational interview. This creates their profile, adds accounts, and sets up goals — everything needed for projections.

## Step 0: Authentication & environment

Run these checks before starting the interview. These ensure the MCP server is reachable and the user's environment is ready.

### 0a. Login / API key

Run `/finplan:login` to check authentication. This verifies whether the user has an API key set and guides them through creating one if not. **Do not skip this step** — users don't know they need to authenticate before setup begins.

### 0b. Working directory

Ask the user if they'd like to set up a dedicated directory for their financial planning files. Suggest something like `~/finances` or `~/finplan`. This is where their state file and any generated dashboards will live.

If they agree, create the directory and cd into it:

```bash
mkdir -p ~/finances
```

Then tell them: "I'll save your financial data here. In future sessions, start Claude Code from this directory (or cd into it) so your state file is found automatically."

If they prefer the current directory, that's fine — just note where the state file will be saved.

### 0c. Wake up the MCP server

The FinPlan MCP server may be sleeping if it hasn't been used recently. Call `ping()` to wake it up before the interview begins. This is a zero-parameter tool that returns server status, version, and whether the request is authenticated.

If the call fails with a connection error or the tools aren't found, wait 5-10 seconds and retry once. The server typically wakes up within a few seconds. If it still fails after a retry, tell the user: "The FinPlan server is starting up — this can take up to 30 seconds on first use. Let me try again." and retry once more.

If tools are still not found after 3 attempts, run `/finplan:diagnose` to identify the specific issue (server down, auth failure, or MCP connection not established).

If `ping()` returns `authenticated: false` and the user set a key in step 0a, the key may not have taken effect yet. Tell the user to restart Claude Code so the MCP server picks up the updated `.mcp.json`.

### 0d. Enable auto-update

Tell the user: "I recommend enabling auto-update so you always have the latest version of the FinPlan plugin. Go to `/plugin` → Marketplaces tab → finplan-plugin → Enable auto-update."

This is a recommendation, not a blocker — continue with the interview regardless.

## Before the interview

Check for an existing state file using `/finplan:read-state`. If one exists, show a summary and ask the user if they want to:

- **Start fresh** — Create a new state (existing file will be overwritten)
- **Update existing** — Suggest `/finplan:checkup` instead for reviewing and updating

If no state file exists, proceed with the interview.

## Interview flow

Run through each section conversationally. Ask questions naturally, confirm answers, and save state after each section. Don't dump all questions at once — go section by section.

### Section 1: Personal profile

Collect the following information:

1. **Birth year and month** — "What year and month were you born?" (e.g., "March 1985"). Use the 15th of the month as the day when constructing the YYYY-MM-DD for tools (e.g., "1985-03-15"). Do NOT ask for the exact day — it doesn't materially affect projections.
2. **Employment status** — "What's your current employment situation?" (employed, self_employed, retired, etc.)
3. **Annual pretax income** — "What's your annual income before taxes?"
4. **Marital status** — "Are you married, single, ...?"
5. **Zipcode** — "What's your zip code?" (for state tax estimates)
6. **Dependents** — "Do you have any dependents (children, etc.)?" Get count and ages if possible.

If married, also collect for spouse:

- Name, birth year and month, employment status, annual pretax income

After collecting:

1. Call `manage_state(action="create", person_json={...})` with all person fields
2. Call `/finplan:save-state` immediately
3. Confirm: "Great, I've set up your profile. Here's what I have:" and display a summary

### Section 2: Accounts

Transition: "Now let's add your financial accounts. We'll go through them one at a time."

Walk through common account types by asking about each category:

1. **Retirement accounts** — "Do you have any retirement accounts? (401(k), IRA, Roth IRA, etc.)"
   - For each: type, balance, allocation, employer name, is current employer (for 401k)
   - If 401k: "Does your employer offer a match?" (note for later)
2. **Savings & checking** — "How about savings or checking accounts you'd like to track?"
3. **Investment accounts** — "Any taxable brokerage or investment accounts?"
4. **Tax-advantaged** — "Do you have an HSA or 529 education savings plan?"
5. **Real estate** — "Do you own any property?" (home value, mortgage)

For each account the user mentions:

1. Call `create_account(...)` with appropriate parameters
2. Call `manage_state(action="update_account", <state_json or state_ref: see Saving changes>, account_json=<result["account"]>)`
3. Call `/finplan:save-state`

After all accounts: "Here's your complete account summary:" and show the table with totals.

Ask: "Are there any other accounts I missed, or shall we move on to goals?"

### Section 3: Goals

Transition: "Now let's set up your financial goals. I'll suggest some based on your profile."

**Suggest goals based on the profile:**

- **Everyone**: Emergency fund (if no liquid savings goal), retirement
- **If has dependents**: Education fund per child
- **If no home ownership**: Home down payment (ask if interested)
- **If income allows**: Additional goals (major purchase, vacation, etc.)

Present suggestions: "Based on your profile, here are some goals to consider:"

1. **Emergency Fund** — "You should have 3-6 months of expenses set aside. What are your monthly expenses?"
2. **Retirement** — "When would you like to retire? What annual spending do you envision?"
3. **Education** (per dependent) — "For [child], do you want to save for college? Public or private?"
4. **Home Down Payment** (if relevant) — "Are you saving for a home purchase?"
5. **Other** — "Any other big financial goals? (vehicle, wedding, renovation, business, etc.)"

For each goal the user wants:

1. Collect goal-specific details (see `/finplan:goals` for per-type guidance)
2. Call `create_goal(...)` with parameters
3. Call `manage_state(action="update_goal", <state_json or state_ref: see Saving changes>, goal_json=<result["goal"]>)`
4. Call `/finplan:save-state`
5. Call `required_monthly_cashflow(...)` to show what's needed

After all goals: show summary of all goals with required contributions.

### Section 4: Wrap-up

After all sections are complete:

1. Display a comprehensive summary:
   - Profile overview (name/age, income, family)
   - Account totals by category
   - Goals with monthly contribution requirements
   - Total monthly savings needed across all goals
2. Compare total contributions needed vs income to flag if the plan is realistic
3. Suggest next steps:
   - "Run `/finplan:projection-dashboard` to see how your plan projects over time"
   - "Use `/finplan:checkup` periodically to review and update your plan"
   - "Ask me about specific topics like Social Security estimates, tax planning, or mortgage analysis"

## Saving changes

Every `manage_state` call in this command is one guarded edit:

1. For `manage_state(action="create")` skip this step: there is no file yet to check or hash. Before any other call, run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py check-saved <state file>` and, on `changed`, follow the skill's outside-edit steps before going on; then record the state file's hash: `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py hash <state file>`, or reuse the `metadata.result_hash` the previous save printed.
2. Call `manage_state` with the file's current state, by ref where you can, so the plan does not pass through your context. For `manage_state(action="create")` skip these bullets: there is no file yet to take a ref of (see the note after them).
   - Run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py ref <state file>`. If it exits 0, pass its `data.state_ref` and no `state_json`: it names exactly what the file holds now. If its `data.installed` is true, the server migrated the file on upload and the file was rewritten, so use its `metadata.result_hash` as the hash from step 1. If it fails with `fpt_unavailable` (no `fpt` with `ref` is installed), don't run it again this session. On any failure, use the next bullet.
   - Otherwise, if the last save of this file in this session saved a response that carried a `state_ref`, and step 1 found the file unchanged since that save, pass that `state_ref` and no `state_json`. Otherwise pass `state_json` exactly as it is on disk: load it with `jq -c . <state file>` and pass that output unchanged. read-state's jq-only rule governs display and queries, not this. A retyped or trimmed `state_json` drops fields, and the save then refuses with a hash mismatch.
   - If a call with `state_ref` fails with `state_ref_expired`, run `finplan.py ref <state file> --rejected <that ref>` once and redo the call with the ref it prints. If that fails too, redo the call with `state_json` loaded as above.

   For `manage_state(action="create")` there is no file yet: pass no `state_json`. On every call, `create` included, also pass `full_document: "download"`: a response that carries the whole document then arrives as a `urls.data` download that `/finplan:save-state` installs without the document entering your context. Delta responses are unchanged.
3. Call `/finplan:save-state` with no argument (its argument is a file path, not a hash). It passes the hash you recorded to `finplan.py save` as `--expect-hash` and writes the file through it. Never write the state file yourself.

## Important

- **Save after every change** — Call `/finplan:save-state` after each `manage_state` call.
- **Be conversational** — Don't present a wall of questions. Go section by section, confirming as you go.
- **Use sensible defaults** — If unsure about emergency fund size, suggest 6 months. Never let a missing number stall setup: fill a reasonable placeholder, name it as one, and move on.
- **Allocation placeholders are placeholders, not advice** — Ask what the user actually holds. If they don't know, put in an age-typical split (see `/finplan:accounts`) so setup can continue, and tell them it's a placeholder to correct later — not a view on what they should hold. FinPlan models the impact of an allocation; it never recommends one, and it knows nothing about specific funds or tickers.
- **Convert units** — User speaks in dollars, tools use cents. User says "age 65", tools need a date.
- **Don't overwhelm** — If the user seems unsure about goals, start with just emergency fund and retirement. Others can be added later.
- **Calculate ages** — Use date_of_birth and today's date to compute current age and target dates from retirement ages.
