"""Interest-rate stress (methodology pp.30-34 and Appendix 5).

IR requirement = - SRSS(yield curve shock, vol shock, yield curve dispersion,
                        basis loss) + vega liquidation.

Spot shocks are percentages of (current rate + 300bp) at each tenor, from the
currency tables (39-46 single scenarios, 47-54 combinations). Bonds are revalued
cash flow by cash flow. Bond ETFs whose rate exposure is a single currency are
treated as a forward of that currency at the ETF's duration (the "Non GLB" rule),
using their DV01. GLB ETFs, and rates ETFs without a duration, take the Table 31
price shocks of their group. Futures and swaps are entered by DV01 and tenor.

Bond options are not marginable (flat rate), so the vol shock and vega
liquidation are zero.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .fixed_income import FixedIncome, pv
from .ir_tables import IR_COMBO_SHOCKS, IR_PCT_SHOCKS

SINGLE = ["parallel up", "parallel down", "term flat", "term steep", "curvature down", "curvature up"]
COMBO_NAMES = [f"parallel {p} / term {t} / curve {c}" for p in ("down", "unch", "up")
               for t in ("down", "unch", "up") for c in ("down", "unch", "up")]
COMBO_SIGNS = [(p, t, c) for p in (-1, 0, 1) for t in (-1, 0, 1) for c in (-1, 0, 1)]


def _tenor(label: str) -> float:
    return float(label[:-1]) / (12.0 if label.endswith("m") else 1.0)


class _Tables:
    def __init__(self, ccy: str):
        pct = IR_PCT_SHOCKS[ccy]
        rows = {k: v for k, v in pct.items() if k not in ("LT", "ST")}
        items = sorted((_tenor(k), v) for k, v in rows.items())
        short = [(t, v) for t, v in items if t < 5.0]
        long = [(t, v) for t, v in items if t >= 5.0]
        self.short_t = np.array([t for t, _ in short] + [5.0])
        self.short_v = np.array([v for _, v in short] + [pct["LT"]])
        self.long_t = np.array([4.0] + [t for t, _ in long])
        self.long_v = np.array([pct["ST"]] + [v for _, v in long])
        combo = sorted((_tenor(k), v) for k, v in IR_COMBO_SHOCKS[ccy].items())
        self.combo_t = np.array([t for t, _ in combo])
        self.combo_v = np.array([v for _, v in combo])

    def pct(self, col: int, t, short: bool) -> np.ndarray:
        if col >= 100:
            return np.interp(t, self.combo_t, self.combo_v[:, col - 100])
        if short:
            return np.interp(t, self.short_t, self.short_v[:, col])
        return np.interp(t, self.long_t, self.long_v[:, col])


class _RatesBook:
    def __init__(self, fi: FixedIncome, params: dict):
        self.fi, self.p = fi, params["rates"]
        F = fi.table
        self.R = F[F["ir"].astype(bool)].copy()
        groups = self.p["etf_groups"]
        price_mode, curve = [], []
        for _, r in self.R.iterrows():
            grp = r["rates_group"] if isinstance(r["rates_group"], str) else None
            exposure = groups.get(grp, groups["Default"])[1] if grp else r["currency"]
            glb = r["kind"] == "bond_etf" and (exposure == "GLB" or math.isnan(r["dv01"]))
            price_mode.append(glb)
            curve.append("GLB" if exposure == "GLB" and glb else (exposure if grp and glb else r["currency"]))
        self.R["price_mode"] = price_mode
        self.R["curve"] = curve
        self.warnings = []
        self.tables = {}
        for c in self.R.loc[~self.R["price_mode"], "curve"].unique():
            key = c if c in IR_PCT_SHOCKS else "USD"
            if key != c:
                self.warnings.append(f"no IR shock table for {c}: USD table used")
            self.tables[c] = _Tables(key)
        self.shift = float(self.p["rate_shift_bp"])

    # ------------------------------------------------------------ shocks (bp)
    def _floor(self, r, t) -> np.ndarray:
        fl = self.p["parallel_floor_bp"]
        base = float(fl.get(r["curve"], fl["default"]))
        floor = np.full(np.shape(t), base, dtype=float)
        cty = r.get("sovereign_country") if r["kind"] == "bond" else None
        if r["curve"] == "EUR" and isinstance(cty, str) and cty in self.p["eur_govt_floors"]:
            pts = self.p["eur_govt_floors"][cty]
            floor = np.maximum(floor, np.interp(t, [x[0] for x in pts], [x[1] for x in pts]))
        return floor

    def shock_bp(self, r, col: int, t) -> np.ndarray:
        t = np.asarray(t, dtype=float)
        tb = self.tables[r["curve"]]
        rate = self.fi.curve_rate_bp(r["currency"], t) if r["currency"] in self.fi.curves else 400.0
        s = (rate + self.shift) * tb.pct(col, t, bool(r["short_term"])) / 100.0
        if col in (0, 1):
            s = np.sign(s) * np.maximum(np.abs(s), self._floor(r, t))
        return s

    def position_pnl(self, i, col: int) -> float:
        r = self.R.loc[i]
        if r["price_mode"]:
            grp = r["rates_group"] if isinstance(r["rates_group"], str) else "Default"
            sh = np.array(self.p["etf_groups"].get(grp, self.p["etf_groups"]["Default"])[0]) / 100.0
            if col >= 100:
                a, b, c = COMBO_SIGNS[col - 100]
                move = a * sh[3] + b * sh[4] + c * sh[5]
            else:
                move = [sh[0], -sh[0], sh[1], -sh[1], -sh[2], sh[2]][col]
            return float(-r["mv"] * move)
        if r["kind"] == "bond":
            return self.fi.bond_pnl(i, lambda t: self.shock_bp(r, col, t))
        return float(-r["dv01"] * self.shock_bp(r, col, r["tenor"]))

    def scenario(self, col: int) -> pd.Series:
        return pd.Series([self.position_pnl(i, col) for i in self.R.index], index=self.R.index, dtype=float)

    # ---------------------------------------------------- key-rate DV01 by bucket
    def key_rate_dv01(self, bonds_only: bool = False) -> pd.DataFrame:
        edges = self.p["bucket_edges"]
        labels = [f"{edges[k]}-{edges[k + 1]}y" if edges[k + 1] < 1000 else f">{edges[k]}y"
                  for k in range(len(edges) - 1)]
        rows = []
        for i, r in self.R[~self.R["price_mode"]].iterrows():
            if bonds_only and r["kind"] != "bond":
                continue
            if r["kind"] == "bond":
                t, cf = self.fi.flows[i]
                f = int(r["freq"])
                y = r["ytw"]
                p0 = pv(t, cf, y, f)
                d = cf / (1 + y / f) ** (f * t) - cf / (1 + (y + 1e-4) / f) ** (f * t)
                dv = r["mv"] * r["dur_scale"] * d / p0
                ts = t
            else:
                dv, ts = np.array([r["dv01"]]), np.array([r["tenor"]])
            b = np.clip(np.searchsorted(edges, ts, side="right") - 1, 0, len(labels) - 1)
            for k, v in zip(b, dv):
                rows.append(dict(curve=r["curve"], bucket=labels[k], bucket_index=k, dv01=float(v),
                                 kind="future" if r["is_future"] else r["kind"]))
        df = pd.DataFrame(rows, columns=["curve", "bucket", "bucket_index", "dv01", "kind"])
        return df


def _losses_by_curve(book: _RatesBook, pnl: pd.Series, mask=None) -> float:
    s = pnl if mask is None else pnl[mask]
    g = s.groupby(book.R.loc[s.index, "curve"]).sum()
    return float(g.clip(upper=0.0).sum())


def rates_stress(fi: FixedIncome, params: dict) -> dict:
    empty = dict(total=0.0, yield_curve=0.0, dispersion=0.0, basis=0.0, vol=0.0, vega_liquidation=0.0,
                 dominant=None, components={})
    if fi is None or fi.empty or not fi.table["ir"].astype(bool).any():
        return empty
    book = _RatesBook(fi, params)
    R = book.R
    short = R["short_term"].astype(bool)
    pnl = {k: book.scenario(k) for k in range(6)}
    combo = {k: book.scenario(100 + k) for k in range(27)}
    parallel = {SINGLE[k]: _losses_by_curve(book, pnl[k]) for k in (0, 1)}
    term_s = {SINGLE[k]: _losses_by_curve(book, pnl[k], short) for k in (2, 3)}
    term_l = {SINGLE[k]: _losses_by_curve(book, pnl[k], ~short) for k in (2, 3)}

    def curv(mask):
        a = pnl[4][mask].groupby(R.loc[mask, "curve"]).sum()
        b = pnl[5][mask].groupby(R.loc[mask, "curve"]).sum()
        return float(np.minimum(np.minimum(a, b), 0.0).sum()) if len(a) else 0.0

    cmat = pd.DataFrame({COMBO_NAMES[k]: v.groupby(R["curve"]).sum() for k, v in combo.items()})
    combo_worst = float(cmat.min(axis=1).clip(upper=0.0).sum()) if len(cmat) else 0.0
    combo_name = cmat.sum(axis=0).idxmin() if len(cmat) else None
    comps = {"parallel": min(parallel.values()), "term (short)": min(term_s.values()),
             "term (long)": min(term_l.values()), "curvature (short)": curv(short),
             "curvature (long)": curv(~short), "combination": combo_worst}
    dominant = min(comps, key=comps.get)
    yc = min(min(comps.values()), 0.0)

    kr = book.key_rate_dv01()
    disp_bp = book.p["dispersion_bp"]
    if len(kr):
        b = kr.groupby(["curve", "bucket_index", "bucket"], as_index=False)["dv01"].sum()
        b["loss"] = -b["dv01"].abs() * b["curve"].map(lambda c: float(disp_bp.get(c, disp_bp["default"])))
        dispersion = -math.sqrt(float((b["loss"] ** 2).sum()))
    else:
        b = pd.DataFrame(columns=["curve", "bucket_index", "bucket", "dv01", "loss"])
        dispersion = 0.0

    # Basis: bonds vs futures by tenor bucket, scaled by the futures/bond DV01 ratio.
    basis_rows = []
    if len(kr):
        edges = book.p["bucket_edges"]
        for (c, k, lab), g in kr.groupby(["curve", "bucket_index", "bucket"]):
            bond = float(g.loc[g["kind"] == "bond", "dv01"].sum())
            fut = float(g.loc[g["kind"] == "future", "dv01"].sum())
            if c == "USD" or c in book.p["basis_bp"]:
                tbl = book.p["basis_bp"].get(c, book.p["basis_bp"]["USD"])
                shock = float(np.interp(min(edges[k + 1], 30), book.p["basis_tenors"], tbl))
            else:
                shock = float(book.p["basis_default_bp"])
            scale = min(1.0, abs(fut) / abs(bond)) if bond and fut and np.sign(fut) != np.sign(bond) else 0.0
            basis_rows.append(dict(curve=c, bucket=lab, bond_dv01=bond, future_dv01=fut, shock_bp=shock,
                                   scale=scale, loss=-abs(bond) * shock * scale))
    basis_df = pd.DataFrame(basis_rows, columns=["curve", "bucket", "bond_dv01", "future_dv01", "shock_bp",
                                                 "scale", "loss"])
    by_ccy = basis_df.groupby("curve")["loss"].sum() if len(basis_df) else pd.Series(dtype=float)
    basis = -math.sqrt(float((by_ccy ** 2).sum())) if len(by_ccy) else 0.0

    total = -math.sqrt(yc ** 2 + dispersion ** 2 + basis ** 2)
    positions = R[["symbol", "kind", "curve", "dv01", "tenor", "short_term", "price_mode"]].copy()
    for k in range(6):
        positions[SINGLE[k]] = pnl[k]
    return dict(total=total, yield_curve=yc, dominant=dominant, components=comps, parallel=parallel,
                term_short=term_s, term_long=term_l, combination_scenario=combo_name, dispersion=dispersion,
                basis=basis, vol=0.0, vega_liquidation=0.0, buckets=b, basis_buckets=basis_df,
                positions=positions, combinations=cmat, warnings=book.warnings)
