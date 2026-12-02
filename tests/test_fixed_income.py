"""Tests for the credit and interest-rate stresses (bonds, bond ETFs, rate futures)."""

from __future__ import annotations

import datetime as dt
import io
import math
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
import pandas as pd

from marge import build_model, compute, load_params
from marge.cli import main
from marge.credit import _basic_corporate, _issue_overlay
from marge.fixed_income import cash_flows, issuer_from_description, pv
from marge.rates import _Tables

AS_OF = dt.date(2026, 11, 16)
EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "bonds"
CURVE = {"rates": {"curves": {"USD": {"1": 4.0, "30": 4.0}}}}


def bond(symbol, qty=1_000_000, coupon=5.0, maturity="2031-11-16", yld=5.0, **kw):
    return dict(symbol=symbol, type=kw.pop("type", "corporate"), quantity=qty, coupon=coupon, maturity=maturity,
                **{"yield": yld}, country=kw.pop("country", "United States"), currency="USD",
                sector=kw.pop("sector", "Industrials"), issuer=kw.pop("issuer", symbol),
                debt_outstanding=kw.pop("debt", 10.0), **kw)


def run(rows, securities=None, overrides=None):
    params = load_params(overrides={**CURVE, **(overrides or {})})
    m = build_model(pd.DataFrame(rows), pd.DataFrame(securities) if securities else None, None, params, AS_OF)
    return m, compute(m)


class MethodologyExamples(unittest.TestCase):
    def test_rate_regime_examples(self):
        # p.46: high-rate regime curvature up at 3m, rate 301.14bp, shock -4.2% -> -25bp.
        t = _Tables("USD")
        self.assertAlmostEqual(t.pct(5, 0.25, True), -4.2)
        self.assertEqual(round((301.14 + 300) * t.pct(5, 0.25, True) / 100), -25)
        # Low-rate regime term flat at 4y, rate 57.62bp, shock -5.4% -> -19bp.
        self.assertAlmostEqual(t.pct(2, 4.0, True), -5.4)
        self.assertEqual(round((57.62 + 300) * t.pct(2, 4.0, True) / 100), -19)

    def test_ten_year_example(self):
        # p.31: a 10y rate of 100bp shocked 10% moves (100 + 300) * 10% = 40bp.
        self.assertAlmostEqual((100 + 300) * 0.10, 40.0)

    def test_issue_overlay_example(self):
        # p.27: holding 6% of an issue gives F2 = 1 * 5/6 + 1.5 * 1/6 = 1.083.
        p = load_params()["credit"]
        self.assertAlmostEqual(_issue_overlay(p, 0.06, 100.0, 1.0), 1 * 5 / 6 + 1.5 / 6)
        self.assertAlmostEqual(_issue_overlay(p, 0.06, 600.0, 0.03), (0.05 * 0.03 + 0.01 * 1.0) / 0.06)

    def test_graph25_corner_values(self):
        p = load_params()["credit"]
        self.assertAlmostEqual(_basic_corporate(p, 0.0, 10.0), 0.030)
        self.assertAlmostEqual(_basic_corporate(p, 3000.0, 0.3), 0.240)
        self.assertAlmostEqual(_basic_corporate(p, 250.0, 1.0), 0.094)

    def test_combination_tables_complete(self):
        from marge.ir_tables import IR_COMBO_SHOCKS, IR_PCT_SHOCKS
        for ccy, rows in IR_COMBO_SHOCKS.items():
            self.assertTrue(all(len(v) == 27 for v in rows.values()), ccy)
            # Parallel unch / term unch / curve unch is the zero scenario.
            self.assertTrue(all(v[13] == 0.0 for v in rows.values()), ccy)
        for ccy, rows in IR_PCT_SHOCKS.items():
            self.assertIn("LT", rows)
            self.assertIn("ST", rows)
            self.assertTrue(all(len(v) == 6 for v in rows.values()), ccy)


class BondMaths(unittest.TestCase):
    def test_par_bond(self):
        t, cf = cash_flows(5.0, 5.0, 2)
        self.assertEqual(len(t), 10)
        self.assertAlmostEqual(pv(t, cf, 0.05, 2), 100.0, places=8)

    def test_issuer_from_description(self):
        self.assertEqual(issuer_from_description("FHLMC REFERENCE NOTE 6.25% 07/15/2032"), "FHLMC")
        self.assertEqual(issuer_from_description("BANK OF AMERICA CORP MTN 5.47% 01/23/2035"), "BANK OF AMERICA CORP")

    def test_dv01_sign_and_size(self):
        m, _ = run([bond("A")])
        r = m.fi.table.iloc[0]
        self.assertGreater(r["dv01"], 0)
        self.assertAlmostEqual(r["dv01"], r["mv"] * r["eff_dur"] * 1e-4, delta=r["dv01"] * 0.01)


class CreditTests(unittest.TestCase):
    def test_short_credit_etf_tightening(self):
        # Short $1m of LQD (named in Table 55: +8% macro up) loses $80k when spreads tighten.
        m, res = run([dict(symbol="LQD", type="etf", quantity=-10000, price=100.0, duration=8.0)])
        mac = res.credit["macro"]
        self.assertAlmostEqual(mac["scenarios"]["tightening"], -80_000.0)
        self.assertAlmostEqual(res.credit["relative_value"]["etf_rv"], -50_000.0)
        self.assertAlmostEqual(res.credit["sector"]["minor_etf"], -30_000.0)

    def test_widening_scenario(self):
        # Core bond with 100bp spread widens 100% of spread (100bp).
        m, res = run([bond("A", yld=5.0)])     # curve 4% -> spread 100bp
        F = m.fi.table
        self.assertAlmostEqual(F.iloc[0]["spread_bp"], 100.0, places=6)
        expected = m.fi.bond_pnl(F.index[0], 100.0)
        self.assertAlmostEqual(res.credit["macro"]["scenarios"]["widening"], expected)

    def test_minimum_widening(self):
        m, res = run([bond("A", yld=4.05)])    # 5bp spread -> 20bp minimum
        self.assertAlmostEqual(res.credit["macro"]["scenario_bonds"]["widening"],
                               m.fi.bond_pnl(m.fi.table.index[0], 20.0))

    def test_new_market_losses_only_by_country(self):
        rows = [bond("MX", country="Mexico", yld=7.0), bond("MXS", qty=-1_000_000, country="Mexico", yld=7.0),
                bond("BR", country="Chile", yld=7.0)]
        params = {"fixed_income": {"marginable_markets": ["United States", "Mexico", "Chile"]}}
        m, res = run(rows, overrides=params)
        # Mexico long and short net to ~0; Chile is a pure loss with the 150% widening.
        s = m.fi.table.loc[m.fi.table["symbol"] == "BR", "spread_bp"].iloc[0]
        chile = m.fi.bond_pnl(m.fi.table.index[2], 1.5 * s)
        self.assertAlmostEqual(res.credit["macro"]["scenarios"]["widening"], chile, delta=1.0)

    def test_concentration_crash_buckets(self):
        p = load_params(overrides=CURVE)
        # 100bp spread: +500bp shock.
        m, res = run([bond("IG", yld=5.0)])
        c = res.credit["concentration"]["entities"].set_index("issuer")
        self.assertAlmostEqual(c.loc["IG", "crash"], m.fi.bond_pnl(m.fi.table.index[0], 500.0))
        # 300bp spread: jump to 40% recovery.
        m, res = run([bond("HY", yld=7.0)])
        r = m.fi.table.iloc[0]
        c = res.credit["concentration"]["entities"].set_index("issuer")
        self.assertAlmostEqual(c.loc["HY", "crash"], 0.40 * 1_000_000 - r["mv"])
        self.assertEqual(p["credit"]["recovery"]["senior"], 0.40)

    def test_us_treasuries_are_rates_only(self):
        m, res = run([bond("UST", type="treasury", yld=4.0, issuer=None)])
        r = m.fi.table.iloc[0]
        self.assertFalse(r["credit"])
        self.assertTrue(r["ir"])
        self.assertEqual(res.credit["stress"], 0.0)
        self.assertAlmostEqual(res.credit["liquidity"], -0.002 * r["mv"])   # Table 27 at zero spread

    def test_liquidation_subordinated(self):
        m, res = run([bond("SUB1", yld=4.0, seniority="sub")])
        liq = res.credit["liquidation"]["positions"].iloc[0]
        self.assertAlmostEqual(liq["rate"], 0.03 * 1.3)


class FlatRateTests(unittest.TestCase):
    def test_munis_and_house_paper(self):
        rows = [bond("MUNI1", type="municipal"), bond("GS1", issuer="Goldman Sachs Group Inc"),
                bond("GS2", qty=-1_000_000, issuer="Goldman Sachs Group Inc")]
        m, res = run(rows)
        reasons = dict(zip(res.addons["positions"]["symbol"], res.addons["positions"]["reason"]))
        self.assertIn("MUNI1", reasons)
        self.assertIn("GS1", reasons)
        self.assertNotIn("GS2", reasons)      # only long house paper is flat rated
        mv = m.fi.table.set_index("symbol")["mv"]
        self.assertAlmostEqual(res.addon, -(mv["MUNI1"] + mv["GS1"]))

    def test_muni_switch(self):
        m, res = run([bond("MUNI1", type="municipal")], overrides={"fixed_income": {"muni_marginable": True}})
        self.assertEqual(res.addon, 0.0)
        self.assertLess(res.credit["total"], 0.0)

    def test_low_price_corporate(self):
        m, res = run([bond("JUNK", coupon=2.0, yld=40.0)])
        self.assertIn("price", res.addons["positions"]["reason"].iloc[0])


class RatesTests(unittest.TestCase):
    def test_parallel_shock_level(self):
        # Rates at 4%: (400 + 300) * 9.5% = 66.5bp parallel move on a long-term USD bond.
        m, res = run([bond("UST", type="treasury", yld=4.0, maturity="2036-11-16", issuer=None)])
        i = m.fi.table.index[0]
        expected = m.fi.bond_pnl(i, 66.5)
        self.assertAlmostEqual(res.rates["parallel"]["parallel up"], expected, places=6)

    def test_parallel_floor(self):
        # Rates at 0%: (0 + 300) * 9.5% = 28.5bp, floored at 40bp.
        overrides = {"rates": {"curves": {"USD": {"1": 0.0, "30": 0.0}}}}
        m, res = run([bond("UST", type="treasury", yld=0.0, coupon=0.5, maturity="2036-11-16", issuer=None)],
                     overrides=overrides)
        i = m.fi.table.index[0]
        self.assertAlmostEqual(res.rates["parallel"]["parallel up"], m.fi.bond_pnl(i, 40.0), places=6)

    def test_future_hedge_and_basis(self):
        rows = [bond("UST", type="treasury", yld=4.0, maturity="2033-11-16", issuer=None)]
        m0, _ = run(rows)
        dv = m0.fi.table.iloc[0]["dv01"]
        rows.append(dict(symbol="TY", type="bond_future", quantity=-10, dv01=-dv, tenor=7.0, currency="USD"))
        m, res = run(rows)
        self.assertLess(abs(res.rates["parallel"]["parallel up"]), 0.05 * dv * 66.5)
        # Fully hedged bucket: basis = bond DV01 x 10bp (5-10y UST shock), scale 1.
        bb = res.rates["basis_buckets"]
        row = bb[bb["bucket"] == "5-10y"].iloc[0]
        self.assertAlmostEqual(row["scale"], min(1.0, abs(row["future_dv01"]) / abs(row["bond_dv01"])))
        self.assertAlmostEqual(row["shock_bp"], 10.0)

    def test_no_futures_no_basis(self):
        m, res = run([bond("UST", type="treasury", yld=4.0, issuer=None)])
        self.assertEqual(res.rates["basis"], 0.0)

    def test_glb_etf_price_shock(self):
        m, res = run([dict(symbol="EMB", type="etf", quantity=10000, price=100.0)])
        # Emerging group: 13% spot parallel price shock on a $1m long.
        self.assertAlmostEqual(res.rates["parallel"]["parallel up"], -130_000.0)

    def test_credit_etfs_in_ir_switch(self):
        rows = [dict(symbol="LQD", type="etf", quantity=-10000, price=100.0, duration=8.0)]
        _, on = run(rows)
        _, off = run(rows, overrides={"rates": {"credit_etfs_in_ir": False}})
        self.assertLess(on.rates["total"], 0.0)
        self.assertEqual(off.rates["total"], 0.0)


class IntegrationTests(unittest.TestCase):
    def test_example_book(self):
        params = load_params(EXAMPLES / "config.toml")
        m = build_model(EXAMPLES / "positions.csv", EXAMPLES / "securities.csv", None, params, AS_OF)
        res = compute(m)
        self.assertLess(res.classes["credit"], 0.0)
        self.assertLess(res.classes["rates"], 0.0)
        top2 = sorted(res.classes.values())[:2]
        self.assertAlmostEqual(res.stress, sum(top2) - math.sqrt(sum(v * v for v in sorted(res.classes.values())[2:])))
        self.assertTrue(np.isfinite(res.total))

    def test_mixed_equity_and_bonds(self):
        rows = [dict(symbol="AAA", quantity=10000, price=100.0), bond("B1")]
        sec = [dict(symbol="AAA", country="United States", sector="Software & Services", market_cap=50e9,
                    adv=1e9, price=100.0, currency="USD")]
        m, res = run(rows, sec)
        self.assertLess(res.classes["equity"], 0.0)
        self.assertLess(res.classes["credit"], 0.0)
        self.assertEqual(m.n_lines, 1)

    def test_cli_runs(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["run", "-p", str(EXAMPLES / "positions.csv"), "-s", str(EXAMPLES / "securities.csv"),
                         "-c", str(EXAMPLES / "config.toml"), "--as-of", "2026-11-16"])
        self.assertEqual(code, 0)
        self.assertIn("CREDIT", buf.getvalue())
        self.assertIn("INTEREST RATES", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["check", "-p", str(EXAMPLES / "positions.csv"), "--as-of", "2026-11-16"])
        self.assertEqual(code, 0)
        self.assertIn("bond issuer debt outstanding missing", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
