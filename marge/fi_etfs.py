"""Bond ETF classification.

Credit ETFs take the fixed price shocks of Table 22 by class; Table 55 names
specific ETFs. Rates ETFs take Table 31 shocks by group. Tickers marked
``assumed`` are not named in the methodology; their class is our reading of
the fund's mandate, and a ``credit_class`` / ``rates_group`` column on the
position overrides it.
"""

from __future__ import annotations

# Table 55 (named in the methodology)
_CREDIT_NAMED = {
    "SJB": "Inverse Credit",
    **{t: "Muni" for t in ("MUB", "TFI", "CMF", "SUB", "BAB")},
    **{t: "Mortgage" for t in ("MBB", "AGZ", "MBG", "LMBS", "CMBS", "VMBS", "MBSD")},
    **{t: "Investment Grade (named)" for t in (
        "BSCG", "BSCH", "BSCI", "BSCJ", "BSCK", "BSCL", "BSCM", "BSCN", "BSCO", "CIU", "IBDC", "IBDD",
        "IBDH", "IBDL", "IBDM", "IBDN", "IBDO", "IBDP", "IBDQ", "ITR", "LWC", "LQD", "PFXF", "SRLN")},
    **{t: "Short Term Credit" for t in ("CSJ", "PVI", "IBDK", "SCPB", "VCSH")},
}

# Not named in the methodology: our classification.
_CREDIT_ASSUMED = {
    **{t: "Investment Grade" for t in ("VCIT", "VCLT", "IGIB", "IGLB", "SPIB", "SPLB", "USIG", "QLTA",
                                       "LQDH", "SUSC", "VTC")},
    **{t: "Short Term Credit" for t in ("IGSB", "SPSB", "SLQD")},
    **{t: "Credit" for t in ("HYG", "JNK", "USHY", "SHYG", "SJNK", "HYLB", "ANGL", "FALN", "BKLN",
                             "HYS", "HYGH", "EMHY", "JPST", "FLOT")},
    **{t: "Muni" for t in ("VTEB", "SHM", "MUNI", "PZA", "ITM", "SMB")},
    **{t: "Other Muni" for t in ("HYD", "HYMB", "SHYD")},
    **{t: "Mortgage" for t in ("SPMB", "JMBS")},
}

# Table 31 (named in the methodology)
_RATES_NAMED = {
    "TLT": "Long Dated", "IEF": "Intermediate Dated", "SHY": "Short Dated", "TIP": "TIPS",
    "LTPZ": "TIPS Long Term", "EDV": "Long Term Treasury STRIPS", "PLW": "Broad", "BND": "Broad",
    "BSV": "Gov/Corp Short Dated", "BIV": "Gov/Corp Intermediate Dated", "BLV": "Gov/Corp Long Dated",
    "EMB": "Emerging", "BWX": "Global Long Term", "BWZ": "Global Short Term", "ALD": "Asia ex Japan",
    "BUNL": "German Gov Bonds",
}

_RATES_ASSUMED = {
    "AGG": "Broad", "SCHZ": "Broad", "IUSB": "Broad", "SPAB": "Broad", "FBND": "Broad",
    "GOVT": "Intermediate Dated", "VGIT": "Intermediate Dated", "SCHR": "Intermediate Dated",
    "IEI": "Intermediate Dated", "SPTI": "Intermediate Dated",
    "VGLT": "Long Dated", "SPTL": "Long Dated", "TLH": "Long Dated",
    "VGSH": "Short Dated", "SCHO": "Short Dated", "SPTS": "Short Dated",
    "BIL": "Short Dated (1-3 months)", "SHV": "Short Dated (1-3 months)", "SGOV": "Short Dated (1-3 months)",
    "SCHP": "TIPS", "VTIP": "TIPS", "STIP": "TIPS", "ZROZ": "Long Term Treasury STRIPS",
    "BNDX": "Global Long Term", "IGOV": "Global Long Term", "VWOB": "Emerging", "PCY": "Emerging",
}


def classify_etf(symbol: str) -> tuple[str | None, str | None, str]:
    """Return (credit class, rates group, source) for a bond ETF ticker.

    ``source`` is "methodology", "assumed" or "" when the ticker is unknown.
    """
    s = str(symbol).upper().strip()
    credit = _CREDIT_NAMED.get(s)
    rates = _RATES_NAMED.get(s)
    source = "methodology" if credit or rates else ""
    if credit is None and rates is None:
        credit = _CREDIT_ASSUMED.get(s)
        rates = _RATES_ASSUMED.get(s)
        source = "assumed" if credit or rates else ""
    return credit, rates, source


def is_bond_etf(symbol: str) -> bool:
    return classify_etf(symbol)[2] != ""
