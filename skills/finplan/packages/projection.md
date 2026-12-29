# Projection Tools

Project investment growth with uncertainty using an exact formula or a Monte Carlo simulation.

**Terminology:**

- **Constant-return mode**: Input mode where you provide fixed `expected_annual_return` and `annual_volatility`
- **Timeline mode**: Input mode where you provide time-varying returns via `return_distribution_timeline` (glide paths)
- **Projection methods**: Computation approaches (`auto` = the formula where it is exact, otherwise a simulation; `closed_form` = the formula; `monte_carlo` = a simulation; `fixed` = one path of fixed returns)

<!-- BEGIN GENERATED: tool-index projection -->

## Tool index

| Tool                                  | Description                                                                                                                                                                            | Parameters                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `compare_pension_lump_sum_to_annuity` | Compare a pension lump sum with its monthly payments: the implied discount rate, break-even age, and, given an assumed return, when the invested lump sum runs out or what it ends at. | lump_sum_cents, monthly_payment_cents, current_age, horizon_age, cola_rate?, survivor_horizon_age?, survivor_benefit_fraction?, expected_annual_return?                                                                                                                                                                                                                                                                                                                                                        |
| `compare_return_assumptions`          | Compare market outcomes under conservative, moderate, and aggressive return assumptions over up to 2,400 months.                                                                       | initial_balance_cents, time_horizon_months?, inflation?                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `project_plan`                        | Project a whole household plan from UserState: per-account projections aggregated into one after-tax outcome, with each year's income tax computed and taken off the surplus.          | state_json\|state_ref, time_horizon_months?, assumptions_preset?, inflation?, marginal_ordinary_rate?, ltcg_rate?, percentiles?, method?, iterations?, seed?, invest_residual_surplus?, compute_income_tax?                                                                                                                                                                                                                                                                                                    |
| `run_projection`                      | Run a financial projection with constant or time-varying returns, up to 1,200 months, 10,000 paths and nine percentiles.                                                               | initial_balance_cents, expected_annual_return?, annual_volatility?, time_horizon_months?, return_distribution_timeline?, monthly_contribution_cents?, contribution_timeline?, retirement_month?, retirement_withdrawal_cents?, retirement_income_cents?, monthly_contribution_price_level?, retirement_withdrawal_price_level?, retirement_income_price_level?, cashflows?, method?, iterations?, seed?, cumulative_volatility?, fees?, inflation?, percentiles?, summary_only?, target_depletion_probability? |
| `run_projections`                     | Batch run_projection: run independent projections in one call, up to 1,200 months per entry. Each entry waits for its own shared projection slot.                                      | projections[{initial_balance_cents, expected_annual_return?, ...}]                                                                                                                                                                                                                                                                                                                                                                                                                                             |

<!-- END GENERATED: tool-index projection -->

## Tool notes

### run_projection

**Choose one input mode.** Each projection supports up to 1,200 months and 1,200 entries per monthly list. Projection tools share two slots per server process, so a call may wait. Each batch entry takes its own slot.

1. **Constant returns** — `expected_annual_return` (0.07 = 7%), `annual_volatility` (0.15 = 15%), and `time_horizon_months` (required in this mode).
2. **Time-varying returns** — `return_distribution_timeline` with monthly entries for glide paths: `{"month": 1, "return": 0.07, "volatility": 0.15}` (1-indexed, sequential). The time horizon is derived from the timeline length.

`inflation` (default 0.025; 0 gives nominal dollars) and `percentiles` (default [10, 25, 50, 75, 90]) apply to both modes, and so does `fees`.

**Contribution inputs.** Retirement withdrawals and income are in today's dollars and rise with `inflation`, unless `retirement_withdrawal_price_level` or `retirement_income_price_level` is `"nominal"` (fixed dollars). Set income to `"nominal"` for a pension with no cost-of-living increase. Other amounts are fixed in dollars, so when `inflation` > 0 they buy less every year: at 2.5%, $5,000 in month 360 buys what about $2,400 buys today. Set `monthly_contribution_price_level` to `"real"` if saving keeps up with prices. To mix fixed and rising amounts, such as a mortgage beside rising living costs, use `cashflows`. The reply's `summary` says which amounts rose.

- `monthly_contribution_cents` is a constant monthly contribution (default 0); negative means withdrawal, but for living costs use `retirement_month`, because this amount is fixed in dollars by default and so understates the chance of running out. In retirement mode it is the pre-retirement (accumulation) contribution. It is mutually exclusive with `contribution_timeline`.
- `contribution_timeline` is `{month, contribution_cents}` per month (1-indexed, sequential, one entry per month of the horizon; negative means withdrawal). It is mutually exclusive with `monthly_contribution_cents`, `retirement_month` and `cashflows`.
- `retirement_month` is the 1-indexed month at which contributions flip to withdrawals, in a single call. It is mutually exclusive with `contribution_timeline`. `retirement_withdrawal_cents` (gross monthly, >= 0) and `retirement_income_cents` (monthly income such as Social Security offsetting the withdrawal, >= 0) both default to 0 and both require it.
- `cashflows` adds any number of amounts, for a plan where some rise and some are fixed, or where one starts, changes or ends partway. Each entry has a `kind` (`"contribution"`, `"withdrawal"` or `"income"`), a required `price_level`, an optional `name`, and either `amount_steps` (each amount holds until the next step; 0 stops it) or `monthly_amounts_cents` (one number for every month of the horizon). A mortgage paid off after 10 years: `{"name": "mortgage", "kind": "withdrawal", "price_level": "nominal", "amount_steps": [{"month": 1, "amount_cents": 200000}, {"month": 121, "amount_cents": 0}]}`. Months count from the projection start, and `"real"` amounts are in today's dollars whenever they start. An amount that changes by a set rate takes `annual_growth_rate`: `0.03` for saving that goes up 3% a year, `0.02` for a pension with a 2% yearly increase. That is one raise a year, counted from the latest step. On a `"real"` amount that is on top of inflation, so don't use it to keep up with prices. A step can also change the amount by a share in place of a new amount: `{"month": 181, "delta_pct": -0.2}` is 20% less than it had grown to. `retirement_month` does not affect entries, so end a contribution with a 0 step at retirement. They add to the single amounts, so don't state an amount in both: a mortgage paid from salary starts at `retirement_month`, because the contribution is what is saved after paying it. Mutually exclusive with `contribution_timeline`.

**Other inputs:**

- `method` is `"auto"` (default), `"closed_form"`, `"monte_carlo"`, or `"fixed"`. Leave it out unless the user asks for a specific method: `auto` uses the exact formula when no money moves in or out, and simulates otherwise. `closed_form` rejects contributions, withdrawals and fixed-dollar fees unless volatility is zero, and `fixed` requires zero volatility. See [Projection Methods](reference-data.md#projection-methods).
- `iterations` and `seed` apply only to `method="monte_carlo"`. Without `iterations`, a simulation runs 8,192 paths. `seed` pins the draw, and omitting it uses a fixed default. `summary.outputs.method` says which method ran, `iterations` how many paths it simulated (`null` if none), and `fallback_reason` why `auto` did not use the formula.
- `cumulative_volatility` applies to `method="auto"` and `"closed_form"`. True (default) compounds volatility cumulatively (scales with sqrt(T)), widening percentile spreads as the horizon grows. False uses average per-period volatility (roughly constant spreads) and the formula even for a projection with cashflows, where it is less accurate in the tails.
- `fees` is stackable, e.g. `[{"type": "flat_percent", "annual_rate": 0.005}]` (percent of AUM) or `[{"type": "flat_dollar", "annual_amount_cents": 500000}]` (fixed dollars/year). A `flat_dollar` fee also takes `price_level`: `"nominal"` (default) is an unindexed contract amount, so its real cost falls as prices rise; `"real"` is a today's-dollars amount that tracks inflation and holds its purchasing power. Two `flat_dollar` fees in different price levels are rejected — they sum into one rail, which carries one frame.
- `summary_only=true` skips the per-month time-series data file and returns only the inline summary (`final_balance_percentiles` plus scalar metadata). Use it for headline-only reads such as per-account breakdown tables, to avoid a file artifact per call. Default false keeps the full timeline.

The response is described under [Working with file-based responses](#working-with-file-based-responses). All monetary values are in **cents**.

**Depletion.** `summary.outputs.depletion` (also on `projection_result`) says how often and when the money runs out. A path depletes in the first month an outflow could not be funded.

- `probability` is the share of all paths that depleted; `never_depleted_share` is the rest. `depleted_paths` / `total_paths` are the counts.
- `month_percentiles` (`p10`, `p50`, ...: the requested percentiles) is the depletion month, counted from the projection start (month 1 is the first month), over the **depleted paths only**. `year_percentiles` is the same in years (month / 12, one decimal). Both are empty when no path depleted. For the age at depletion, add the person's current age to the year.
- `null` unless `outputs.method` is `monte_carlo`: the other methods sample no paths.
- Balances are floored at zero, so a balance percentile of 0 does not by itself give the depletion probability. Read `depletion` for that.
- `summary` ends with a one-line depletion clause when it was computed.

**Safe withdrawal.** Pass `target_depletion_probability` (e.g. `0.1`) to answer "how much can I spend?". `summary.outputs.safe_withdrawal` then holds the largest constant monthly withdrawal, in today's dollars, whose sampled depletion probability over the horizon is at or below the target. It is an added output: the projection itself still runs on your own inputs, and the field is `null` when the target is omitted.

- With `retirement_month`, the solved amount plays the role of `retirement_withdrawal_cents`: it is taken from that month on, with the accumulation contributions before it and `retirement_income_cents` after it kept. Otherwise it replaces `monthly_contribution_cents` from month 1. Either way it is on top of `cashflows`, so leave the spending you want solved out of that list. `solves_for` and `withdrawal_start_month` say which.
- `monthly_withdrawal_cents` and `annual_withdrawal_cents` (12x) are the amount; `withdrawal_rate` is the annual amount as a share of the starting balance (`null` for a zero balance); `achieved_depletion_probability` is the probability at that amount.
- The amount rises with inflation, so it compares directly with `retirement_withdrawal_cents` at its default. **Don't compare it with a withdrawal that is fixed in dollars** (price level `"nominal"`, a negative `monthly_contribution_cents` at its default, or a timeline): when `inflation` > 0, a larger fixed withdrawal can show a lower chance of running out.
- `target_met` is false, with an amount of 0, when the other cashflows alone already deplete more often than the target.
- Not combinable with `contribution_timeline`. Always sampled, so a path-dependent fee is rejected when a target is passed.
- The solve draws its own fixed sample of 8192 paths (`total_paths`) and ignores `method`, `iterations` and `seed`. Its `achieved_depletion_probability` is for the solved withdrawal, so don't compare it with `depletion`, which is for the projection's own inputs.
- This is the modeled sustainable amount under the stated return assumptions, not a recommendation to spend it.

### run_projections

Use this instead of N serial `run_projection` calls whenever you have several same-shape, independent projections (a per-account retirement breakdown, one chart series per allocation, etc.). Each `projections` entry is a `run_projection` parameter object: at minimum `{initial_balance_cents}` plus either constant-return params or a `return_distribution_timeline`.

Up to 50 projections per call. `projections` in the response holds one result per input entry, **in the same order**. A malformed entry yields a per-entry `{success: false, error, message}` in its slot without failing the others. Each result carries the same `depletion` as `run_projection`, and an entry may pass `target_depletion_probability` to get its own `safe_withdrawal`.

### compare_return_assumptions

Compares conservative (5%/8%), moderate (7%/15%), and aggressive (9%/22%) return assumptions. `time_horizon_months` defaults to 360. `inflation` defaults to 0.025; when > 0, results are in today's purchasing power, and 0 gives nominal dollars.

### project_plan

Supply either the full `state_json` or a live `state_ref`; inline state takes precedence. The response returns `summary.inputs.base_state_ref`, reusable as `state_ref` while live. Refs have an approximately 60-minute sliding TTL that refreshes on each use; on `state_ref_expired`, re-send the full `state_json` in that same call.

- Liability and real-estate accounts are reported under `skipped_accounts`, not projected.
- Each account's after-tax figure is a full-liquidation haircut: its projected balance scaled by that account's withdrawal tax treatment, as if the whole balance were cashed out in that month. It is not a tax on withdrawals as they happen.
- Defaults: `time_horizon_months` 360; `assumptions_preset` `"standard"` (or `"conservative"`, `"optimistic"`); `inflation` 0.025 (when > 0, values are in today's purchasing power; 0 gives nominal dollars); `marginal_ordinary_rate` 0.22 and `ltcg_rate` 0.15 for after-tax values; `method` `"auto"`, which picks the formula or a simulation for each account (or `"monte_carlo"`). `iterations` and `seed` work as in [run_projection](#run_projection).
- `invest_residual_surplus` (default true) invests the household surplus left over after account contribution pins across the remaining accounts by balance. Set false to hold the leftover out of the plan.
- Accounts are projected independently and aggregated by summing matching percentiles (a perfectly-correlated / comonotonic assumption), surfaced in the response `assumptions` block.
- Each `per_account` entry's `method` and `iterations` say what ran for that account, and `summary.outputs.methods_used` lists every method the plan used. **Depletion is per account** too: each entry carries `depletion`, shaped as in [run_projection](#run_projection) (`null` unless it was simulated). There is no household-level depletion figure: summed percentiles carry no joint per-path data, so "when does the household run out" cannot be read from them.
- An account contribution pin (a current-employer 401(k)'s employee deferral) is honored first. A configured `employer_match` on that plan is computed on the employee contribution and the household's annual W-2 compensation and routed on top (reported per account as `monthly_employer_match_cents`; each month counts only the salary and bonus active then, by date or by age), so employer money compounds instead of being folded into one undifferentiated surplus.

**Income tax is computed by default.** For each calendar year, federal (with NIIT and Additional Medicare), state, local, and employee FICA plus self-employment tax are computed from the income streams, pre-tax 401(k) deferrals, pinned traditional IRA contributions, mortgages and `deductible_as` expenses, and subtracted from the surplus before it is invested. The surplus is therefore after tax, which lowers projected balances for any plan with taxable income.

- **Inputs come from the state**, set with `manage_state`: the person's `filing_status`, `residence_state`, `residence_locality` and `covered_by_workplace_plan` (`update_person`; `set_spouse` for the spouse's), an income stream's `earner_person_id`, and an expense's `deductible_as`. `create_income_stream` and `create_expense` also take the last two. Unset, filing status derives from `marital_status` and dependents, and the state from the ZIP; the locality is never derived. The notes name each assumption.
- **Traditional IRA contributions** are deducted only when pinned with a `contribution_schedule`, up to the person's earnings and the 219(g) income limits. The limits depend on whether a retirement plan at work covers the person or their spouse. Unset, `covered_by_workplace_plan` is inferred as true from a current-employer 401(k) or a pinned contribution to a 401(k), SEP or SIMPLE IRA. Without either, when the answer would change the deduction, **nothing is deducted** and a note asks for it: ask the user (Form W-2 box 13, "Retirement plan"), set true or false, and project again.
- **It replaces hand-entered `TAXES` expenses**, except one marked `deductible_as: "property_tax"`, and the notes name each one replaced. Pass `compute_income_tax: false` to keep your own figure and invest the pre-tax surplus.
- **No tax when no profile resolves.** With an unreadable person, or `filing_status: "married_filing_separately"` on a married person whose spouse is recorded (one return per household cannot hold two separate returns), the plan is projected without computed tax, `TAXES` expenses are kept, and the first note says why.
- **Output.** The data file's `income_tax_by_year` has one row per calendar year the horizon touches: `federal_cents`, `state_cents`, `local_cents` (`null` when not computed), `fica_cents`, `total_cents`, `is_projected` (parameters projected past enacted law), `federal_rates` and `notes`. Each row is the whole calendar year in the result's price level; a partial first or last year was charged only its projected months' share. `federal_rates` (marginal and effective) are scale-free. `summary.outputs.first_year_income_tax` repeats the first row, and `income_tax_computed` says whether tax was computed.
- **`monthly_surplus_cents`** is the as-of surplus. It counts what is active that day by the items' dates, age rules and mortgage payoffs, as `get_budget_summary` does for a state and the month-by-month budget behind the balances does for each month. A goal funded by a percentage of income takes its share of the income counted here. With computed tax it is after tax: the as-of surplus less the first projected month's tax, a twelfth of that year's.
- `compare_scenarios` computes the tax the same way for the base and every scenario, so a delta includes its tax consequence; it takes the same `compute_income_tax` flag.
- The after-tax balance haircut (`marginal_ordinary_rate`, `ltcg_rate`) is separate and unchanged: it taxes balances as if liquidated, not income.

**Limits.** Three decumulation behaviors `project_plan` does not model. The first two appear in the response assumptions when triggered.

- **Deficit drawdowns are untaxed.** When household spending (plus computed income tax) exceeds income, the monthly deficit is funded as a negative contribution — a proportional drawdown from the accounts that carry no contribution pin (`contribution_schedule`) — with no tax taken at the point of withdrawal. The plan funds that spending with gross dollars, so it overstates what the accounts can support. When every projected account is pinned there is no unpinned account to draw from, and the deficit is not funded at all.
- **An age rule needs its person in the plan.** `start_age`/`end_age` are measured from the birth date of the person `activation_person_id` names: the plan's person, spouse or a dependent. When the plan has no such person, a recurring age-gated income stream (Social Security, a pension) is dropped for the whole horizon, a salary so dropped earns no employer match, and a recurring age-bounded expense runs for all of it, so income is understated and spending overstated. The monthly surplus does not check age rules on a `one_time` item: it lands in the month of its `start_date`, or at the as-of date when it has none. The employer match does check them.
- **RMDs are not forced.** Nothing in the projection distributes a pre-tax balance at the required beginning date, taxes it, or reinvests what is left, so a pre-tax account compounds past the age the IRS would have forced money out of it. The RMD tools are calculators the projection never calls — see [rmd.md](rmd.md).

**Calculation size.** Allow up to 100 accounts, 50 goals, 100 income streams and 500 expenses. A comparison takes up to 10 scenarios plus the base. Accounts × plans × months × percentiles must be at most 1,000,000. If the call exceeds the limit, shorten the horizon, request fewer percentiles, or compare fewer scenarios per call. At most 10 different goals can be funding prerequisites. Saving and editing still work above these limits.

## Working with file-based responses

Unless you pass `summary_only=true`, the response includes URLs + compact inline summary: `summary` (final balance percentiles, inputs, method info), `urls.schema` (data dictionary), `urls.data` (full time series), and `projection_ref` (a handle to pass to [after-tax projections](#after-tax-projections)). With `summary_only=true` only `summary` comes back. Use `summary` for statistics and `jq` for targeted queries. Don't load data files into context — see [SKILL.md](../SKILL.md#data-files-stay-out-of-context).

The data file schema is:

```json
{
  "net_deposits": [{ "month": 0, "net_deposits_cents": 50000000 }, "..."],
  "percentile_timelines": {
    "p10": [
      { "month": 0, "total_value_cents": 50000000, "cumulative_investment_return_cents": 0 },
      "..."
    ],
    "p25": ["...same shape..."],
    "p50": ["...same shape..."],
    "p75": ["...same shape..."],
    "p90": ["...same shape..."]
  },
  "inputs": { "initial_balance_cents": 50000000, "...": "..." },
  "outputs": {
    "final_balance_percentiles": { "p10": { "cents": 0, "dollars": 0 }, "...": "..." },
    "depletion": { "probability": 0.47, "month_percentiles": { "p50": 239 }, "...": "..." }
  },
  "projection_result": {
    "scenario_id": "...",
    "iterations": 10000,
    "time_horizon_months": 360,
    "depletion": "...same as outputs.depletion..."
  }
}
```

In the Claude Code plugin, create the directory with `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/finplan.py workdir` rather than the `mkdir` line below (see [file-tools.md](file-tools.md#embedding-data-in-self-contained-html-files)).

```bash
# Download urls.data once, then query the local copy with jq
mkdir -p "$HOME/.cache/finplan" && chmod 700 "$HOME/.cache/finplan" &&
  curl -s "<urls.data>" -o "$HOME/.cache/finplan/projection_data.json"
jq '.percentile_timelines.p50[-1].total_value_cents' "$HOME/.cache/finplan/projection_data.json"
jq '{p10: .percentile_timelines.p10[-1].total_value_cents, p90: .percentile_timelines.p90[-1].total_value_cents}' "$HOME/.cache/finplan/projection_data.json"
jq '.net_deposits[12].net_deposits_cents' "$HOME/.cache/finplan/projection_data.json"
```

For embedding data in HTML dashboards, use bash to inject file contents directly — see [file-tools.md](file-tools.md).

## Withdrawals (Retirement Phase)

**For someone already retired, set `retirement_month` to 1.** The withdrawal then rises with inflation from the first month. To model saving _then_ spending in one call, use a later `retirement_month` (see below).

A 30-year retirement drawing $4,000/month in today's dollars from $500k — `run_projection` with these arguments:

```json
{
  "initial_balance_cents": 50000000,
  "retirement_month": 1,
  "retirement_withdrawal_cents": 400000,
  "expected_annual_return": 0.05,
  "annual_volatility": 0.10,
  "time_horizon_months": 360
}
```

### Multi-phase planning (accumulation -> retirement)

Use `retirement_month` to model saving up to retirement and drawing down after it in a **single call**. Months before it contribute `monthly_contribution_cents`; from it onward the monthly cashflow is `retirement_income_cents - retirement_withdrawal_cents`. `cashflows` is added in its own months.

Saving $2k/month for 20 years from $100k, then withdrawing $5k/month offset by $2k/month of Social Security, both in today's dollars, for 30 years — `run_projection` with these arguments (month 241 is the first month of retirement; 600 months = 20 accumulating + 30 in retirement):

```json
{
  "initial_balance_cents": 10000000,
  "monthly_contribution_cents": 200000,
  "retirement_month": 241,
  "retirement_withdrawal_cents": 500000,
  "retirement_income_cents": 200000,
  "expected_annual_return": 0.06,
  "annual_volatility": 0.12,
  "time_horizon_months": 600
}
```

Don't chain two calls (feeding one projection's p50 into the next as the starting balance): it understates uncertainty by collapsing the first phase to a single percentile.

### Time-varying contributions

When saving or spending changes partway (a raise, a sabbatical), pass `cashflows` with one step per change. When every month differs, pass `contribution_timeline`: one entry per month of the horizon, written out in full. Saving $2k/month for three months, then $3k/month after a raise — `run_projection` with these arguments:

```json
{
  "initial_balance_cents": 10000000,
  "cashflows": [
    {
      "kind": "contribution",
      "price_level": "nominal",
      "amount_steps": [
        { "month": 1, "amount_cents": 200000 },
        { "month": 4, "amount_cents": 300000 }
      ]
    }
  ],
  "expected_annual_return": 0.07,
  "annual_volatility": 0.15,
  "time_horizon_months": 6
}
```

## After-tax projections

To compute after-tax spendable values from a projection, use `apply_after_tax_to_projection_result` (in the [Tax tools](tax.md)):

1. Run `run_projection` (without `summary_only`) to get pre-tax results. Its response carries a `projection_ref`, a handle to the full projection in the server's file store.
2. Pass that `projection_ref` to `apply_after_tax_to_projection_result` with the account's tax treatment and the user's tax rates. The server loads the time series itself, so nothing is fetched into context.

Don't pass `summary.projection_result` from the inline response: its percentiles are stripped, and the tool rejects it.

For a Traditional 401(k) at a 22% marginal rate, `apply_after_tax_to_projection_result` takes these arguments, with `projection_ref` copied from step 1:

```json
{
  "projection_ref": "<projection_ref from run_projection>",
  "account_tax_treatment": "pre_tax",
  "marginal_ordinary_rate": 0.22,
  "ltcg_rate": 0.15
}
```

The final-month spendable values come back inline in `final_balance_percentiles` (`pre_tax_cents` and `after_tax_cents` per percentile), with a pre-tax → after-tax line per percentile in `summary`. The full monthly `after_tax_percentiles` series is in the data file at `urls.data`. Query it with `jq` like any other data file.

The ref lasts as long as the projection's data file (about an hour). If it has expired, re-run `run_projection` and use the new ref.

## Usage notes

- **Use `run_projection`** for all projection needs — constant returns or time-varying.
- All money in **cents**. 10000000 = $100,000.
- Returns in **float decimals**. 0.07 = 7%.
- **Negative contributions = withdrawals**. No separate withdrawal parameter needed.
- **File-based responses**: All projections return URLs + compact inline summary. Use `jq` to query the data file for specific values.
- **After-tax projections**: Chain `run_projection` → `apply_after_tax_to_projection_result`, passing `projection_ref`, to get spendable values.
