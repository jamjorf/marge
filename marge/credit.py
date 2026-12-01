"""Credit stress (methodology pp.21-27).

Credit requirement = worst of {macro, sector, relative value, concentration}
                     + liquidation.

Bonds are revalued on spread moves (each cash flow's yield moves by the spread
shock). Credit ETFs are not exploded: they take the fixed price moves of
Table 22 for their class (macro up/down, RV up/down, minor-market move).

Curves are identified by issuer and seniority. Core-market losses and gains are
netted across all positions; in the macro scenarios new-market positions are
netted only within their country, only losses count, and core and new markets
do not offset.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .fixed_income import FixedIncome


def _term_move(p: dict, tenor) -> np.ndarray:
    return np.interp(np.asarray(tenor, dtype=float), p["term_tenors"], p["term_moves"])


class _Book:
    """Credit-stressed bonds and credit ETFs with vectorised scenario P&L."""

    def __init__(self, fi: FixedIncome, params: dict):
        self.fi, self.p = fi, params["credit"]
        F = fi.table
        self.B = F[(F["kind"] == "bond") & F["credit"].astype(bool)].copy()
        self.E = F[(F["kind"] == "bond_etf") & F["credit"].astype(bool)].copy()
        self.B["s"] = self.B["spread_bp"].clip(lower=0.0)
        self.B["curve"] = self.B["issuer"] + " | " + self.B["seniority"]
        self.B["group"] = np.where(self.B["core"], "core", self.B["country"])
        cls = params["credit"]["etf_classes"]
        self.etf_shock = np.array([cls.get(c, cls[params["credit"]["default_etf_class"]]) for c in self.E["credit_class"]]
                                  ) if len(self.E) else np.zeros((0, 5))

    def bonds(self, ds_bp) -> np.ndarray:
        """P&L of each bond for a per-bond spread move (bp)."""
        ds = np.broadcast_to(np.asarray(ds_bp, dtype=float), (len(self.B),))
        return np.array([self.fi.bond_pnl(i, d) for i, d in zip(self.B.index, ds)])

    def etfs(self, col: int, sign: float = 1.0) -> np.ndarray:
        if not len(self.E):
            return np.zeros(0)
        return self.E["mv"].to_numpy() * self.etf_shock[:, col] * sign

    def minor_etf(self) -> float:
        """3% minor-market move on all credit ETFs, the worse direction."""
        if not len(self.E):
            return 0.0
        up = float(self.etfs(4).sum())
        return min(up, -up, 0.0)


def _macro_aggregate(book: _Book, pnl: np.ndarray, etf_pnl: float) -> float:
    """Core netted together (with ETFs); new markets by country, losses only."""
    g = pd.Series(pnl, index=book.B.index).groupby(book.B["group"]).sum()
    core = float(g.get("core", 0.0)) + etf_pnl
    new = float(sum(min(v, 0.0) for k, v in g.items() if k != "core"))
    return min(core, 0.0) + new


def macro(book: _Book) -> dict:
    p, B = book.p, book.B
    s = B["s"].to_numpy()
    widen = np.where(B["core"], p["macro_widen"]["core"], p["macro_widen"]["new"]) * s
    widen = np.maximum(widen, p["min_widening_bp"])
    tighten = -np.where(B["core"], p["macro_tighten"]["core"], p["macro_tighten"]["new"]) * s
    tm = _term_move(p, B["T"].to_numpy())
    minor = book.minor_etf()
    pnl = {"widening": book.bonds(widen), "tightening": book.bonds(tighten),
           "steepening": book.bonds(s * tm), "flattening": book.bonds(-s * tm)}
    etf = {"widening": float(book.etfs(1).sum()), "tightening": float(book.etfs(0).sum()),
           "steepening": minor, "flattening": minor}
    scen = {k: _macro_aggregate(book, pnl[k], etf[k]) for k in pnl}
    gross = {k: float(pnl[k].sum() + etf[k]) for k in pnl}
    sub = (B["seniority"] == "sub").to_numpy()
    sw = book.bonds(np.where(sub, p["senior_widening"][1], p["senior_widening"][0]) * s)
    st = book.bonds(np.where(sub, p["senior_tightening"][1], p["senior_tightening"][0]) * s)
    senior = {"senior widening": float(sw.sum()), "senior tightening": float(st.sum())}
    a_name = min(scen, key=scen.get)
    b_name = min(senior, key=senior.get)
    a, b = min(scen[a_name], 0.0), min(senior[b_name], 0.0)
    return dict(total=a + b, spread=a, spread_scenario=a_name, seniority=b, seniority_scenario=b_name,
                scenarios=scen, scenario_bonds={k: float(v.sum()) for k, v in pnl.items()}, scenario_etfs=etf,
                gross=gross, bond_pnl=pnl, worst_bond_pnl=pnl[a_name])


def sector(book: _Book) -> dict:
    p, B = book.p, book.B
    s = B["s"].to_numpy()
    tm = _term_move(p, B["T"].to_numpy())
    scen = {"widening": book.bonds(np.maximum(p["sector_widen"] * s, p["min_widening_bp"])),
            "tightening": book.bonds(-p["sector_tighten"] * s),
            "steepening": book.bonds(s * tm), "flattening": book.bonds(-s * tm)}
    df = pd.DataFrame({k: pd.Series(v, index=B.index).groupby(B["sector"]).sum() for k, v in scen.items()})
    if df.empty:
        df = pd.DataFrame(columns=list(scen))
    df["loss"] = df[list(scen)].min(axis=1).clip(upper=0.0)
    df["scenario"] = df[list(scen)].idxmin(axis=1) if len(df) else []
    df = df.sort_values("loss")
    minor = book.minor_etf()
    top = df.head(2)
    total = float(top["loss"].sum()) + minor
    return dict(total=total, sectors=df.reset_index().rename(columns={"index": "sector"}), minor_etf=minor,
                top=list(top.index))


def _per_name(B: pd.DataFrame, key: str, *pnls) -> float:
    """Greatest loss per name across the given P&L vectors (zero if all gains), summed."""
    df = pd.DataFrame({f"x{j}": v for j, v in enumerate(pnls)}, index=B.index)
    g = df.groupby(B[key]).sum()
    return float(g.min(axis=1).clip(upper=0.0).sum()) if len(g) else 0.0


def relative_value(book: _Book) -> dict:
    p, B = book.p, book.B
    s = B["s"].to_numpy()
    sb = np.maximum(p["spread_basis"] * s, p["spread_basis_min_bp"])
    spread_basis = _per_name(B, "curve", book.bonds(sb), book.bonds(-sb))
    tm = _term_move(p, B["T"].to_numpy())
    term_basis = _per_name(B, "curve", book.bonds(s * tm), book.bonds(-s * tm))
    # Senior vs sub: names with both, senior +/-2.25% and sub +/-3% of spread.
    both = B.groupby("issuer")["seniority"].nunique()
    both = set(both[both > 1].index)
    ss = 0.0
    if both:
        m = B["issuer"].isin(both).to_numpy()
        sub = (B["seniority"] == "sub").to_numpy()
        f_sen, f_sub = p["senior_sub_basis"]
        combos = []
        for a in (1, -1):
            for b in (1, -1):
                shock = np.where(sub, b * f_sub, a * f_sen) * s * m
                combos.append(book.bonds(shock))
        ss = _per_name(B[m], "issuer", *[c[m] for c in combos])
    cb = np.maximum(p["cds_bond_basis"] * s, p["cds_bond_basis_min_bp"])
    cds_bond = _per_name(B, "issuer", book.bonds(cb), book.bonds(-cb))
    parts = {"spread_basis": spread_basis, "term_basis": term_basis, "senior_sub_basis": ss, "index_basis": 0.0,
             "cds_bond_basis": cds_bond}
    two = sorted(parts.values())[:2]
    etf_rv = min(float(book.etfs(2).sum()), float(book.etfs(3).sum()), 0.0) if len(book.E) else 0.0
    return dict(total=float(sum(two)) + etf_rv, parts=parts, etf_rv=etf_rv,
                top=sorted(parts, key=parts.get)[:2])


def _crash_pnl(book: _Book, i, s: float) -> float:
    p, F = book.p, book.fi.table
    r = F.loc[i]
    rec = p["recovery"]["sub" if r["seniority"] == "sub" else "senior"]
    face = r["face"] * r["fx"]
    jtr = rec * face - r["mv"]
    jtr10 = max(rec - p["jtr_extra_loss"], 0.0) * face - r["mv"]
    j0 = -r["mv"]
    j100 = face - r["mv"]
    worst = min(j0, j100)
    if r["core"]:
        b1, b2, b3, b4 = p["core_crash_breaks"]
        no_spread = r["callable"] and s < p["callable_no_spread_shock_bp"]
        a = jtr if no_spread else book.fi.bond_pnl(i, p["crash_shock_bp"])
        if s <= b1:
            return a
        if s <= b2:
            w = (s - b1) / (b2 - b1)
            return (1 - w) * a + w * jtr
        if s <= b3:
            return jtr
        if s <= b4:
            w = (s - b3) / (b4 - b3)
            return (1 - w) * jtr + w * worst
        return worst
    b1, b2, b3 = p["new_crash_breaks"]
    if s <= b1:
        return jtr
    if s <= b2:
        w = (s - b1) / (b2 - b1)
        return (1 - w) * jtr + w * jtr10
    if s <= b3:
        w = (s - b2) / (b3 - b2)
        return (1 - w) * jtr10 + w * j0
    return j0


def concentration(book: _Book, macro_res: dict) -> dict:
    p, B = book.p, book.B
    C = B[B["concentration"].astype(bool)]
    crash = pd.Series([_crash_pnl(book, i, s) for i, s in zip(C.index, C["s"])], index=C.index, dtype=float)
    surge_bp = -np.maximum(p["surge_tighten"] * C["s"].to_numpy(), p["surge_min_bp"])
    surge = pd.Series([book.fi.bond_pnl(i, d) for i, d in zip(C.index, surge_bp)], index=C.index, dtype=float)
    ent = pd.DataFrame({"crash": crash, "surge": surge, "core": C["core"]}).groupby(C["issuer"]).agg(
        crash=("crash", "sum"), surge=("surge", "sum"), core=("core", "all"))
    mm_crash = min(p["minor_market_share"] * macro_res["scenarios"]["widening"], 0.0)
    mm_surge = min(p["minor_market_share"] * macro_res["scenarios"]["tightening"], 0.0)
    minor = book.minor_etf()
    crash_worst = float(min(ent["crash"].min(), 0.0)) if len(ent) else 0.0
    surge_worst = float(min(ent["surge"].min(), 0.0)) if len(ent) else 0.0
    single_crash = crash_worst + mm_crash + minor
    single_surge = surge_worst + mm_surge + minor
    single = min(single_crash, single_surge)
    single_name = None
    if len(ent):
        col = "crash" if single_crash <= single_surge else "surge"
        if ent[col].min() < 0:
            single_name = ent[col].idxmin()
    ent["loss"] = ent[["crash", "surge"]].min(axis=1).clip(upper=0.0)
    share = np.where(ent["core"], p["five_name_share"]["core"], p["five_name_share"]["new"])
    ent["five_loss"] = ent["loss"] * share
    top5 = ent.sort_values("five_loss").head(int(p["five_name_count"]))
    five = float(top5["five_loss"].sum()) + min(mm_crash, mm_surge) + minor
    return dict(total=min(single, five), single=single, single_name=single_name,
                single_direction="crash" if single_crash <= single_surge else "surge", single_crash=single_crash,
                single_surge=single_surge, five=five, five_names=list(top5.index), minor_market_crash=mm_crash,
                minor_market_surge=mm_surge, minor_etf=minor,
                entities=ent.sort_values("loss").reset_index().rename(columns={"index": "issuer"}))


# ---------------------------------------------------------------------------
# Liquidation
# ---------------------------------------------------------------------------

def _basic_corporate(p: dict, spread: float, debt_bn: float) -> float:
    debts = p["liq_debt_bn"]
    rows = np.array([np.interp(spread, p["liq_spreads"], row) for row in p["liq_corporate"]])
    d = debts[0] if math.isnan(debt_bn) else debt_bn
    return float(np.interp(d, debts, rows)) / 100.0


def _basic_sovereign(p: dict, spread: float) -> float:
    return float(np.interp(spread, p["liq_sov_spreads"], p["liq_sovereign"])) / 100.0


def _issue_overlay(p: dict, share: float, spread: float, rate: float) -> float:
    """Charge rate after the Table 26 overlay, applied by portion of the issue held."""
    if math.isnan(share) or share <= 0:
        return rate
    lo, hi = p["liq_issue_breaks"]
    a = min(share, lo)
    b = max(0.0, min(share, hi) - lo)
    c = max(0.0, share - hi)
    if spread >= p["liq_high_spread_bp"]:
        b_rate = p["liq_cap"]
    else:
        b_rate = rate * p["liq_issue_factor_mid"]
    return (a * rate + b * b_rate + c * p["liq_cap"]) / share


def liquidation(fi: FixedIncome, params: dict, dominant_pnl: pd.Series | None = None) -> dict:
    p = params["credit"]
    F = fi.table
    rows = []
    bonds = F[(F["kind"] == "bond") & F["ir"].astype(bool)]   # every marginable bond
    for i, r in bonds.iterrows():
        s = max(float(r["spread_bp"]), 0.0) if not math.isnan(r["spread_bp"]) else 0.0
        if r.get("liq_table") == "sovereign" or r["issuer_type"] == "sovereign":
            rate = _basic_sovereign(p, s)
            basis = "Table 27 sovereign"
        else:
            rate = _basic_corporate(p, s, r["debt_bn"]) * (1 + (p["liq_sub_factor"] if r["seniority"] == "sub" else 0))
            basis = "Graph 25 corporate"
        rate = _issue_overlay(p, r["issue_share"], s, rate)
        if not r["core"]:
            rate = max(rate, p["liq_em_floor"])
        charge = -rate * abs(r["mv"])
        if dominant_pnl is not None and i in dominant_pnl.index:
            cap = -p["liq_cap"] * abs(r["mv"]) - min(float(dominant_pnl[i]), 0.0)
            charge = max(charge, min(cap, 0.0))
        rows.append(dict(symbol=r["symbol"], name=r["name"], market_value=r["mv"], spread_bp=s,
                         debt_bn=r["debt_bn"], issue_share=r["issue_share"], basis=basis, rate=rate, charge=charge))
    etfs = F[(F["kind"] == "bond_etf") & F["credit"].astype(bool)]
    for i, r in etfs.iterrows():
        mv = float(r["mv"])
        aum, adv = float(r.get("etf_aum", np.nan)), float(r.get("etf_adv", np.nan))
        px = abs(mv / r["quantity"]) if r["quantity"] else np.nan
        if mv >= 0:
            conc = 0.0 if math.isnan(aum) or aum <= 0 else p["etf_conc_mult"] * (mv / aum) ** 2
            rate = min(max(p["etf_long_min"], conc), p["etf_long_cap"])
            basis = "credit ETF long"
        else:
            rate = 0.0
            if not math.isnan(adv) and adv > 0 and not math.isnan(px) and px > 0:
                days = abs(mv) / (adv * px)
                if days > 1:
                    rate = min(p["etf_short_cap"], p["etf_short_rate"] * (days - 1))
            basis = "credit ETF short"
        rows.append(dict(symbol=r["symbol"], name=r["name"], market_value=mv, spread_bp=np.nan, debt_bn=np.nan,
                         issue_share=np.nan, basis=basis, rate=rate, charge=-rate * abs(mv)))
    df = pd.DataFrame(rows, columns=["symbol", "name", "market_value", "spread_bp", "debt_bn", "issue_share", "basis",
                                     "rate", "charge"])
    return dict(total=float(df["charge"].sum()) if len(df) else 0.0, positions=df.sort_values("charge"))


def credit_stress(fi: FixedIncome, params: dict) -> dict:
    empty = dict(total=0.0, stress=0.0, dominant=None, liquidity=0.0, scenarios={})
    if fi is None or fi.empty:
        return empty
    book = _Book(fi, params)
    if not len(book.B) and not len(book.E):
        liq = liquidation(fi, params)
        return dict(empty, total=liq["total"], liquidity=liq["total"], liquidation=liq)
    m = macro(book)
    s = sector(book)
    rv = relative_value(book)
    c = concentration(book, m)
    scen = {"macro": m["total"], "sector": s["total"], "relative_value": rv["total"], "concentration": c["total"]}
    dom = min(scen, key=scen.get)
    dom_pnl = None
    if dom == "macro":
        dom_pnl = pd.Series(m["worst_bond_pnl"], index=book.B.index)
    liq = liquidation(fi, params, dom_pnl)
    stress = min(scen[dom], 0.0)
    return dict(total=stress + liq["total"], stress=stress, dominant=dom, scenarios=scen, liquidity=liq["total"],
                macro=m, sector=s, relative_value=rv, concentration=c, liquidation=liq,
                bonds=book.B, etfs=book.E)
