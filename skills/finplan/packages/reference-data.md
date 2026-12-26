# Reference Data

Static lookup data for FinPlan MCP tools. Embedded here to avoid unnecessary tool calls.

## Account Types

| Value                       | Description                                                           |
| --------------------------- | --------------------------------------------------------------------- |
| `traditional_401k`          | Employer-sponsored 401k with pre-tax contributions                    |
| `roth_401k`                 | Employer-sponsored 401k with post-tax contributions (tax-free growth) |
| `traditional_401k_rollover` | 401k balance rolled over from a previous employer (no new deferrals)  |
| `traditional_ira`           | Individual Retirement Account with pre-tax contributions              |
| `roth_ira`                  | Individual Retirement Account with post-tax contributions             |
| `sep_ira`                   | Simplified Employee Pension IRA (for self-employed/small business)    |
| `simple_ira`                | Savings Incentive Match Plan for Employees IRA                        |
| `hsa`                       | Health Savings Account (triple tax advantaged)                        |
| `fsa`                       | Flexible Spending Account (use-it-or-lose-it)                         |
| `plan_529`                  | Tax-advantaged education savings plan                                 |
| `taxable_brokerage`         | Standard taxable investment account                                   |
| `taxable_savings`           | Standard savings account (cash only)                                  |
| `taxable_checking`          | Checking account (cash only)                                          |
| `taxable_money_market`      | Money market account (cash/cash equivalents)                          |
| `taxable_cd`                | Certificate of Deposit (cash, fixed term)                             |
| `ibonds`                    | Series I Savings Bonds (inflation-protected, purchase limits)         |
| `crypto_exchange`           | Cryptocurrency exchange account                                       |
| `able_account`              | ABLE (529A) tax-advantaged disability savings account                 |
| `donor_advised_fund`        | Donor-advised fund (irrevocable charitable giving account)            |
| `business_equity`           | Ownership stake in a privately held business                          |
| `cash_value_life_insurance` | Cash value of a permanent life insurance policy                       |
| `trust_assets`              | Assets held in a trust the household is a beneficiary of              |
| `collectibles`              | Collectibles held as a store of value (art, metals, wine)             |
| `mortgage`                  | Mortgage loan (liability account, tracks outstanding principal)       |
| `real_estate`               | Real estate property (asset account, tracks property value)           |
| `credit_card`               | Revolving credit-card debt (liability, tracks balance owed)           |
| `student_loan`              | Student loan debt (liability, tracks balance owed)                    |
| `auto_loan`                 | Auto loan debt (liability, tracks balance owed)                       |
| `personal_loan`             | Personal/unsecured loan debt (liability, tracks balance owed)         |
| `other_loan`                | Other non-mortgage loan debt (liability catch-all)                    |

## Property Types

| Value                 | Description                                                         |
| --------------------- | ------------------------------------------------------------------- |
| `primary_residence`   | Owner's primary home (qualifies for primary residence tax benefits) |
| `investment_property` | Investment property held for appreciation                           |
| `vacation_home`       | Second home used for personal vacation/recreation                   |
| `rental_property`     | Property held to generate rental income                             |

## Ownership Types

| Value         | Description                                                 |
| ------------- | ----------------------------------------------------------- |
| `individual`  | Account owned by a single person                            |
| `joint`       | Account owned jointly by multiple people (e.g., spouses)    |
| `beneficiary` | Account where person is a beneficiary (e.g., inherited IRA) |

## Asset Classes

| Value         | Description                                       |
| ------------- | ------------------------------------------------- |
| `stocks`      | Equity investments (stocks, stock funds, ETFs)    |
| `bonds`       | Fixed income investments (bonds, bond funds)      |
| `cash`        | Cash and cash equivalents (money market, savings) |
| `crypto`      | Cryptocurrencies and digital assets               |
| `real_estate` | Real estate holdings (property, REITs)            |
| `other`       | Other asset types (e.g., commodities)             |

## Account Tax Treatments

| Value               | Description                                                                                   |
| ------------------- | --------------------------------------------------------------------------------------------- |
| `pre_tax`           | Pre-tax contributions, tax-deferred growth, taxed withdrawals (Traditional 401k/IRA)          |
| `post_tax_deferred` | Post-tax contributions, tax-free growth, tax-free withdrawals (Roth 401k/IRA)                 |
| `taxable`           | After-tax contributions, capital gains on sales, dividends taxed annually (Taxable brokerage) |
| `tax_advantaged`    | Special tax advantages (HSA: triple tax advantaged, 529: tax-free growth for education)       |

## Projection Methods

| Value         | Description                                                                                                                                         |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `auto`        | Default. `closed_form` where the formula is exact, otherwise `monte_carlo`.                                                                         |
| `closed_form` | An exact formula, for a balance with no money moving in or out. Rejects contributions, withdrawals and fixed-dollar fees unless volatility is zero. |
| `monte_carlo` | Simulates many paths of random returns. Works with any cashflows and volatility.                                                                    |
| `fixed`       | One path of fixed returns. Requires zero volatility.                                                                                                |

Use `auto`, and read `method` in the result for what ran. `project_plan` and `compare_scenarios` accept every value except `closed_form`, because most plans have money moving in or out.

## Portfolio Assumption Presets

| Preset         | Description                                                        | Stocks        | Bonds       | Cash            |
| -------------- | ------------------------------------------------------------------ | ------------- | ----------- | --------------- |
| `standard`     | Default assumptions based on typical long-term historical averages | 7% / 15% vol  | 4% / 6% vol | 2% / 1% vol     |
| `conservative` | Lower expected returns; higher stock and bond volatility           | 5% / 18% vol  | 3% / 7% vol | 1.5% / 0.5% vol |
| `optimistic`   | Higher expected returns                                            | 10% / 15% vol | 5% / 5% vol | 3% / 1% vol     |

Every preset uses the same values for the other three asset classes: `crypto` 2% / 18% vol, `real_estate` 2% / 6% vol, `other` 2% / 6% vol.

## Goal Types

`retirement`, `emergency_fund`, `major_purchase`, `education`, `annual_tax`, `debt_payoff`, `general_savings`, `charitable_giving`, `home_downpayment`, `vacation`, `wedding`, `business_startup`, `medical_expense`, `home_improvement`, `vehicle_purchase`, `custom`

## 401(k) Match Formula Types

| Value                  | Description                                                                        |
| ---------------------- | ---------------------------------------------------------------------------------- |
| `basic_safe_harbor`    | 100% of first 3% + 50% of next 2% = max 4% match. Immediate vesting required.      |
| `enhanced_safe_harbor` | At least as generous as basic, up to 6% deferral base. Immediate vesting required. |
| `non_elective`         | Fixed % of compensation regardless of deferral. Minimum 3% for safe harbor.        |
| `tiered`               | Custom matching tiers (e.g., 50% up to 6%). Vesting schedule varies.               |
| `discretionary`        | Employer-determined match, can vary year to year.                                  |

## Vesting Schedule Types

| Value       | Description                                                   |
| ----------- | ------------------------------------------------------------- |
| `immediate` | 100% vested when contributed. Required for safe harbor plans. |
| `cliff`     | 0% until cliff date, then 100%. Maximum 7 years per ERISA.    |
| `graded`    | Gradual vesting over time (e.g., 20% per year over 6 years).  |

## RMD Account Types

**Requires RMD:** `traditional_401k`, `traditional_401k_rollover`, `traditional_ira`, `sep_ira`, `simple_ira`

**No RMD Required:** `roth_401k` (changed in 2024 under SECURE 2.0), `roth_ira`, `hsa`, `plan_529`, `taxable_brokerage`

## SSA Limits by Year

| Year | FRA Earnings Limit | Under FRA Earnings Limit | Max Taxable Earnings | Bend Point 1 | Bend Point 2 |
| ---- | ------------------ | ------------------------ | -------------------- | ------------ | ------------ |
| 2024 | $59,520            | $22,320                  | $168,600             | $1,174       | $7,078       |
| 2025 | $62,160            | $23,400                  | $176,100             | $1,226       | $7,391       |
| 2026 | $65,160            | $24,480                  | $184,500             | $1,286       | $7,749       |
| 2027 | $67,920            | $25,560                  | $192,300             | $1,340       | $8,077       |

## RMD Starting Ages (SECURE 2.0)

| Birth Year    | RMD Starting Age | Rule                    |
| ------------- | ---------------- | ----------------------- |
| Before 1951   | 72               | Legacy (pre-SECURE Act) |
| 1951-1959     | 73               | SECURE 2.0              |
| 1960 or later | 75               | SECURE 2.0              |
