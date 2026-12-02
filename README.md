# marge

`marge` is a risk-based (stress-test) portfolio margin calculator. You give it a
portfolio and it computes the house margin requirement under a prime-brokerage
style stress framework. It also reports the gross leverage that requirement
implies.

Rather than charging a fixed percentage per position, the framework shocks the
whole book through a set of scenarios. It takes the worst loss in each asset
class and aggregates those losses with partial diversification:

```
Total requirement = sum of the 2 largest asset-class losses
                    + SRSS (square root of sum of squares) of the other asset-class losses
                    + add-ons (flat-rate charges)
```

Asset classes are equity, credit, convertibles, interest rates, FX and
commodities. `marge` implements **equity** (stocks, ETFs including leveraged
and inverse ETFs, and listed options), **credit** and **interest rates**
(corporate, sovereign and agency bonds, credit and rates ETFs, rate futures and
swaps) and **FX**. Losses for convertibles and commodities can be supplied as
inputs so the aggregation stays complete.

---

## Contents

1. [Install](#install)
2. [Quick start](#quick-start)
3. [Inputs](#inputs)
4. [Command line](#command-line)
5. [Python API](#python-api)
6. [Use as a Claude skill](#use-as-a-claude-skill)
7. [Outputs](#outputs)
8. [How the requirement is calculated](#how-the-requirement-is-calculated)
9. [Configuration reference](#configuration-reference)
10. [Validation](#validation)
11. [Assumptions and limitations](#assumptions-and-limitations)

---

## Install

You need Python 3.9+ with `numpy` and `pandas`. TOML configs need Python 3.11+
or the `tomli` package; JSON configs work everywhere.

```bash
pip install -e .            # installs the `marge` command
# or run it without installing:
python -m marge --help
```

## Quick start

The `examples/` folder has a small portfolio: long/short single stocks, two
share classes of one issuer, an ADR, foreign listings, a custom ETF and a 3x
leveraged ETF on the same basket, listed options, an illiquid small cap and an
OTC name.

```bash
marge run -p examples/positions.csv -s examples/securities.csv \
          -b examples/baskets.csv -c examples/config.toml --as-of 2026-10-21
```

```
REQUIREMENT
  Total requirement                                 -1,721,127  7.20% of gross
    Stress requirement (top 2 + SRSS rest)          -1,721,127
      Equity                                        -1,628,967
      FX                                               -92,160
      ...
  Max gross leverage (gross / requirement)               13.9x

EQUITY
  Equity requirement                                -1,628,967
    Stress test (worst of five)                     -1,329,094  driver: concentration
      Macro: global + country + asset                 -511,118  -5% Vol Low
      Sector: global + sector + asset                 -403,310  -15% Vol Unch
      Relative value                                -1,152,211  driver: spot_basis
      Concentration                                 -1,329,094
        Single name                                 -1,124,553  JPMorgan Chase & Co Spot +50% (5b-150b)
        Seven names                                 -1,329,094  market down
      Theta (5-day decay)                               -8,248
    Liquidity                                         -299,872
  ...
```

Losses are shown as negative numbers, in base currency.

To find the largest book a given amount of equity supports:

```bash
marge leverage -p examples/positions.csv -s examples/securities.csv \
               -b examples/baskets.csv -c examples/config.toml --equity 5000000
```

```
Current requirement                   1,721,127
Max scale of current book                2.430x
Max gross market value               58,117,952
Max gross leverage                       11.62x
```

The stress components scale linearly with position size, but liquidity charges
grow faster than linearly. `leverage` therefore re-runs the full calculation in
a bisection search rather than dividing equity by the requirement.

---

## Inputs

There are three CSV files and one optional TOML or JSON config. Excel
(`.xlsx`) files work in place of the CSVs. Column names are not case sensitive,
and common aliases are accepted (for example `qty` for `quantity` and `ticker`
for `symbol`).

### 1. `positions.csv` (required)

One row per position.

| column | required | description |
|---|---|---|
| `symbol` | yes | Instrument identifier. Stocks and ETFs should match the security master. |
| `quantity` | yes | Signed quantity (shares or contracts). Negative means short. |
| `price` | yes* | Price in the instrument's currency. *Taken from the security master if omitted.* |
| `type` | no | `stock`, `etf` or `option`; a bond type (`corporate`, `treasury`, `agency`, `municipal`, `IG corporate`, ...), `bond_etf` or `bond_future` / `swap` (see [Bonds, bond ETFs and rate products](#5-bonds-bond-etfs-and-rate-products)). Any other value (`future`, `unknown`, ...) is charged a flat rate (see add-ons). Defaults to `etf` when the symbol has holdings in the basket file, otherwise `stock`. An `etf` whose ticker is a known bond ETF (LQD, HYG, TLT, AGG, ...) and has no holdings file is treated as a bond ETF. |
| `basket` | no | For ETFs: the basket in `baskets.csv` used to explode the ETF into constituents. Defaults to the ETF's own symbol. Leveraged and inverse ETFs on an index point at the same basket as the plain ETF. |
| `leverage` | no | ETF leverage factor (`3`, `-3`, `2`, `-1`, ...). Default 1. For options, the leverage of the underlying ETF. On a stock it acts as a delta multiplier. |
| `currency` | no | Trading currency. Defaults to the security master, then to the base currency. |
| `multiplier` | no | Contract multiplier. Default 1 for stocks and ETFs, 100 for options. |
| `underlying` | options | Underlying symbol. If the underlying is an ETF with holdings, the option is exploded the same way. |
| `put_call`, `strike`, `expiry`, `implied_vol` | options | `C`/`P`, strike, expiry date (`YYYY-MM-DD`, or a number of days), and implied vol (decimal, or percent when above 3). |
| `underlying_price`, `dividend_yield` | no | Override the underlying price, and set a continuous dividend yield (default 0). |

### 2. `securities.csv` (security master)

One row per single name that is held directly or through an ETF. Add one row
per ETF that you hold.

| column | description |
|---|---|
| `symbol` | Identifier used in positions and baskets. |
| `name` | Display name. |
| `asset_id` | The economic security the line belongs to. Map an ADR or a secondary listing onto its ordinary share (for example `TSM` → `2330.TW`). Defaults to `symbol`. Macro, sector and FX work at this level. |
| `issuer_id` | The company. Every share class and listing of one issuer shares it (for example `GOOG`/`GOOGL`). Defaults to `asset_id`. Concentration, relative value and liquidity work at this level. |
| `country` | Country of risk, which sets the country group (see below). Common aliases are accepted: `US`, `UK`, `South Korea`, `Taiwan`, `China Offshore` for Hong Kong-listed Chinese companies, and others. |
| `sector` | GICS industry group (level 2), for example `Banks` or `Software & Services`. |
| `market_cap` | Market cap in base currency. A missing value puts the issuer in the smallest, most punitive concentration bucket, and a warning is printed. |
| `adv` | Average daily volume in shares (21-day). Used for delta liquidation. |
| `price` | Local price. Used with `adv` and for options. |
| `currency` | Trading currency of the listing. The FX stress uses the currency of the **asset's primary row**, so an ADR carries the currency of its ordinary share. |
| `is_etf`, `etf_liquid` | ETF flags. Non-home-market ETFs pay a create/redeem fee: 20 bp if liquid, 60 bp if not. |
| `otc` | Pink-sheet / OTC flag. Names under $5 are held to the OTC per-share minimum. |
| `liq_class` | Option liquidity class `I1`–`I3` / `S0`–`S4`. Inferred when blank. |
| `country_group` | Override the country group (1–5) for this name. |
| `financial` | Override the financial flag. It defaults to true for Banks, Financial Services and Insurance. |
| `leverage` | Default leverage for an ETF symbol. |

The roll-up attributes of an `asset_id` or `issuer_id` (country, market cap,
ADV, currency) come from the row whose `symbol` equals that id. If that row is
missing, they come from the first line found.

### 3. `baskets.csv` (ETF holdings)

| column | description |
|---|---|
| `basket` | Basket id (usually the ETF symbol). |
| `symbol` | Constituent symbol. It must be in the security master. |
| `weight` | Fraction of NAV. Percentages are accepted when the weights look like percent. **Do not renormalise.** Cash held by the fund is simply not exposed to equity shocks. |

ETF issuers publish daily holdings files that can be converted to this format.

### 4. `config.toml` or `config.json` (optional)

This file sets the market state, FX rates and any parameter overrides. See
[Configuration reference](#configuration-reference). A `.json` file with the
same structure as nested objects works too.

```toml
base_currency = "USD"

[market]
vix = 18.0        # spot VIX
vix_ema = 17.5    # 5-day exponential average of VIX ("EAV")
rate = 0.04       # flat rate for option pricing

[fx_rates]        # 1 unit of local currency in base currency
JPY = 0.0067
HKD = 0.128
```

---

### 5. Bonds, bond ETFs and rate products

Fixed-income rows go in the same positions file. A broker or index export
usually works as is: `marge` recognises columns such as `Face`, `Clean price`,
`Accrued per 100`, `Coupon (%)`, `Maturity`, `Yield to worst (%)`,
`Effective duration`, `DV01s (USD)`, `Asset type` and `Market value (USD)`.
When a bond has no ticker, its `CUSIP`, `ISIN` or description becomes the
symbol. Any bond attribute can also come from the security master, keyed by
the same symbol.

| column | applies to | description |
|---|---|---|
| `quantity` | all | Bonds: face value (negative = short). ETFs: shares. Futures: contracts (informational). |
| `price`, `accrued` | bonds | Clean price and accrued interest per 100 face. Accrued is computed from the coupon schedule if omitted. |
| `coupon`, `maturity`, `frequency` | bonds | Coupon in percent, maturity date, coupons per year (default 2). |
| `yield` | bonds | Yield to worst in percent. Solved from the price if omitted (and vice versa). |
| `spread` | bonds | Credit spread in bp. Defaults to yield minus the currency curve at the bond's maturity. |
| `duration` | bonds, ETFs | Effective duration. For bonds it scales the revaluation when it differs from the bullet duration (callables); a bond is flagged callable when it is below 85% of the bullet duration. For bond ETFs it sets the tenor of the rate exposure. |
| `dv01` | ETFs, futures | P&L for a 1bp fall in yields (long = positive). Required for futures and swaps; for ETFs it defaults to value × duration × 1bp. |
| `tenor` | futures, swaps | Tenor in years of the rate exposure (or give `maturity`). Futures count against bonds in the basis test. |
| `market_value` | bonds | Dirty market value. Defaults to face × (clean + accrued) / 100. |
| `issuer`, `issuer_type`, `seniority` | bonds | Issuer (curve and concentration grouping; derived from the description if omitted), `corporate` / `sovereign` / `agency` / `municipal` / `securitized` (derived from `type`), `senior` or `sub`. |
| `country`, `sector` | bonds | Market of issue (core vs new market, marginability) and sector. Index sector names (`Banking`, `Communications`, `Consumer Cyclical`, ...) are mapped to GICS level 1. |
| `debt_outstanding` | bonds | Issuer's total debt in $bn (or in currency units). Sets the liquidation charge; missing means the smallest, most punitive bucket. |
| `issue_size` | bonds | Face outstanding of the issue. Holding over 5% of an issue raises the liquidation charge; missing means under 5%. |
| `callable`, `defaulted` | bonds | Flags (true/false). |
| `credit_class`, `rates_group` | bond ETFs | Override the ETF's credit class (Table 22: `Investment Grade`, `Short Term Credit`, `Inverse Credit`, `Credit`, `Mortgage`, `Muni`, `Other Muni`) or rates group (Table 31: `Long Dated`, `Intermediate Dated`, `Broad`, `Emerging`, ...). |

For credit ETFs held long, add `market_cap` (fund AUM) to the security master;
for any credit ETF, `adv` (shares). They drive the ETF liquidation charge.

Rates curves go in the config, in percent by tenor in years:

```toml
[rates.curves.USD]
"0.25" = 4.70
"2" = 4.80
"10" = 5.10
"30" = 5.50
```

Without a curve, `marge` uses the yields of the US, Canadian, French or German
government bonds in the book for that currency, and otherwise a flat
`rates.default_rate`. The curve sets both the default spreads and the rate
level that the shocks scale with, so give it whenever you can.

An example bond book is in `examples/bonds/`:

```bash
marge run -p examples/bonds/positions.csv -s examples/bonds/securities.csv \
          -c examples/bonds/config.toml --as-of 2026-11-16
```

## Command line

```
marge check    -p POSITIONS [-s SECURITIES] [-b BASKETS] [-c CONFIG] [--top N]

marge run      -p POSITIONS [-s SECURITIES] [-b BASKETS] [-c CONFIG]
               [--as-of YYYY-MM-DD] [--vix X] [--vix-ema X] [--base-currency CCY]
               [--json FILE|-] [--detail-dir DIR] [--top N] [--quiet]

marge leverage -p POSITIONS ... --equity AMOUNT
```

* `check`: lists gaps in the inputs, ranked by the share of gross exposure they
  affect, together with the default each gap falls back to. The gaps covered
  are: names missing from the security master, missing or unrecognised
  countries, missing sectors, missing market caps, missing ADV or price, and
  ETFs without holdings. Run it before `run`, and fill the largest gaps first.

* `--json`: writes a machine-readable summary (all components, worst scenarios
  and key breakdowns). Pass `-` to print it to stdout.
* `--detail-dir`: writes one CSV per breakdown: every macro and sector scenario,
  per-country, per-sector and per-asset losses, relative-value losses by issuer,
  the spot basis floor by underlier, concentration by issuer, the seven-name
  list, delta liquidation, option liquidity, FX by currency, add-ons, and the
  positions with their deltas.

## Python API

```python
from marge import load_params, build_model, compute
from marge.report import text_report

params = load_params("examples/config.toml", overrides={"market": {"vix": 22}})
model = build_model("examples/positions.csv", "examples/securities.csv",
                    "examples/baskets.csv", params)
result = compute(model)

result.total                       # total requirement (negative)
result.summary()                   # nested dict of every component
result.equity["macro"]["scenarios"]  # every macro scenario
print(text_report(result, model))
```

`build_model` also accepts pandas DataFrames in place of file paths, which is
convenient for what-if analysis. `marge.engine.max_scale(model, equity)` returns
the largest uniform scale of the book whose requirement fits the equity.

---

## Use as a Claude skill

`marge` ships as an Agent Skill, so you can use it in regular Claude (claude.ai,
the Claude apps, or the API). Ask something like *"here are my holdings; how
much leverage would a prime broker give me?"* and Claude will:

1. turn the holdings into the input files;
2. fill in the security data, using your files, its tools or estimates it
   labels as such;
3. run `check` and `run`;
4. explain the requirement, what drives it, and how to lower it.

Build the bundle:

```bash
python tools/build_skill.py      # -> dist/marge.skill (a zip) and dist/marge/
```

Install it in claude.ai under **Settings → Capabilities → Skills → Upload
skill**. Choose `dist/marge.skill`, renaming it to `marge.zip` if the uploader
asks for a `.zip`. Code execution must be enabled. The skill bundles this
package, so it needs only `numpy` and `pandas`, which the code-execution sandbox
already has.

The skill's own instructions live in `skill/` (`SKILL.md`, `references/inputs.md`
and the `scripts/marge_cli.py` launcher). The build script adds a copy of the
`marge` package, the examples, blank input templates, and this README as
`references/guide.md`. Re-run it after changing the code.

## Outputs

| field | meaning |
|---|---|
| `total_requirement` | Stress requirement plus add-ons. This is the margin the account must hold. |
| `stress_requirement` | Sum of the two largest asset-class losses plus SRSS of the rest. |
| `equity.*` | Equity requirement = worst of {macro, sector, relative value, concentration, theta} + liquidity. |
| `credit.*` | Credit requirement = worst of {macro, sector, relative value, concentration} + liquidation. |
| `rates.*` | Interest-rate requirement = SRSS of {yield curve shock, dispersion, basis}, with the yield-curve components. |
| `fx.*` | Worst of {base-currency move, two-currency move, pegged currency}. |
| `exposure.max_gross_leverage` | Gross market value ÷ requirement: the gross leverage the account could run if its equity just covered the requirement. |
| `exposure.requirement_pct_gross` | Requirement as a percentage of gross market value. |

---

## How the requirement is calculated

### Exposure lines: ETF explosion

Each position becomes one or more **exposure lines**. A stock is one line. An
ETF with holdings is exploded into constituents by NAV weight. A leveraged or
inverse ETF uses the same basket scaled by its leverage, and its value is
floored at zero: a 3x ETF loses at most 100% of its value. An option is a line
on its underlying and is revalued with Black-Scholes.

Shocks are applied in one of two ways:

* **Systematic** (index-wide moves in the macro and sector trees): the whole
  basket moves, and the position's P&L is allocated to constituents by weight.
* **Idiosyncratic** (single-name moves in concentration and relative value):
  only the constituent moves, so the fund moves by `weight × shock`.

### Country groups

Countries fall into groups 1–5. Groups 1–3 are **core** markets and groups 4–5
are **non-core**.

| group | countries (defaults; override in config) |
|---|---|
| 1 | United States |
| 2 | United Kingdom, France, Germany, Netherlands, Switzerland, Japan |
| 3 | Canada, Austria, Belgium, Denmark, Finland, Ireland, Italy, Luxembourg, Norway, Spain, Sweden, Australia, New Zealand, Hong Kong, China Offshore, Singapore, Korea, Taiwan |
| 4 | Mexico, Brazil, Portugal, Iceland, Croatia, Czech Republic, Poland, Slovenia, China (onshore), India, Malaysia, Thailand, Israel, South Africa, Bahrain, Oman |
| 5 | all others, including Argentina, Chile, Colombia, Peru, Greece, Hungary, Turkey, Indonesia, the Philippines, Gulf states, and offshore domiciles (Bermuda, Jersey, Cayman, ...) |

### Equity stress test: worst of five

**1. Macro (global + country + asset).** Every name is shocked by a global move
*g* ∈ {−15, −10, −5, 0, +5, +10%}. A +12.5% shock is added when the VIX EMA is
above 30. From each global node, every country is shocked up and down by its
dispersion, and from the worse country node every asset is shocked up and down
by its own dispersion.

| group | country dispersion | asset dispersion |
|---|---|---|
| 1 | 2% (at the +10% shock: 0% for VIX ≤ 15, rising linearly to 2% at VIX 30) | 10% |
| 2 | 5% | 12.5% |
| 3 | 7.5% | 12.5% |
| 4 | 10% | 12.5% |
| 5 | 15% | 15% |

Core names with a market cap above $150bn get a 5% asset shock.

```
Global  = min(0, Σ core P&L) + Σ over non-core countries of min(0, country P&L)
Country = −SRSS over countries of the worse incremental country move
Asset   = −SRSS over assets of the worse incremental asset move
Macro   = worst over global shocks (and vol variants) of Global + Country + Asset
```

Core countries are charged for both directions. In non-core countries only
losses count, and the dispersion moves in the direction of the global shock.

**2. Sector (global + sector + asset).** This is the same tree, with GICS
industry groups (split core / non-core) in place of countries. The sector
dispersion is 5% and the asset dispersion is 10%, or 0% for core names above
$150bn. The global shocks are {−15, −10, −5, 0, +5%} plus a top shock that
interpolates from 7.5% (VIX EMA ≤ 15) to 10% (VIX EMA 30), and a +12.5% shock
when the VIX EMA is above 30.

For options, each spot level is also run with the relative vol shocks of the
methodology tables (low / mid / high, plus unchanged). Each vol shock is capped
at its absolute-point equivalent and scaled to the option's tenor by
`(30/days)^0.4`.

**3. Relative value.** This is the worst of four tests:

* **Spot basis.** Each issuer is shocked alone by ±2.5 / 5 / 7.5%, and the worst
  loss per issuer is summed. When an issuer has several listings (ADR/ORD,
  share classes), a gain on one listing offsets losses on another at only 40%.
  In other words, 60% of the offset is charged.
* **Vol basis.** Implied vols move ±10% (capped at 7.5 vol points) with spot
  unchanged. The worst loss per underlier is summed.
* **Vol surface.** The option-liquidation parallel / term / skew shocks are
  applied, taking the worst of 8 combinations per underlier.
* **Spot basis floor.** Each underlier, before ETF explosion, is shocked up and
  down by 0.15% (group 1), 0.5% (groups 2–3) or 1.25% (groups 4–5). The losses
  are summed with no offset for gains.

**4. Concentration.** Each issuer is shocked alone by its market-cap bucket.
*Single name* is the largest issuer loss. *Seven names* is the sum of the seven
largest losses in the same direction.

| bucket | single core (down / up) | single non-core | seven core | seven non-core |
|---|---|---|---|---|
| < $5m | −100% / +800% | −100% / +800% | −70% / +400% | −100% / +400% |
| $5m–200m | −100% / +400% | −100% / +400% | −55% / +150% | −80% / +150% |
| $200m–500m | −100% / +150% | −100% / +250% | −45% / +60% | −70% / +100% |
| $500m–1bn | −80% / +100% | −100% / +150% | −35% / +45% | −55% / +70% |
| $1bn–5bn | −45% / +60% | −70% / +90% | −30% / +35% | −45% / +55% |
| $5bn–150bn | −40% / +50% | −60% / +75% | −25% / +20% | −40% / +45% |
| > $150bn | −25% / +25% | −25% / +25% | −15% / +15% | −15% / +15% |

Down shocks also raise implied vols for options held directly on the name.
Group-2 countries use $50bn in place of $150bn. Financials above $150bn (above
$50bn in group 2), and non-core names above $150bn, use the $5bn–150bn bucket.

**5. Theta.** The 5-day time decay of the option book (losses only).

### Equity liquidity add-ons

* **Delta liquidation.** For each issuer, *days* = |net exposure| ÷ (ADV ×
  price). The charge is `min(cap, 5% × (days − 1)) × |exposure|` when days > 1,
  with a cap of 100% for longs and 300% for shorts; zero ADV means the full cap.
  For a long, the charge plus the name's loss in the dominant scenario cannot
  exceed its value. OTC names under $5 are held to the greater of that charge
  and `max(price, $2.50) × shares` (shorts) or `50% × value` (longs).
* **Option liquidity.**
  * Bid/ask: the net 90-day-equivalent vega times the class factor, aggregated
    with partial offset.
  * Concentration: the days needed to trade the vega, mapped to a dispersion
    shock on ATM vol.
  * Term structure and skew: aggregated by SRSS across underliers.
* **ETF create/redeem fees.** ETFs listed outside the home market (the United
  States by default) pay 20 bp if liquid and 60 bp if not.

### FX

Each line's delta is attributed to the currency of its asset's primary listing.
The FX requirement is the worst of three tests:

* **Base-currency move.** All foreign currencies move ±*b* together, where *b*
  is 5% for a USD base (10% AUD, 4% EUR, 6% GBP, 5% HKD, 11% JPY, 5% SEK,
  3% SGD).
* **Two-currency move.** Each currency gets its own up/down shock against the
  base (the full table is in `marge/params.py`; currencies not in the table get
  ±25%). Take the sum of the two worst currencies when they appreciate and when
  they depreciate, and keep the worse of the two.
* **Pegged currency.** One peg breaks: ±15% for HKD, DKK, SGD and CNY/CNH, and
  ±30% for AED, BGN, MYR, QAR and SAR. Take the largest single loss.

### Credit

Credit requirement = worst of {macro, sector, relative value, concentration} +
liquidation. Bonds are revalued in full: each cash flow is discounted at the
bond's yield plus the spread shock. Credit curves are issuer × seniority.
Credit ETFs are **not** exploded into holdings. Each takes fixed price moves for
its class (Table 22; Table 55 names specific ETFs):

| class | macro up | macro down | RV up / down | minor market |
|---|---|---|---|---|
| Investment Grade (LQD and the other ETFs named in Table 55: 8%) | +7.5% | −7.5% | ±5% | 3% |
| Short Term Credit | +5% | −5% | ±5% | 3% |
| Inverse Credit (SJB) | −10% | +15% | ±5% | 3% |
| Credit (all other, e.g. HYG) | +10% | −15% | ±5% | 3% |
| Mortgage | +15% | −15% | ±15% | 3% |
| Muni (MUB, TFI, ...) | +10% | −10% | ±5% | 3% |
| Other Muni | +15% | −15% | ±5% | 3% |

Tickers the methodology does not name (VCIT, VCLT, HYG, AGG, ...) get a class
from `marge/fi_etfs.py` and a warning; override with `credit_class`.

* **Macro** = worst of four spread shocks + worst seniority shock.
  (a) widening: core curves +100% of spread, new markets +150% (20bp minimum),
  ETFs at macro down; (b) tightening: core −30%, new −60%, ETFs at macro up;
  (c) steepening and (d) flattening: spreads × (1 ± Table 19 move by term:
  −30% at 0y to +40% at 30y), plus the ETF minor-market move. Core positions
  net across the book; new-market positions net only within their country,
  only losses count, and core and new markets do not offset. Seniority: senior
  +7.5% / sub −7.5% of spread, or senior −10% / sub +10%.
* **Sector**: the same four shocks (no 150% for new markets) by GICS level-1
  sector; the two largest sector losses plus the ETF minor-market move.
* **Relative value**: the two largest of spread basis (each curve ±12% of
  spread, 15bp minimum), term-structure basis (Table 21), senior vs sub basis
  (±2.25% / ±3%, issuers with both), index basis (CDS indices; zero, not
  modelled) and CDS/bond basis (±7.5%, 5bp minimum), each summed by name with
  no offset, plus the ETF RV shock.
* **Concentration**: single name = worst issuer crash or surge + 25% of the
  macro widening (or tightening) loss + the ETF minor-market move. Crash by
  spread (core / new markets, Tables 23-24): under 125bp +500bp; 125-200bp
  interpolated to jump-to-recovery; 200-500bp jump to recovery; 500-1,000bp
  interpolated to jump to zero; above that jump to zero (callables under 200bp
  go straight to recovery). Surge: spreads −80% (20bp minimum). Five names =
  35% (new markets 50%) of the five worst issuer losses, plus the minor-market
  moves. Core sovereigns other than Greece, Ireland, Italy, Portugal and Spain
  are exempt.
* **Liquidation**: corporates (1 + 30% if sub) × Graph 25 basic charge (by
  issuer debt outstanding and spread, 3% to 24% of value) × Table 26 issue-size
  overlay (×1.5 on the part between 5% and 10% of the issue, 100% above, or
  above 5% when the spread exceeds 500bp); sovereigns Table 27 (0.2% at tight
  spreads up to 15%); 5% floor for new-market bonds; charge plus the bond's loss
  in the dominant scenario capped at 100%. Credit ETFs: longs max(2%,
  2 × (holding / AUM)²), shorts 5% × (days to liquidate − 1), capped at 300%.

US, Canadian, French and German government bonds take only rates and FX
shocks.

### Interest rates

IR requirement = SRSS of {yield curve shock, vol shock, yield curve dispersion,
basis} + vega liquidation.

* **Shock size.** Every shock is a percentage of (rate + 300bp) at its tenor:
  with 10-year rates at 100bp, a 10% shock moves rates 40bp. Parallel moves are
  floored at 40bp (JPY 20bp; EUR government floors for Bunds, OATs, BTPs and
  Bonos). The percentages are the Appendix 5 tables for USD, EUR, GBP, CHF, JPY,
  CAD, AUD and NZD (`marge/ir_tables.py`); other currencies use the USD table.
* **Yield curve shock** = worst of parallel (up/down), term (flat/steep) and
  curvature (down/up), each computed separately for short (under 5 years) and
  long products, and the 27 combination scenarios. Positions net within a
  currency curve; only losses add across curves.
* **Positions.** Bonds are revalued cash flow by cash flow. Bond ETFs with a
  single-currency rate exposure are a forward at their duration (DV01 × the
  shock at that tenor); global (GLB) ETFs, and rates ETFs without a duration,
  take the Table 31 price shocks of their group. Futures and swaps enter by
  DV01 at their tenor. Credit ETFs are included by default
  (`rates.credit_etfs_in_ir`).
* **Dispersion**: each tenor bucket ±6.5bp (USD; 5bp others); the bucket losses
  are combined by SRSS.
* **Basis**: bonds only, by tenor bucket (<2y, 2-5y, 5-10y, 10-20y, 20-30y,
  >30y), shocked 11/10/10/10/4bp for USD (20bp others), scaled by
  min(1, futures DV01 / bond DV01) when bonds and futures are opposite. With no
  futures the charge is zero.
* **Vol and vega liquidation** are zero: bond options are non-marginable.

### Aggregation and add-ons

The asset-class losses (equity, credit, rates and FX computed, others from
`[external_losses]`) are combined as the two largest plus SRSS of the rest.
Positions of an unsupported `type` are charged a flat rate: 100% of value for
longs, and `3 × max(price, $2.50)` per share for shorts.

Bonds that are not marginable are charged the same flat rate (100% of value
for longs; 3 × price per 100 face for shorts) and are left out of the stress
tests: municipal bonds (unless `fixed_income.muni_marginable = true`),
securitized products, defaulted bonds, long positions in bonds issued by the
clearing broker (`fixed_income.house_issuers`, default Goldman Sachs), bonds
from markets or in currencies outside the marginable lists, and corporate
bonds priced at 30 or below.

---

## Configuration reference

Every number lives in `marge/params.py`, and any of them can be overridden in
the TOML config. Use the same table names, and quote keys that are numbers.

```toml
base_currency = "USD"
default_country_group = 5

[market]
vix = 15.0
vix_ema = 15.0
rate = 0.04

[fx_rates]
EUR = 1.08

[country_groups]          # add or override countries
"Puerto Rico" = 1

[external_losses]         # asset classes marge does not model (enter positive amounts)
credit = 250000
rates = 40000

[macro.country_dispersion]
"3" = 0.08

[concentration]
non_core_large_cap_relief = true

[liquidity]
missing_adv = "max"       # charge names without ADV at the full cap (default: ignore, with a warning)
etf_home_country = "United States"

[aggregation]
top_n = 2

[fixed_income]
muni_marginable = false          # flat-rate municipal bonds (non-marginable list)
house_issuers = ["Goldman Sachs"]
agency_treatment = "corporate"   # or "sovereign"

[credit.recovery]                # jump-to-recovery (not given in the methodology)
senior = 0.40
sub = 0.20

[rates]
credit_etfs_in_ir = true
default_rate = 4.0

[rates.curves.USD]
"2" = 4.80
"10" = 5.10
```

## Validation

The engine was checked against a full risk report from a production
implementation of this framework, for a long/short portfolio of single stocks,
ETFs and leveraged/inverse ETFs. All inputs were reconstructed from the report.

| component | difference |
|---|---|
| Total requirement | 0.007% |
| Macro: every global scenario, each of global / country / asset | ≤ 0.01% (country 0.2%) |
| Sector: every global scenario | ≤ 0.01% |
| Relative value (spot basis, spot basis floor) | ≤ 0.005% |
| Concentration (single name and seven names) | exact to the dollar |
| Delta liquidation (ADV, zero-ADV and OTC rules) | per-name formulas exact |
| FX (base / two-currency / pegged) | 0.9% / 0.5% / 3.7% |

The FX and macro country differences come from reconstructing a nearly
delta-neutral ETF hedge from rounded report data, not from the method. The
option paths (vol scenarios, theta, vol basis, vol surface, option liquidity)
follow the methodology but could not be checked against the reference, because
it held no options.

The credit and interest-rate stresses follow the methodology text and tables
but have not yet been checked against broker output. Ask the broker for a run
on a bond portfolio to calibrate them the way the equity engine was.

Unit tests cover the methodology's worked examples, for instance the two-stock
macro example (−18,680), the SRSS illustration (1,000 × $100 → $3,162), the
rate-regime examples ((301.14 + 300) × −4.2% = −25bp) and the issue-size overlay
(6% of an issue → 1.083). Run them with:

```bash
python -m unittest discover -s tests
```

## Assumptions and limitations

* **Data drives the answer.** Accurate ETF holdings, market caps, ADVs, countries
  and sectors matter. A missing market cap is treated conservatively (smallest
  bucket), and a missing ADV is not charged unless `missing_adv = "max"`.
* **Effective deltas.** Production systems derive leveraged-ETF exposure from the
  fund's actual index exposure, which can differ from `leverage × price ×
  quantity` by about 0.1%. For a heavily hedged book (long ETF against inverse
  ETFs) that small difference can move the net exposure. Supply a precise
  `leverage` per position if you have it.
* **VIX inputs.** The group-1 country dispersion at the +10% macro shock uses
  `market.vix`. The sector top shock and the high-volatility scenarios use
  `market.vix_ema`.
* **Options** are priced with Black-Scholes, using a flat rate and the supplied
  implied vol (no surface). The option liquidity, vol-surface and vega
  aggregation formulas follow the methodology text. Where that text is
  ambiguous, `marge` makes a reasonable choice: for example, the option class is
  inferred from market cap when `liq_class` is not given.
* **Credit and rates readings.** Where the methodology is silent or ambiguous,
  `marge` makes these choices, each of which can be changed in the config:
  recovery of 40% senior / 20% sub; "JTR − 10%" read as recovery minus 10
  points; credit ETFs carry rate risk at their duration; agencies and
  supranationals are treated as corporates; the sector test takes each sector's
  worst scenario; "for callables under 200bp, A and B are not applicable" read
  as jump to recovery; the CDS/bond basis test is applied to bonds even without
  CDS positions; the dispersion test uses the six standard tenor buckets; the
  liquidation cap uses the macro scenario only.
* **Not modelled.** CDS (single-name and index), convertibles, commodities,
  crypto, VIX products, rate options and special add-ons (SPACs, high-risk
  names) are not modelled. Supply their losses through `[external_losses]`,
  or mark positions with an unsupported `type` to apply the flat rate.
* **Parameters can change.** The defaults reflect the methodology tables plus
  the country-group assignments observed in recent production output. Brokers
  revise these tables, and every one of them can be overridden in the config.
