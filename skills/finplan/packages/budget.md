# Budget Tools

Income streams, expenses, and budget summary calculations.

<!-- BEGIN GENERATED: tool-index budget -->

## Tool index

| Tool                              | Description                                                                                                                                                                                               | Parameters                                                                                                                                                               |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `create_expense`                  | Create an expense (rent, utilities, insurance, etc.) with category, frequency, growth rate, and optional dated amount changes (amount_steps).                                                             | name, category, amount_cents, frequency, is_essential?, start_date?, end_date?, annual_growth_rate?, price_level?, amount_steps?, deductible_as?, notes?                 |
| `create_income_stream`            | Create an income stream (salary, pension, rental, etc.) with type, frequency, growth rate, and optional dated amount changes (amount_steps).                                                              | name, income_type, amount_cents, frequency, is_pretax?, start_date?, end_date?, annual_growth_rate?, price_level?, amount_steps?, earner_person_id?, confidence?, notes? |
| `get_budget_summary`              | Calculate a budget summary: total income, expenses, surplus/deficit, and savings rate. Takes the lines explicitly or straight from a state, and can diff two states line by line.                         | income_streams_json?, expenses_json?, as_of_date?, state_json\|state_path\|state_ref?, compare_state_json\|compare_state_path\|compare_state_ref?                        |
| `project_cashflow`                | Project income, expenses, and surplus year by year (growth-applied, retirement-aware).                                                                                                                    | horizon_years, income_streams_json?, expenses_json?, start_date?, inflation_rate?                                                                                        |
| `reconcile_expenses_with_actuals` | Propose expense-line changes from categorized actual spending: a catch-all run-rate, missing lines and drifted amounts, each with its evidence, plus the surplus before and after. Never edits the state. | actuals_json, state_json\|state_path\|state_ref, window?, catch_all_line?, tolerance?, one_off_threshold_cents?, as_of_date?                                             |

<!-- END GENERATED: tool-index budget -->

## Tools

### create_income_stream

- `is_pretax` (default true) marks gross income. Only pre-tax streams are taxed when `project_plan` computes income tax; a false one is cash that is never taxed.
- `income_type` is one of `salary`, `self_employment`, `bonus`, `social_security`, `pension`, `rental`, `investment`, `side_income`, `annuity`, `trust_distribution`, `royalties`, `support_received`, `other`. When `project_plan` computes income tax: salary and bonus are wages; self-employment and side income are Schedule C profit (enter them net of expenses); trust distribution, royalties, rental and other are ordinary income; `royalties` carry no self-employment tax, so enter royalties from the user's own trade or business (a working author's, say) as `self_employment`; `annuity` is ordinary income too, counted as pension income so a state's pension/annuity exclusion reaches it, which fits an employer-plan or IRA annuity but over-excludes a privately bought one in a state such as NY or PA (enter that kind as `other` there); investment is interest; social security gets its own treatment; `support_received` (alimony or child support) is not taxed — right for child support, and federally for post-2018 alimony, but New York and California (instruments executed 2019-2025) still tax that alimony to the recipient, and the model does not; enter taxable pre-2019 alimony as `other`. An annuity payment is taxed in full, so enter a non-qualified annuity's return-of-basis part as a separate `is_pretax: false` stream. A trust distribution is taxed in full too (the DNI limit and its pass-through character are not modelled), so enter a corpus or tax-exempt part as a separate `is_pretax: false` stream.
- `confidence` (0-1) records how likely a contingent inflow is: an expected inheritance, asset-sale proceeds, or an RSU tranche, each entered as a future `one_time` stream (one per vest for RSUs). Omit it for income taken as certain. It is recorded only — no projection or budget total scales the amount by it yet.
- `earner_person_id` names the person who earns the stream, for computed tax (payroll tax is per earner). Omitted, it is the stream's activation person, else the primary person.
- `start_date` / `end_date`: omitted start means already active, omitted end means indefinite.
- `price_level` is `"real"` (default; today's dollars, grown by inflation in `project_cashflow`) or `"nominal"` (future face value, for contractually fixed amounts like non-COLA pensions).
- On a `"real"` item, `annual_growth_rate` (decimal, e.g. 0.03; default 0.0) is growth above inflation.

### create_expense

- `is_essential` (default true) marks a non-discretionary expense.
- `deductible_as` (`"property_tax"`, `"charitable_cash"` or `"medical"`) marks which itemized deduction the expense feeds when `project_plan` computes income tax; omitted means not deductible. The category is unchanged, so property tax stays `housing`. A `taxes`-category expense is replaced by the computed tax — see [projection.md](projection.md#project_plan).
- `start_date` / `end_date`: omitted start means already active, omitted end means indefinite.
- `price_level` is `"real"` (default; today's dollars, grown by inflation in `project_cashflow`) or `"nominal"` (future face value, for contractually fixed amounts like fixed-rate mortgage/loan payments).
- On a `"real"` item, `annual_growth_rate` (decimal, e.g. 0.03; default 0.0) is growth above inflation. Do not set it to CPI just to keep up; `"real"` already does that.

### Dated amount changes (`amount_steps`)

Both create tools, and the items `manage_state` stores, take `amount_steps`: `[{"effective_date": "YYYY-MM-DD", "amount_cents": int}]`, sorted with no two on one date, each inside `[start_date, end_date]`. From its date a step replaces `amount_cents` (per occurrence, same frequency), and `annual_growth_rate` compounds from there. Use it for a known raise or an expense that steps down; don't split the item in two, which changes its `id`.

- **Frame.** A step is in its item's `price_level`. On a `"real"` item it is today's dollars and is inflated like the base, so enter a future face-value raise on a `"nominal"` item, or convert it to today's dollars first.
- A step dated before today is the amount in force now. A `one_time` item cannot step.
- `manage_state` replaces the whole item, so carry `amount_steps` forward when editing a saved one.

### get_budget_summary

`as_of_date` defaults to today.

**Single-date snapshot, not a forecast.** Totals are each item's amount in force on `as_of_date` (its latest `amount_steps` entry on or before it, else `amount_cents`), filtered to items active on that date (see below); `annual_growth_rate` is not applied and income is not stopped at retirement beyond its own `end_date` or, for a state, its `end_age`. Every figure is today's-dollars. For a growth-applied, retirement-aware year-by-year series use `project_cashflow`.

**Summarize a state directly.** Pass one of `state_json`, `state_path` or `state_ref` (the same inputs `build_snapshot` takes) instead of copying the state's `income_streams` and `expenses` into `income_streams_json` / `expenses_json`. Mixing the two is rejected.

**Which items count.** For a state, the rule is `project_plan`'s: the item's `start_date`/`end_date`, its `start_age`/`end_age`, and the payoff date of the mortgage an expense is linked to. An age rule naming a person the state does not have leaves income out and counts an expense, and `warnings` names the item (in `base_summary` or `compare_summary` when comparing). Explicit lists come with no people or accounts, so only their dates are checked: a pension with a `start_age` and no `start_date` counts at any age. `warnings` then names each counted item whose age rule or account link was not checked. Pass the state to have them checked. `warnings` is absent when there is nothing to name.

**Before and after.** Add a second state through one of `compare_state_json`, `compare_state_path` or `compare_state_ref`. The result carries `base_summary`, `compare_summary`, and a `diff`: income and expense lines `added`, `removed` and `changed` (matched by line `id`, with `changed_fields` and the monthly amount change), each list's `unchanged_count`, and `monthly_surplus_change_cents`. Line amounts in the diff are those in force on `as_of_date`, so a step dated later changes `changed_fields` but not the amount; the surplus change counts only lines active on `as_of_date`, so a changed birth date or mortgage can move it when no line differs. A line that differs only in its notes is unchanged.

### reconcile_expenses_with_actuals

Compares a state's expense lines with what the household actually spent, and returns **proposed** changes. It never writes the state; apply a proposal with `manage_state` action `update_expense`.

**The actuals shape.** `actuals_json` is a categorized spending export over a window (barclay's `transactions spend --format json`, or any source that writes the same fields):

- `window`: `{start, end}`, inclusive ISO dates. Or pass `window` as `START:END`; if both are given they must agree.
- `categories`: `{category, total_cents, transaction_count?, line?}`, one per category. `line` is the id or name of the expense line that carries the whole category.
- `recurring`: `{name, category, amount_cents, frequency, count, total_cents?, first_date?, last_date?, line?}`. `frequency` uses the expense frequencies, and `one_time` is rejected.
- `one_offs`: `{name, category, amount_cents, charge_date?}`.

Series and one-offs itemize their category's total. A series or one-off naming an unlisted category, or a category whose items sum past its total, is rejected.

**Which line carries what.** A recurring series goes to its own `line`, else to its category's `line`, else to the line with the same name (case-insensitive). If none of those applies, it is a missing line. A category with no `line` feeds `catch_all_line` when one is named, and is reported as `unassigned_monthly_cents` when none is. A series is measured at amount × frequency, so an annual fee seen once is not read as a monthly charge.

**Proposals,** each with `evidence` (the window, plus the series or category totals it was measured from):

- `catch_all`: the catch-all line's run-rate. It is its categories' totals over the window's months, less series that other lines carry and less one-offs at or above `one_off_threshold_cents` (default `50000`). Excluded one-offs are listed in `excluded_one_offs`.
- `missing_lines`: a `proposed_expense` for each series no line carries.
- `drift`: lines whose observed monthly amount is more than `tolerance` (default `0.05`) away from the recorded one. `proposed_amount_cents` is at the line's own frequency.

Lines inside tolerance are in `within_tolerance`, and lines nothing fed are in `unobserved_line_ids`. `surplus` gives the `get_budget_summary` monthly surplus before and after applying every proposal. `warnings`, absent when there is none, names the items whose age rule depends on a person the state does not have.

### project_cashflow

Unlike `get_budget_summary` (a single today's-dollars snapshot), this returns the whole trajectory in one call, so there is no need to sample several dates by hand. `horizon_years` is 1-100, one row per year. `start_date` defaults to today.

Each year is anchored on `start_date`'s month/day advanced by whole years. Items are filtered to those active on that anchor date (a salary ending at retirement drops out, a pension starting at retirement drops in), then each active item's base annual amount is grown by `(1 + annual_growth_rate) ** year_offset` — amounts are **nominal**. A `one_time` item contributes in the single year whose window contains its date. Only the items' dates are checked: age rules and mortgage payoffs need a whole state, which `project_plan` takes. For recurring items, year 0 matches a `get_budget_summary` snapshot of the same lists at `start_date`; one-time items are the exception — `get_budget_summary` annualizes them to zero, so year 0 additionally includes any one-time amount in the first-year window.

Items tagged `price_level: "real"` (the default for newly created items) are stated in today's dollars and need `inflation_rate` (decimal, e.g. 0.03) to hold their purchasing power; a real item's `annual_growth_rate` is growth above inflation. `"nominal"` items ignore `inflation_rate`. Items loaded from a saved plan without an explicit `price_level` are nominal.
