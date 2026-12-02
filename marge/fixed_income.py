"""Fixed-income positions: bonds, bond ETFs and linear rate products.

Bonds, bond ETFs and rate futures/swaps do not enter the equity exposure lines.
They are collected here into a table of fixed-income positions with the
attributes the credit and interest-rate stresses need, plus each bond's cash
flows for full revaluation.

Conventions
-----------
* Bond ``quantity`` is face value (negative = short). ``price`` is the clean
  price per 100 of face, ``accrued`` the accrued interest per 100.
* ``coupon`` and ``yield`` are in percent, ``spread`` in basis points.
* ``dv01`` is the P&L for a 1bp *fall* in yields, so a long bond has a
  positive DV01 (the usual sign in position files).
* Revaluation discounts each cash flow at the bond's yield plus the shock at
  that cash flow's tenor. When an effective duration is given and differs from
  the bullet duration (callable bonds), the price change is scaled by the ratio.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .fi_etfs import classify_etf

BOND_TYPE_WORDS = {
    "sovereign": ("treasury", "government", "govt", "sovereign", "gilt", "bund", "jgb", "oat", "btp", "bono", "ust"),
    "agency": ("agency", "supranational", "supra", "gse", "quasi"),
    "municipal": ("muni", "municipal"),
    "securitized": ("mbs", "abs", "cdo", "clo", "cmbs", "rmbs", "securitized", "securitised"),
    "corporate": ("corporate", "corp", "bond", "note", "debenture", "ig", "hy", "high yield", "credit", "frn"),
}
BOND_ETF_TYPES = {"bond_etf", "bond etf", "credit_etf", "credit etf", "rates_etf", "rates etf", "fi_etf",
                  "fixed income etf"}
RATE_LINEAR_TYPES = {"bond_future", "bond future", "rate_future", "rates future", "ir_future", "future_ir",
                     "treasury future", "swap", "irs", "interest rate swap", "sofr future", "rates_linear"}

FI_COLUMNS = {
    "face": ["face", "face value", "notional", "par", "face / shares (direction a sign)", "par amount"],
    "accrued": ["accrued", "accrued per 100", "accrued interest", "accrued_per_100"],
    "market_value": ["market_value", "market value", "market value (usd)", "mv", "dirty value", "value"],
    "coupon": ["coupon", "coupon (%)", "cpn", "coupon rate"],
    "maturity": ["maturity", "maturity date", "final maturity"],
    "frequency": ["frequency", "coupon frequency", "freq"],
    "yield": ["yield", "ytw", "yield to worst", "yield to worst (%)", "ytm", "yield (%)"],
    "spread": ["spread", "spread_bp", "oas", "z_spread", "credit spread", "spread (bp)"],
    "duration": ["duration", "effective duration", "eff_duration", "effective_duration", "spread duration"],
    "dv01": ["dv01", "dv01s (usd)", "dv01 (usd)", "pv01", "dv01s"],
    "tenor": ["tenor", "tenor_years"],
    "issuer": ["issuer", "issuer_id", "issuer name", "obligor", "entity"],
    "issuer_type": ["issuer_type", "issuer type", "bond_type", "bond type"],
    "seniority": ["seniority", "rank", "ranking"],
    "callable": ["callable", "is_callable"],
    "country": ["country", "country of risk", "market of issue", "country of issue"],
    "sector": ["sector", "gics", "gics sector", "industry"],
    "debt_outstanding": ["debt_outstanding", "debt outstanding", "total debt", "debt_bn", "issuer debt"],
    "issue_size": ["issue_size", "issue size", "amount outstanding", "amt_out", "amount_outstanding"],
    "defaulted": ["defaulted", "in default"],
    "credit_class": ["credit_class", "credit etf class"],
    "rates_group": ["rates_group", "rates etf group"],
    "description": ["description", "name", "security description"],
}

# Index / Bloomberg industry names -> GICS level 1 (credit sector test).
SECTOR_TO_GICS1 = {
    "banking": "Financials", "banks": "Financials", "financial": "Financials", "financials": "Financials",
    "financial services": "Financials", "insurance": "Financials", "brokerage": "Financials",
    "finance companies": "Financials", "reits": "Real Estate", "reit": "Real Estate", "real estate": "Real Estate",
    "communications": "Communication Services", "communication services": "Communication Services",
    "media": "Communication Services", "telecommunications": "Communication Services",
    "consumer cyclical": "Consumer Discretionary", "consumer discretionary": "Consumer Discretionary",
    "consumer non-cyclical": "Consumer Staples", "consumer staples": "Consumer Staples",
    "capital goods": "Industrials", "industrials": "Industrials", "transportation": "Industrials",
    "healthcare": "Health Care", "health care": "Health Care", "pharmaceuticals": "Health Care",
    "technology": "Information Technology", "information technology": "Information Technology",
    "energy": "Energy", "basic industry": "Materials", "materials": "Materials", "chemicals": "Materials",
    "utility": "Utilities", "utilities": "Utilities", "electric": "Utilities",
}

DEFAULT_COUNTRY_BY_CCY = {"USD": "United States", "CAD": "Canada", "GBP": "United Kingdom", "JPY": "Japan",
                          "AUD": "Australia", "NZD": "New Zealand", "CHF": "Switzerland", "SEK": "Sweden",
                          "NOK": "Norway", "DKK": "Denmark"}

_ISSUER_DROP = {"144A", "REGS", "REG", "S", "MTN", "NOTE", "NOTES", "BOND", "BONDS", "REFERENCE", "BENCHMARK",
                "SR", "SENIOR", "UNSECURED", "SECURED", "SUB", "SUBORDINATED", "JR", "(2OLD)", "(OLD)", "FRN",
                "GTD", "CALLABLE", "BULLET", "DEB", "DEBENTURE", "UNSEC", "SR.", "GLOBAL"}


def _pick(df: pd.DataFrame, aliases) -> pd.Series | None:
    lookup = {str(c).strip().lower(): c for c in df.columns}
    for a in aliases:
        if a in lookup:
            return df[lookup[a]]
    return None


def _num(v) -> float:
    try:
        x = float(v)
        return x if not math.isnan(x) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or (isinstance(v, str) and not v.strip())


def issuer_from_description(desc: str) -> str:
    words = []
    for w in str(desc).upper().split():
        if "%" in w or re.match(r"^\d{1,2}/\d{1,2}/\d{2,4}$", w) or re.match(r"^\d+(\.\d+)?$", w):
            break
        words.append(w)
    kept = [w for w in words if w not in _ISSUER_DROP]
    return " ".join(kept or words).strip() or str(desc)


def classify_bond_type(type_text: str, desc: str = "") -> str:
    t = str(type_text or "").lower()
    for kind in ("securitized", "municipal", "agency", "sovereign"):
        if _has_word(t, BOND_TYPE_WORDS[kind]):
            return kind
    d = str(desc or "").upper()
    if re.search(r"\b(TREASURY|GILT|BUND|JGB)\b", d):
        return "sovereign"
    return "corporate"


def _has_word(text: str, words) -> bool:
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", text) for w in words)


def is_bond_type(type_text: str) -> bool:
    t = str(type_text or "").strip().lower()
    if not t or t in ("nan", "etf", "stock", "equity", "option"):
        return False
    if _has_word(t, ("convertible", "convert", "cds", "swap", "future", "option", "etf")):
        return False
    return any(_has_word(t, words) for words in BOND_TYPE_WORDS.values())


# ---------------------------------------------------------------------------
# Bond maths
# ---------------------------------------------------------------------------

def cash_flows(coupon_pct: float, years: float, freq: int) -> tuple[np.ndarray, np.ndarray]:
    """Times (years) and amounts (per 100 face) of the remaining cash flows."""
    years = max(float(years), 1e-6)
    if freq <= 0:
        return np.array([years]), np.array([100.0])
    step = 1.0 / freq
    n = max(1, int(math.ceil(years * freq - 1e-9)))
    t = years - step * np.arange(n)[::-1]
    t = t[t > 1e-9]
    cf = np.full(len(t), coupon_pct / freq)
    cf[-1] += 100.0
    return t, cf


def accrued_interest(coupon_pct: float, years: float, freq: int) -> float:
    if freq <= 0:
        return 0.0
    step = 1.0 / freq
    first = years - step * (max(1, int(math.ceil(years * freq - 1e-9))) - 1)
    return coupon_pct / freq * max(0.0, 1.0 - first / step)


def pv(t: np.ndarray, cf: np.ndarray, y: float, freq: int, shift=0.0) -> float:
    f = max(freq, 1)
    yy = np.maximum(y + np.asarray(shift, dtype=float), -0.99 * f)
    return float((cf / (1.0 + yy / f) ** (f * t)).sum())


def solve_yield(t, cf, dirty: float, freq: int) -> float:
    lo, hi = -0.05, 1.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if pv(t, cf, mid, freq) > dirty:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


@dataclass
class FixedIncome:
    """Fixed-income positions of a model (empty when the book has none)."""
    table: pd.DataFrame
    flows: dict = field(default_factory=dict)      # row index -> (times, cash flows per 100)
    curves: dict = field(default_factory=dict)     # currency -> (tenors, yields in decimals)
    warnings: list = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.table.empty

    def rows(self, mask=None) -> pd.DataFrame:
        return self.table if mask is None else self.table[mask]

    # ------------------------------------------------------------- revaluation
    def bond_return(self, i: int, shift_bp) -> float:
        """Price return of bond ``i`` when every cash flow's yield moves by ``shift_bp``.

        ``shift_bp`` is a number or a callable of cash-flow time (years) giving bp.
        """
        r = self.table.loc[i]
        t, cf = self.flows[i]
        s = shift_bp(t) if callable(shift_bp) else shift_bp
        s = np.asarray(s, dtype=float) / 1e4
        if not np.any(s):
            return 0.0
        p0 = pv(t, cf, r["ytw"], int(r["freq"]))
        p1 = pv(t, cf, r["ytw"], int(r["freq"]), s)
        return (p1 / p0 - 1.0) * r["dur_scale"]

    def bond_pnl(self, i: int, shift_bp) -> float:
        return float(self.table.at[i, "mv"] * self.bond_return(i, shift_bp))

    def curve_rate_bp(self, ccy: str, tenor) -> np.ndarray:
        tenors, ys = self.curves[ccy]
        return np.interp(np.asarray(tenor, dtype=float), tenors, ys) * 1e4


def _securities_lookup(sec: pd.DataFrame):
    recs = {} if sec is None or sec.empty else sec.to_dict("index")
    lower = {} if sec is None or sec.empty else {str(c).strip().lower(): c for c in sec.columns}

    def get(symbol, aliases, default=None):
        rec = recs.get(symbol)
        if rec is None:
            return default
        for a in aliases:
            if a in lower and not _missing(rec.get(lower[a])):
                return rec[lower[a]]
        return default
    return get


def build_fixed_income(pos_raw: pd.DataFrame, P: pd.DataFrame, sec_raw: pd.DataFrame, params: dict,
                       as_of) -> FixedIncome:
    """Collect the fixed-income rows of ``P`` (kinds bond / bond_etf / rate_linear)."""
    fi_rows = P[P["kind"].isin(["bond", "bond_etf", "rate_linear"])]
    warnings: list[str] = []
    if fi_rows.empty:
        return FixedIncome(table=pd.DataFrame(), warnings=warnings)
    fp, cp, rp = params["fixed_income"], params["credit"], params["rates"]
    base = params["base_currency"]
    sec = pd.DataFrame() if sec_raw is None or len(sec_raw) == 0 else sec_raw.copy()
    if len(sec):
        scol = _pick(sec, ["symbol", "ticker", "ric", "id", "cusip", "isin"])
        sec.index = scol.astype(str).str.strip()
        sec = sec[~sec.index.duplicated()]
    sget = _securities_lookup(sec)
    cols = {k: _pick(pos_raw, v) for k, v in FI_COLUMNS.items()}

    def col(name, i, aliases_sec=None):
        s = cols.get(name)
        v = s.iloc[i] if s is not None else None
        if _missing(v) and aliases_sec is not None:
            v = sget(P.at[i, "symbol"], aliases_sec)
        return None if _missing(v) else v

    core = set(fp["core_markets"])
    marg_mk, marg_ccy = set(fp["marginable_markets"]), set(fp["marginable_currencies"])
    house = [h.lower() for h in fp["house_issuers"]]
    flat_types = set(fp["flat_types"])
    out, flows, no_country = [], {}, []
    for i, r in fi_rows.iterrows():
        kind = r["kind"]
        sym = r["symbol"]
        desc = col("description", i, ["name", "description"]) or r.get("name") or sym
        ccy = r["currency"]
        fx = float(r["fx"])
        rec = dict(pos=i, symbol=sym, name=str(desc), kind=kind, currency=ccy, fx=fx, quantity=float(r["quantity"]),
                   mv=np.nan, ytw=np.nan, spread_bp=np.nan, T=np.nan, freq=int(fp["coupon_frequency"]),
                   coupon=np.nan, eff_dur=np.nan, dur_scale=1.0, dv01=np.nan, tenor=np.nan, issuer=None,
                   issuer_type=None, seniority="senior", callable=False, country=None, core=True, sector="Unknown",
                   debt_bn=np.nan, issue_share=np.nan, flat_reason="", credit=False, concentration=False, ir=False,
                   credit_class=None, rates_group=None, class_source="", is_future=False, short_term=False,
                   clean=np.nan, dirty=np.nan, sovereign_country=None)
        country = col("country", i, ["country", "country of risk"])
        if country:
            rec["country"] = str(country).strip()
        elif kind == "bond_etf":
            rec["country"] = params.get("default_etf_country", "United States")
        else:
            rec["country"] = DEFAULT_COUNTRY_BY_CCY.get(ccy, "Unknown")
            no_country.append(sym)
        rec["core"] = rec["country"] in core
        dur = _num(col("duration", i, ["duration", "effective duration"]))
        dv01 = _num(col("dv01", i, ["dv01"]))

        if kind == "bond":
            raw_type = str(r.get("raw_type", "") or "")
            itype = col("issuer_type", i, ["issuer_type", "bond_type"])
            itype = str(itype).strip().lower() if itype else classify_bond_type(raw_type, desc)
            if itype not in ("sovereign", "agency", "municipal", "securitized", "corporate"):
                itype = classify_bond_type(itype, desc)
            rec["issuer_type"] = itype
            face = float(r["quantity"])
            cpn = _num(col("coupon", i, ["coupon"]))
            mat = col("maturity", i, ["maturity"])
            if mat is None:
                raise ValueError(f"bond {sym}: missing maturity")
            T = max((pd.Timestamp(mat).date() - as_of).days, 1) / 365.25
            freq = col("frequency", i, ["frequency"])
            freq = int(_num(freq)) if freq is not None else int(fp["coupon_frequency"])
            cpn = 0.0 if math.isnan(cpn) else cpn
            t, cf = cash_flows(cpn, T, freq)
            clean = r["spot"] if not pd.isna(r["spot"]) else np.nan
            acc = _num(col("accrued", i, ["accrued"]))
            if math.isnan(acc):
                acc = accrued_interest(cpn, T, freq)
            y = _num(col("yield", i, ["yield", "ytw"]))
            if not math.isnan(y):
                y = y / 100.0
            if math.isnan(clean) and math.isnan(y):
                raise ValueError(f"bond {sym}: needs a clean price or a yield")
            if math.isnan(y):
                y = solve_yield(t, cf, clean + acc, freq)
            if math.isnan(clean):
                clean = pv(t, cf, y, freq) - acc
            mv = _num(col("market_value", i))
            mv = mv * fx if not math.isnan(mv) else face * (clean + acc) / 100.0 * fx
            bump = pv(t, cf, y, freq, 1e-4)
            p0 = pv(t, cf, y, freq)
            moddur = (p0 - bump) / p0 / 1e-4
            scale = dur / moddur if not math.isnan(dur) and moddur > 0 else 1.0
            callable_ = col("callable", i, ["callable"])
            if callable_ is None:
                callable_ = not math.isnan(dur) and dur < fp["callable_duration_ratio"] * moddur
            else:
                callable_ = str(callable_).strip().lower() in ("1", "true", "yes", "y", "t")
            issuer = col("issuer", i, ["issuer_id", "issuer"])
            if issuer is None:
                issuer = issuer_from_description(desc) if itype != "sovereign" else f"{rec['country']} sovereign"
            sen = col("seniority", i, ["seniority"])
            sen = str(sen).lower() if sen else ("sub" if re.search(r"\bSUB(ORD\w*)?\b|\bJR\b", str(desc).upper())
                                               else "senior")
            sen = "sub" if sen.startswith(("sub", "jun", "jr", "t1", "t2", "at1", "tier")) else "senior"
            sector = col("sector", i, ["gics sector", "sector"])
            sector = SECTOR_TO_GICS1.get(str(sector).strip().lower(), str(sector).strip()) if sector else "Unknown"
            if itype in ("sovereign", "agency"):
                sector = "Government" if itype == "sovereign" else "Agency"
            elif itype == "municipal":
                sector = "Municipal"
            debt = _num(col("debt_outstanding", i, ["debt_outstanding", "debt_bn", "total debt"]))
            if not math.isnan(debt) and debt > 1e4:   # given in currency units, not $bn
                debt = debt * fx / 1e9
            size = _num(col("issue_size", i, ["issue_size", "amount_outstanding", "amt_out"]))
            share = abs(face) / size if not math.isnan(size) and size > 0 else np.nan
            spread = _num(col("spread", i, ["spread", "spread_bp", "oas"]))
            rec.update(face=face, coupon=cpn, T=T, freq=freq, clean=clean, dirty=clean + acc, ytw=y, mv=mv,
                       eff_dur=dur if not math.isnan(dur) else moddur, dur_scale=scale, callable=bool(callable_),
                       issuer=str(issuer), seniority=sen, sector=sector, debt_bn=debt, issue_share=share,
                       spread_bp=spread, short_term=T < rp["short_term_years"], tenor=T)
            flows[i] = (t, cf)
            rec["dv01"] = mv * (p0 - bump) / p0 * scale
            defaulted = str(col("defaulted", i, ["defaulted"]) or "").strip().lower() in ("1", "true", "yes", "y")
            # ----- marginability / flat rate
            reason = ""
            if itype == "securitized" or raw_type.strip().lower() in flat_types:
                reason = "securitized product (non-marginable)"
            elif itype == "municipal" and not fp["muni_marginable"]:
                reason = "municipal bond (non-marginable)"
            elif defaulted:
                reason = "defaulted bond (non-marginable)"
            elif face > 0 and any(h in str(issuer).lower() or h.upper() in str(desc).upper() for h in house):
                reason = "issued by the clearing broker (long)"
            elif rec["country"] not in marg_mk or ccy not in marg_ccy:
                reason = "market or currency not marginable"
            elif itype not in ("sovereign",) and clean <= fp["min_corporate_price"]:
                reason = f"price at or below {fp['min_corporate_price']:g}"
            rec["flat_reason"] = reason
            sovereign_like = itype == "sovereign" or (itype == "agency" and fp["agency_treatment"] == "sovereign")
            if sovereign_like:
                rec["sovereign_country"] = rec["country"]
            ir_only = itype == "sovereign" and rec["country"] in fp["ir_only_sovereigns"]
            rec["credit"] = not reason and not ir_only
            rec["concentration"] = rec["credit"] and not (
                sovereign_like and rec["core"] and rec["country"] not in fp["concentration_sovereigns"])
            rec["ir"] = not reason
            rec["liq_table"] = "sovereign" if sovereign_like else "corporate"
        elif kind == "bond_etf":
            credit_cls, rates_grp, source = classify_etf(sym)
            o1, o2 = col("credit_class", i), col("rates_group", i)
            if o1 or o2:
                credit_cls, rates_grp, source = (o1 or None), (o2 or None), "input"
            if credit_cls is None and rates_grp is None:
                credit_cls, source = cp["default_etf_class"], "default"
                warnings.append(f"bond ETF {sym}: not in the methodology tables; treated as credit class "
                                f"'{credit_cls}' (set credit_class or rates_group to override)")
            elif source == "assumed":
                warnings.append(f"bond ETF {sym}: not named in the methodology; classed as "
                                f"{('credit ' + credit_cls) if credit_cls else ('rates ' + rates_grp)} (assumed)")
            mv = float(r["mv"])
            if math.isnan(dv01) and not math.isnan(dur):
                dv01 = mv * dur * 1e-4
            elif not math.isnan(dv01):
                dv01 = dv01 * fx
            rec["etf_aum"] = _num(sget(sym, ["market_cap", "aum", "fund size", "net assets"]))
            rec["etf_adv"] = _num(sget(sym, ["adv", "avg daily volume", "average daily volume"]))
            rec.update(mv=mv, eff_dur=dur, dv01=dv01, tenor=dur, credit_class=credit_cls, rates_group=rates_grp,
                       class_source=source, credit=credit_cls is not None, issuer=sym,
                       short_term=(not math.isnan(dur)) and dur < rp["short_term_years"])
            rec["ir"] = rates_grp is not None or (credit_cls is not None and rp["credit_etfs_in_ir"])
            if rec["ir"] and math.isnan(dv01) and rates_grp is None:
                rec["ir"] = False
                warnings.append(f"bond ETF {sym}: no duration or DV01, so no rates stress")
        else:  # rate_linear
            tenor = _num(col("tenor", i, ["tenor"]))
            mat = col("maturity", i)
            if math.isnan(tenor) and mat is not None:
                tenor = max((pd.Timestamp(mat).date() - as_of).days, 1) / 365.25
            if math.isnan(dv01) or math.isnan(tenor):
                raise ValueError(f"rate product {sym}: needs dv01 and tenor (or maturity)")
            raw_type = str(r.get("raw_type", "") or "").lower()
            rec.update(mv=float(r["mv"]) if not pd.isna(r["mv"]) else 0.0, dv01=dv01 * fx, tenor=tenor, ir=True,
                       is_future="future" in raw_type, short_term=tenor < rp["short_term_years"], eff_dur=tenor)
        out.append(rec)
    if no_country:
        warnings.append(f"{len(no_country)} fixed-income position(s) without a country: assumed from their currency "
                        f"({', '.join(no_country[:5])}{' ...' if len(no_country) > 5 else ''})")
    F = pd.DataFrame(out).set_index("pos", drop=False)
    fi = FixedIncome(table=F, flows=flows, warnings=warnings)
    fi.curves = _build_curves(fi, params, warnings)
    # Spreads: given, else yield minus the currency curve at maturity.
    bonds = F["kind"] == "bond"
    for i in F.index[bonds]:
        if math.isnan(F.at[i, "spread_bp"]):
            if F.at[i, "issuer_type"] == "sovereign" and F.at[i, "country"] in fp["ir_only_sovereigns"]:
                F.at[i, "spread_bp"] = 0.0
            else:
                F.at[i, "spread_bp"] = F.at[i, "ytw"] * 1e4 - float(fi.curve_rate_bp(F.at[i, "currency"], F.at[i, "T"]))
    return fi


def _build_curves(fi: FixedIncome, params: dict, warnings: list) -> dict:
    rp, fp = params["rates"], params["fixed_income"]
    F = fi.table
    curves = {}
    for ccy in F["currency"].unique():
        given = rp["curves"].get(ccy) or rp["curves"].get(str(ccy).lower())
        if given:
            pts = sorted((float(k), float(v) / 100.0) for k, v in given.items())
        else:
            sov = F[(F["kind"] == "bond") & (F["currency"] == ccy) & (F["issuer_type"] == "sovereign")
                    & F["country"].isin(fp["ir_only_sovereigns"])]
            pts = sorted(zip(sov["T"].astype(float), sov["ytw"].astype(float)))
            if pts:
                warnings.append(f"{ccy} curve: taken from the {len(pts)} sovereign bond yield(s) in the book "
                                f"(set [rates.curves.{ccy}] to use market rates)")
            else:
                pts = [(1.0, rp["default_rate"] / 100.0)]
                warnings.append(f"{ccy} curve: none given and no sovereign bonds held; flat {rp['default_rate']}% "
                                f"assumed (set [rates.curves.{ccy}])")
        curves[ccy] = (np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
    return curves
