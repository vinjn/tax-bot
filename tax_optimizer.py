"""
CA Tax Optimizer - Streamlit App
Covers: Wage, RSU, Interest/Dividends (Fidelity), HSA
Federal + California state taxes, withholding, and quarterly estimates
Tax Year 2025
"""

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from datetime import date, datetime
import math

# ─────────────────────────────────────────────
# 2025 TAX CONSTANTS
# ─────────────────────────────────────────────

FEDERAL_BRACKETS = {
    "single": [
        (11925, 0.10),
        (48475, 0.12),
        (103350, 0.22),
        (197300, 0.24),
        (250525, 0.32),
        (626350, 0.35),
        (float("inf"), 0.37),
    ],
    "mfj": [
        (23850, 0.10),
        (96950, 0.12),
        (206700, 0.22),
        (394600, 0.24),
        (501050, 0.32),
        (751600, 0.35),
        (float("inf"), 0.37),
    ],
    "hoh": [
        (17000, 0.10),
        (64850, 0.12),
        (103350, 0.22),
        (197300, 0.24),
        (250500, 0.32),
        (626350, 0.35),
        (float("inf"), 0.37),
    ],
    "mfs": [
        (11925, 0.10),
        (48475, 0.12),
        (103350, 0.22),
        (197300, 0.24),
        (250525, 0.32),
        (313150, 0.35),
        (float("inf"), 0.37),
    ],
}

FEDERAL_STANDARD_DEDUCTION = {"single": 15000, "mfj": 30000, "hoh": 22500, "mfs": 15000}

# CA 2025 brackets (single)
CA_BRACKETS_SINGLE = [
    (10756,  0.010),
    (25499,  0.020),
    (40245,  0.040),
    (55866,  0.060),
    (70606,  0.080),
    (360659, 0.093),
    (432787, 0.103),
    (721314, 0.113),
    (float("inf"), 0.123),
]

CA_BRACKETS_MFJ = [
    (21512,  0.010),
    (50998,  0.020),
    (80490,  0.040),
    (111732, 0.060),
    (141212, 0.080),
    (721318, 0.093),
    (865574, 0.103),
    (1000000, 0.113),
    (float("inf"), 0.123),
]

CA_STANDARD_DEDUCTION = {"single": 5202, "mfj": 10404, "hoh": 10726, "mfs": 5202}
CA_SDI_RATE = 0.011  # no wage cap

SS_WAGE_BASE = 176100
SS_RATE = 0.062
MEDICARE_RATE = 0.0145
ADDL_MEDICARE_THRESHOLD = {"single": 200000, "mfj": 250000, "hoh": 200000, "mfs": 125000}
ADDL_MEDICARE_RATE = 0.009

NIIT_THRESHOLD = {"single": 200000, "mfj": 250000, "hoh": 200000, "mfs": 125000}
NIIT_RATE = 0.038

HSA_LIMIT_SELF = 4300
HSA_LIMIT_FAMILY = 8550
HSA_CATCHUP = 1000

# Qualified dividend / LTCG rates
LTCG_BRACKETS = {
    "single": [(47025, 0.0), (518900, 0.15), (float("inf"), 0.20)],
    "mfj":    [(94050, 0.0), (583750, 0.15), (float("inf"), 0.20)],
    "hoh":    [(63000, 0.0), (551350, 0.15), (float("inf"), 0.20)],
    "mfs":    [(47025, 0.0), (291850, 0.15), (float("inf"), 0.20)],
}

QUARTERLY_DATES_2025 = [
    ("Q1 (Jan–Mar)", date(2025, 4, 15)),
    ("Q2 (Apr–May)", date(2025, 6, 16)),
    ("Q3 (Jun–Aug)", date(2025, 9, 15)),
    ("Q4 (Sep–Dec)", date(2026, 1, 15)),
]

STATUS_LABELS = {"single": "Single", "mfj": "Married Filing Jointly",
                 "hoh": "Head of Household", "mfs": "Married Filing Separately"}

# ─────────────────────────────────────────────
# TAX CALCULATION HELPERS
# ─────────────────────────────────────────────

def calc_progressive_tax(income: float, brackets: list) -> float:
    tax = 0.0
    prev = 0.0
    for ceiling, rate in brackets:
        if income <= prev:
            break
        taxable = min(income, ceiling) - prev
        tax += taxable * rate
        prev = ceiling
    return tax


def marginal_rate(income: float, brackets: list) -> float:
    prev = 0.0
    for ceiling, rate in brackets:
        if income <= ceiling:
            return rate
        prev = ceiling
    return brackets[-1][1]


def calc_ltcg_tax(ltcg: float, ordinary_income: float, status: str) -> float:
    """Stack LTCG on top of ordinary income to find the right rate."""
    brackets = LTCG_BRACKETS[status]
    # Tax on (ordinary + ltcg) minus tax on ordinary
    def stack_tax(income):
        tax = 0.0
        prev = 0.0
        for ceiling, rate in brackets:
            if income <= prev:
                break
            taxable = min(income, ceiling) - prev
            tax += taxable * rate
            prev = ceiling
        return tax
    return stack_tax(ordinary_income + ltcg) - stack_tax(ordinary_income)


def ca_brackets_for_status(status: str) -> list:
    if status == "mfj":
        return CA_BRACKETS_MFJ
    # CA uses single brackets for MFS (half of MFJ roughly)
    return CA_BRACKETS_SINGLE


def compute_all_taxes(
    wages: float,
    rsu_income: float,
    interest: float,
    qualified_div: float,
    nonqualified_div: float,
    ltcg: float,
    stcg: float,
    hsa_employee: float,
    hsa_employer: float,
    filing_status: str,
    itemized_deductions: float,
    age_55_plus: bool,
    hsa_coverage: str,  # "self" or "family"
) -> dict:

    # ── HSA deduction (pre-tax reduces AGI) ──
    hsa_limit = (HSA_LIMIT_FAMILY if hsa_coverage == "family" else HSA_LIMIT_SELF)
    if age_55_plus:
        hsa_limit += HSA_CATCHUP
    hsa_deduction = min(hsa_employee, hsa_limit)  # only employee contribution is deductible

    # ── Federal AGI ──
    ordinary_income = wages + rsu_income + interest + nonqualified_div + stcg
    federal_agi = ordinary_income - hsa_deduction  # 401k etc not modeled here

    # ── Federal deduction ──
    std_ded = FEDERAL_STANDARD_DEDUCTION[filing_status]
    fed_deduction = max(std_ded, itemized_deductions)
    fed_taxable_ordinary = max(0, federal_agi - fed_deduction)

    # Federal ordinary income tax
    fed_brackets = FEDERAL_BRACKETS[filing_status]
    fed_ordinary_tax = calc_progressive_tax(fed_taxable_ordinary, fed_brackets)

    # LTCG / qualified dividends (stacked on ordinary)
    fed_ltcg_tax = calc_ltcg_tax(ltcg + qualified_div, fed_taxable_ordinary, filing_status)

    # NIIT (3.8% on net investment income above threshold)
    niit_threshold = NIIT_THRESHOLD[filing_status]
    net_inv_income = interest + qualified_div + nonqualified_div + ltcg + stcg
    niit_base = max(0, min(net_inv_income, federal_agi - niit_threshold))
    niit = niit_base * NIIT_RATE

    # FICA
    ss_tax = min(wages + rsu_income, SS_WAGE_BASE) * SS_RATE
    medicare_base = wages + rsu_income
    medicare_tax = medicare_base * MEDICARE_RATE
    addl_medicare_thresh = ADDL_MEDICARE_THRESHOLD[filing_status]
    addl_medicare = max(0, medicare_base - addl_medicare_thresh) * ADDL_MEDICARE_RATE

    # ── CA AGI ──
    # CA doesn't recognize HSA deduction (CA doesn't conform)
    ca_agi = ordinary_income  # no HSA deduction for CA
    ca_std = CA_STANDARD_DEDUCTION[filing_status]
    ca_itemized = max(0, itemized_deductions - fed_deduction + ca_std) if itemized_deductions > std_ded else 0
    ca_deduction = max(ca_std, ca_itemized) if itemized_deductions == 0 else ca_std
    ca_taxable = max(0, ca_agi - ca_deduction)

    ca_brackets = ca_brackets_for_status(filing_status)
    ca_ordinary_tax = calc_progressive_tax(ca_taxable, ca_brackets)

    # CA Mental Health surcharge (1% over $1M)
    ca_mhs = max(0, ca_taxable - 1_000_000) * 0.01

    # CA taxes LTCG / dividends as ordinary income
    ca_investment_income = ltcg + qualified_div
    ca_investment_tax = calc_progressive_tax(ca_taxable + ca_investment_income, ca_brackets) - ca_ordinary_tax

    # CA SDI
    ca_sdi = (wages + rsu_income) * CA_SDI_RATE

    # ── Totals ──
    total_federal = fed_ordinary_tax + fed_ltcg_tax + niit + addl_medicare
    total_fica = ss_tax + medicare_tax
    total_ca = ca_ordinary_tax + ca_investment_tax + ca_mhs + ca_sdi

    total_tax = total_federal + total_fica + total_ca
    total_income = wages + rsu_income + interest + qualified_div + nonqualified_div + ltcg + stcg
    effective_rate = total_tax / total_income if total_income > 0 else 0

    fed_marginal = marginal_rate(fed_taxable_ordinary, fed_brackets)
    ca_marginal = marginal_rate(ca_taxable, ca_brackets)

    return {
        # Income
        "wages": wages,
        "rsu_income": rsu_income,
        "interest": interest,
        "qualified_div": qualified_div,
        "nonqualified_div": nonqualified_div,
        "ltcg": ltcg,
        "stcg": stcg,
        "total_income": total_income,
        "federal_agi": federal_agi,
        "fed_taxable_ordinary": fed_taxable_ordinary,
        # Federal
        "fed_ordinary_tax": fed_ordinary_tax,
        "fed_ltcg_tax": fed_ltcg_tax,
        "niit": niit,
        "ss_tax": ss_tax,
        "medicare_tax": medicare_tax,
        "addl_medicare": addl_medicare,
        "total_federal": total_federal,
        "total_fica": total_fica,
        # CA
        "ca_ordinary_tax": ca_ordinary_tax,
        "ca_investment_tax": ca_investment_tax,
        "ca_mhs": ca_mhs,
        "ca_sdi": ca_sdi,
        "total_ca": total_ca,
        # Summary
        "total_tax": total_tax,
        "effective_rate": effective_rate,
        "fed_marginal": fed_marginal,
        "ca_marginal": ca_marginal,
        # HSA
        "hsa_deduction": hsa_deduction,
        "hsa_limit": hsa_limit,
        "hsa_tax_savings": hsa_deduction * (fed_marginal + ca_marginal + MEDICARE_RATE),
    }


def compute_withholding_needed(taxes: dict, ytd_withheld_federal: float, ytd_withheld_ca: float,
                                pay_periods_remaining: int, total_pay_periods: int) -> dict:
    """Recommend per-paycheck withholding to avoid underpayment penalty."""
    # Safe harbor: 100% of prior year tax (110% if AGI > $150k) or 90% of current year
    # We target 100% of current year for simplicity
    target_federal = taxes["total_federal"] + taxes["total_fica"]
    target_ca = taxes["total_ca"]

    remaining_federal = max(0, target_federal - ytd_withheld_federal)
    remaining_ca = max(0, target_ca - ytd_withheld_ca)

    per_check_federal = remaining_federal / pay_periods_remaining if pay_periods_remaining > 0 else 0
    per_check_ca = remaining_ca / pay_periods_remaining if pay_periods_remaining > 0 else 0

    return {
        "target_federal": target_federal,
        "target_ca": target_ca,
        "ytd_federal": ytd_withheld_federal,
        "ytd_ca": ytd_withheld_ca,
        "remaining_federal": remaining_federal,
        "remaining_ca": remaining_ca,
        "per_check_federal": per_check_federal,
        "per_check_ca": per_check_ca,
    }


def compute_quarterly_payments(taxes: dict, ytd_withheld_federal: float,
                                ytd_withheld_ca: float, current_quarter: int) -> pd.DataFrame:
    """Split remaining tax liability across remaining quarters."""
    # Underpayment safe harbor: pay 25% of annual liability each quarter
    annual_federal_owed = max(0, taxes["total_federal"] - ytd_withheld_federal)
    annual_ca_owed = max(0, taxes["total_ca"] - ytd_withheld_ca)

    rows = []
    for i, (label, due_date) in enumerate(QUARTERLY_DATES_2025):
        q = i + 1
        if q < current_quarter:
            status = "Past due"
            federal = 0
            ca = 0
        elif q == current_quarter:
            status = "Due next"
            # Catch up on missed quarters
            missed = current_quarter - 1
            federal = annual_federal_owed * (1 + missed) / 4
            ca = annual_ca_owed * (1 + missed) / 4
        else:
            status = "Upcoming"
            federal = annual_federal_owed / 4
            ca = annual_ca_owed / 4

        rows.append({
            "Quarter": label,
            "Due Date": due_date.strftime("%b %d, %Y"),
            "Federal ($)": round(federal, 2),
            "CA ($)": round(ca, 2),
            "Total ($)": round(federal + ca, 2),
            "Status": status,
        })
    return pd.DataFrame(rows)


def rsu_withholding_analysis(rsu_shares: int, vest_fmv: float, sell_price: float,
                              federal_supplemental_rate: float, ca_supplemental_rate: float) -> dict:
    """Analyze RSU vest/sell tax implications."""
    ordinary_income = rsu_shares * vest_fmv
    fed_withheld_at_vest = ordinary_income * federal_supplemental_rate
    ca_withheld_at_vest = ordinary_income * ca_supplemental_rate

    # If sold immediately (same-day sale), no capital gain
    # If held and sold later, capital gain = (sell - vest FMV) * shares
    capital_gain = (sell_price - vest_fmv) * rsu_shares if sell_price > 0 else 0
    gain_type = "LTCG" if sell_price > 0 else "N/A"

    return {
        "ordinary_income": ordinary_income,
        "fed_withheld_at_vest": fed_withheld_at_vest,
        "ca_withheld_at_vest": ca_withheld_at_vest,
        "total_withheld": fed_withheld_at_vest + ca_withheld_at_vest,
        "capital_gain": capital_gain,
        "gain_type": gain_type,
        "cost_basis": vest_fmv * rsu_shares,
    }


# ─────────────────────────────────────────────
# STREAMLIT UI
# ─────────────────────────────────────────────

st.set_page_config(
    page_title="CA Tax Optimizer 2025",
    page_icon=":money_with_wings:",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("California Tax Optimizer 2025")
st.caption("Covers: Wage · RSU · Interest & Dividends (Fidelity) · HSA | Federal + CA State")

# ── Sidebar: Inputs ──────────────────────────
with st.sidebar:
    st.header("Your Profile")

    filing_status = st.selectbox(
        "Filing Status",
        options=list(STATUS_LABELS.keys()),
        format_func=lambda x: STATUS_LABELS[x],
    )

    age_55_plus = st.checkbox("Age 55+ (HSA catch-up eligible)", value=False)

    st.subheader("Income")
    wages = st.number_input("Annual Wages / Salary ($)", min_value=0, value=150000, step=1000)
    rsu_income = st.number_input("RSU Vest Value this year ($)", min_value=0, value=50000, step=1000,
                                  help="Fair Market Value × shares vested")
    interest = st.number_input("Interest Income ($)", min_value=0, value=5000, step=100,
                                help="From Fidelity money market, bonds, etc.")
    qualified_div = st.number_input("Qualified Dividends ($)", min_value=0, value=8000, step=100)
    nonqualified_div = st.number_input("Non-Qualified Dividends ($)", min_value=0, value=2000, step=100)
    ltcg = st.number_input("Long-Term Capital Gains ($)", min_value=0, value=10000, step=500,
                            help="Held > 1 year")
    stcg = st.number_input("Short-Term Capital Gains ($)", min_value=0, value=1000, step=500,
                            help="Held ≤ 1 year, taxed as ordinary income")

    st.subheader("HSA")
    hsa_coverage = st.radio("HSA Plan Type", options=["self", "family"],
                             format_func=lambda x: "Self-Only" if x == "self" else "Family")
    hsa_employee = st.number_input("Your HSA Contribution ($)",
                                    min_value=0,
                                    max_value=HSA_LIMIT_FAMILY + HSA_CATCHUP,
                                    value=HSA_LIMIT_SELF,
                                    step=100)
    hsa_employer = st.number_input("Employer HSA Contribution ($)", min_value=0, value=500, step=100)

    st.subheader("Deductions")
    itemized = st.number_input("Itemized Deductions ($)", min_value=0, value=0, step=500,
                                help="Mortgage interest + property tax + state tax (SALT cap $10k) + charitable")

    st.subheader("Withholding Status")
    pay_frequency = st.selectbox("Pay Frequency", ["Biweekly (26)", "Semi-Monthly (24)", "Monthly (12)", "Weekly (52)"])
    freq_map = {"Biweekly (26)": 26, "Semi-Monthly (24)": 24, "Monthly (12)": 12, "Weekly (52)": 52}
    total_periods = freq_map[pay_frequency]

    current_month = st.slider("Current Month", 1, 12, datetime.now().month)
    # Approximate remaining pay periods
    periods_elapsed = round((current_month - 1) / 12 * total_periods)
    periods_remaining = max(1, total_periods - periods_elapsed)

    ytd_federal = st.number_input("YTD Federal Tax Withheld ($)", min_value=0, value=0, step=500)
    ytd_ca = st.number_input("YTD CA Tax Withheld ($)", min_value=0, value=0, step=500)

    current_quarter = min(4, max(1, (current_month - 1) // 3 + 1))

# ── Compute ──────────────────────────────────
taxes = compute_all_taxes(
    wages, rsu_income, interest, qualified_div, nonqualified_div,
    ltcg, stcg, hsa_employee, hsa_employer,
    filing_status, itemized, age_55_plus, hsa_coverage
)

withholding = compute_withholding_needed(
    taxes, ytd_federal, ytd_ca, periods_remaining, total_periods
)

quarterly_df = compute_quarterly_payments(taxes, ytd_federal, ytd_ca, current_quarter)

# ── Tabs ─────────────────────────────────────
tab1, tab2, tab3, tab4, tab5 = st.tabs([
    "Tax Summary", "Withholding Optimizer", "RSU Analysis", "Quarterly Estimates", "HSA Optimizer"
])

# ════════════════════════════════════════════
# TAB 1: Tax Summary
# ════════════════════════════════════════════
with tab1:
    st.header("Tax Summary")

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Total Tax", f"${taxes['total_tax']:,.0f}")
    col2.metric("Effective Rate", f"{taxes['effective_rate']:.1%}")
    col3.metric("Federal Marginal", f"{taxes['fed_marginal']:.0%}")
    col4.metric("CA Marginal", f"{taxes['ca_marginal']:.1%}")

    st.divider()

    # Income breakdown
    col_l, col_r = st.columns(2)

    with col_l:
        st.subheader("Income Breakdown")
        income_data = {
            "Wages": taxes["wages"],
            "RSU Income": taxes["rsu_income"],
            "Interest": taxes["interest"],
            "Qualified Dividends": taxes["qualified_div"],
            "Non-Qual Dividends": taxes["nonqualified_div"],
            "LTCG": taxes["ltcg"],
            "STCG": taxes["stcg"],
        }
        income_data = {k: v for k, v in income_data.items() if v > 0}
        fig_income = px.pie(
            names=list(income_data.keys()),
            values=list(income_data.values()),
            title=f"Total Income: ${taxes['total_income']:,.0f}",
            hole=0.4,
        )
        fig_income.update_traces(textposition="inside", textinfo="percent+label")
        st.plotly_chart(fig_income, use_container_width=True)

    with col_r:
        st.subheader("Tax Breakdown")
        tax_components = {
            "Fed Ordinary": taxes["fed_ordinary_tax"],
            "Fed LTCG/Div": taxes["fed_ltcg_tax"],
            "NIIT (3.8%)": taxes["niit"],
            "Soc Security": taxes["ss_tax"],
            "Medicare": taxes["medicare_tax"] + taxes["addl_medicare"],
            "CA Income": taxes["ca_ordinary_tax"] + taxes["ca_investment_tax"],
            "CA MHS": taxes["ca_mhs"],
            "CA SDI": taxes["ca_sdi"],
        }
        tax_components = {k: v for k, v in tax_components.items() if v > 0}
        fig_tax = px.pie(
            names=list(tax_components.keys()),
            values=list(tax_components.values()),
            title=f"Total Tax: ${taxes['total_tax']:,.0f}",
            hole=0.4,
            color_discrete_sequence=px.colors.sequential.RdBu,
        )
        fig_tax.update_traces(textposition="inside", textinfo="percent+label")
        st.plotly_chart(fig_tax, use_container_width=True)

    # Detailed table
    st.subheader("Detailed Tax Breakdown")
    rows = [
        ("Federal AGI", taxes["federal_agi"], ""),
        ("Federal Taxable Income", taxes["fed_taxable_ordinary"], "After deductions"),
        ("Federal Ordinary Tax", taxes["fed_ordinary_tax"], ""),
        ("Federal LTCG / Qual Div Tax", taxes["fed_ltcg_tax"], "Preferential rates"),
        ("Net Investment Income Tax (3.8%)", taxes["niit"], "If AGI > threshold"),
        ("Social Security Tax (6.2%)", taxes["ss_tax"], f"Cap: ${SS_WAGE_BASE:,}"),
        ("Medicare Tax (1.45%)", taxes["medicare_tax"], ""),
        ("Additional Medicare (0.9%)", taxes["addl_medicare"], f"Over ${ADDL_MEDICARE_THRESHOLD[filing_status]:,}"),
        ("TOTAL FEDERAL", taxes["total_federal"] + taxes["total_fica"], ""),
        ("CA Ordinary Income Tax", taxes["ca_ordinary_tax"], "CA does NOT conform to HSA"),
        ("CA Investment Income Tax", taxes["ca_investment_tax"], "CA taxes LTCG as ordinary"),
        ("CA Mental Health Surcharge", taxes["ca_mhs"], "1% over $1M"),
        ("CA SDI (1.1%)", taxes["ca_sdi"], "No wage cap"),
        ("TOTAL CA", taxes["total_ca"], ""),
        ("GRAND TOTAL", taxes["total_tax"], f"Effective: {taxes['effective_rate']:.2%}"),
    ]
    df_detail = pd.DataFrame(rows, columns=["Component", "Amount ($)", "Notes"])
    df_detail["Amount ($)"] = df_detail["Amount ($)"].apply(lambda x: f"${x:,.0f}")

    # Highlight totals
    def highlight_totals(row):
        if row["Component"].startswith("TOTAL") or row["Component"].startswith("GRAND"):
            return ["background-color: #1f4e79; color: white; font-weight: bold"] * 3
        return [""] * 3

    st.dataframe(df_detail.style.apply(highlight_totals, axis=1), use_container_width=True, hide_index=True)

    st.info(
        f"**HSA Deduction:** ${taxes['hsa_deduction']:,.0f} reduces Federal AGI "
        f"(saves ~${taxes['hsa_tax_savings']:,.0f} in taxes). "
        f"Note: CA does NOT allow HSA deductions — you pay CA tax on HSA contributions."
    )


# ════════════════════════════════════════════
# TAB 2: Withholding Optimizer
# ════════════════════════════════════════════
with tab2:
    st.header("Payroll Withholding Optimizer")
    st.caption(f"Based on {periods_remaining} remaining pay periods out of {total_periods} total.")

    col1, col2 = st.columns(2)

    with col1:
        st.subheader("Federal Withholding")
        fig_fed = go.Figure(go.Indicator(
            mode="gauge+number+delta",
            value=withholding["ytd_federal"],
            delta={"reference": withholding["target_federal"]},
            title={"text": "YTD Federal Withheld vs Target"},
            gauge={
                "axis": {"range": [0, withholding["target_federal"] * 1.1]},
                "bar": {"color": "steelblue"},
                "steps": [
                    {"range": [0, withholding["target_federal"] * 0.9], "color": "#ffcccc"},
                    {"range": [withholding["target_federal"] * 0.9, withholding["target_federal"]], "color": "#ffffcc"},
                    {"range": [withholding["target_federal"], withholding["target_federal"] * 1.1], "color": "#ccffcc"},
                ],
                "threshold": {
                    "line": {"color": "red", "width": 4},
                    "thickness": 0.75,
                    "value": withholding["target_federal"],
                },
            },
        ))
        st.plotly_chart(fig_fed, use_container_width=True)

        fed_box = st.container(border=True)
        fed_box.metric("Annual Target", f"${withholding['target_federal']:,.0f}",
                        delta=f"${withholding['ytd_federal'] - withholding['target_federal']:,.0f} gap")
        fed_box.metric("Remaining to Withhold", f"${withholding['remaining_federal']:,.0f}")
        fed_box.metric("Recommended per Paycheck", f"${withholding['per_check_federal']:,.0f}",
                        help="Add this as additional withholding on W-4 Step 4(c)")

    with col2:
        st.subheader("CA State Withholding")
        fig_ca = go.Figure(go.Indicator(
            mode="gauge+number+delta",
            value=withholding["ytd_ca"],
            delta={"reference": withholding["target_ca"]},
            title={"text": "YTD CA Withheld vs Target"},
            gauge={
                "axis": {"range": [0, withholding["target_ca"] * 1.1]},
                "bar": {"color": "#c0392b"},
                "steps": [
                    {"range": [0, withholding["target_ca"] * 0.9], "color": "#ffcccc"},
                    {"range": [withholding["target_ca"] * 0.9, withholding["target_ca"]], "color": "#ffffcc"},
                    {"range": [withholding["target_ca"], withholding["target_ca"] * 1.1], "color": "#ccffcc"},
                ],
                "threshold": {
                    "line": {"color": "red", "width": 4},
                    "thickness": 0.75,
                    "value": withholding["target_ca"],
                },
            },
        ))
        st.plotly_chart(fig_ca, use_container_width=True)

        ca_box = st.container(border=True)
        ca_box.metric("Annual Target", f"${withholding['target_ca']:,.0f}",
                       delta=f"${withholding['ytd_ca'] - withholding['target_ca']:,.0f} gap")
        ca_box.metric("Remaining to Withhold", f"${withholding['remaining_ca']:,.0f}")
        ca_box.metric("Recommended per Paycheck", f"${withholding['per_check_ca']:,.0f}",
                       help="Enter on DE 4 (CA Withholding Certificate)")

    st.divider()
    st.subheader("W-4 / DE-4 Action Items")
    action_col1, action_col2 = st.columns(2)

    with action_col1:
        st.markdown("**Federal W-4 Steps:**")
        steps_fed = f"""
1. **Step 1**: Confirm filing status: `{STATUS_LABELS[filing_status]}`
2. **Step 2**: If MFJ, check box if spouse also works
3. **Step 3**: Child/dependent credits (if applicable)
4. **Step 4(c)**: Add **${withholding['per_check_federal']:,.0f}** additional withholding per paycheck
   - This covers shortfall from RSU income, investment income
5. **Review after each RSU vest** — RSUs are withheld at 22% flat (federal supplemental rate), but your marginal rate is **{taxes['fed_marginal']:.0%}**
"""
        st.markdown(steps_fed)

    with action_col2:
        st.markdown("**CA DE-4 Steps:**")
        gap = withholding["per_check_ca"]
        st.markdown(f"""
1. Complete **CA DE-4** (separate from federal W-4)
2. **Worksheet C**: Claim itemized/standard deductions
3. **Line 2**: Additional CA withholding = **${gap:,.0f}** per paycheck
4. Submit to your payroll department
5. **Note**: CA supplemental withholding rate is **10.23%** — may be insufficient for your {taxes['ca_marginal']:.1%} marginal rate
""")

    st.warning(
        f"**RSU Alert**: Federal supplements withhold at 22%, but your marginal rate is {taxes['fed_marginal']:.0%}. "
        f"For ${rsu_income:,.0f} in RSU income, you may owe an extra "
        f"**${rsu_income * (taxes['fed_marginal'] - 0.22):,.0f}** federally after vest withholding."
        if taxes["fed_marginal"] > 0.22 else
        "Your federal marginal rate is at or below the 22% RSU supplemental withholding rate — no additional RSU withholding needed."
    )


# ════════════════════════════════════════════
# TAB 3: RSU Analysis
# ════════════════════════════════════════════
with tab3:
    st.header("RSU Tax Analysis")

    col1, col2 = st.columns([1, 1])
    with col1:
        st.subheader("Vest Event Calculator")
        rsu_shares = st.number_input("Shares Vesting", min_value=1, value=100, step=10)
        vest_fmv = st.number_input("FMV at Vest ($ per share)", min_value=0.01, value=100.0, step=1.0)
        sell_price = st.number_input("Sale Price per Share ($, 0 = same-day sale)", min_value=0.0, value=0.0, step=1.0,
                                      help="Leave 0 for same-day sale (no capital gain)")
        fed_supp = st.slider("Federal Supplemental Rate", 0.10, 0.37, 0.22, 0.01,
                              format="%.0f%%", help="IRS default is 22% (37% if cumulative > $1M/year)")
        ca_supp = st.slider("CA Supplemental Rate", 0.05, 0.133, 0.1023, 0.001,
                             format="%.1f%%", help="CA default is 10.23%")

    with col2:
        st.subheader("Vest Scenario Results")
        rsu = rsu_withholding_analysis(rsu_shares, vest_fmv, sell_price, fed_supp, ca_supp)

        st.metric("Ordinary Income at Vest", f"${rsu['ordinary_income']:,.0f}")
        st.metric("Federal Withheld at Vest", f"${rsu['fed_withheld_at_vest']:,.0f}",
                   delta=f"{fed_supp:.0%} rate")
        st.metric("CA Withheld at Vest", f"${rsu['ca_withheld_at_vest']:,.0f}",
                   delta=f"{ca_supp:.1%} rate")
        st.metric("Total Withheld at Vest", f"${rsu['total_withheld']:,.0f}")
        if sell_price > 0:
            st.metric("Capital Gain (sale)", f"${rsu['capital_gain']:,.0f}",
                       delta="LTCG" if sell_price > vest_fmv else "LOSS")

    st.divider()

    # Under/over withholding analysis
    st.subheader("RSU Withholding Gap Analysis")
    true_fed_rate = taxes["fed_marginal"]
    true_ca_rate = taxes["ca_marginal"]

    fed_gap = (true_fed_rate - fed_supp) * rsu["ordinary_income"]
    ca_gap = (true_ca_rate - ca_supp) * rsu["ordinary_income"]
    fica_on_rsu = min(rsu["ordinary_income"], max(0, SS_WAGE_BASE - wages)) * SS_RATE + rsu["ordinary_income"] * MEDICARE_RATE

    gap_data = pd.DataFrame([
        {"Tax": "Federal Income", "Withheld at Vest": rsu["fed_withheld_at_vest"],
         "True Liability": rsu["ordinary_income"] * true_fed_rate,
         "Gap": fed_gap},
        {"Tax": "CA Income", "Withheld at Vest": rsu["ca_withheld_at_vest"],
         "True Liability": rsu["ordinary_income"] * true_ca_rate,
         "Gap": ca_gap},
        {"Tax": "FICA (approx)", "Withheld at Vest": fica_on_rsu,
         "True Liability": fica_on_rsu,
         "Gap": 0},
    ])
    gap_data["Gap Status"] = gap_data["Gap"].apply(
        lambda x: "Under-withheld" if x > 0 else ("Over-withheld" if x < 0 else "OK")
    )

    fig_gap = px.bar(
        gap_data, x="Tax", y=["Withheld at Vest", "True Liability"],
        barmode="group", title="Withholding vs True Liability per RSU Vest Event",
        labels={"value": "$", "variable": ""},
        color_discrete_map={"Withheld at Vest": "steelblue", "True Liability": "#e74c3c"},
    )
    st.plotly_chart(fig_gap, use_container_width=True)

    for _, row in gap_data.iterrows():
        if row["Gap"] > 100:
            st.warning(f"**{row['Tax']}**: Under-withheld by **${row['Gap']:,.0f}** per vest event. "
                        "Consider selling additional shares at vest ('sell-to-cover' +) or increasing W-4 withholding.")
        elif row["Gap"] < -100:
            st.success(f"**{row['Tax']}**: Over-withheld by **${abs(row['Gap']):,.0f}** per vest event.")

    st.subheader("RSU Best Practices")
    st.markdown("""
| Strategy | When to Use | Tax Impact |
|---|---|---|
| **Same-day sale** | Need cash, avoid concentration risk | Ordinary income only, no capital gain |
| **Hold > 1 year after vest** | Bullish on stock | Converts future appreciation to LTCG (federal 0/15/20%) |
| **Sell-to-cover** | Default broker method | Sells just enough shares to cover withholding |
| **Cash withholding** | Have cash on hand | Pay withholding from bank, keep all shares |
| **Net settlement** | Company offers it | Company withholds shares, you keep remaining |

**Important**: Your RSU vest creates ordinary income at the FMV on vest date — regardless of when you sell.
Cost basis = FMV at vest. Future gain/loss is capital.
""")


# ════════════════════════════════════════════
# TAB 4: Quarterly Estimated Taxes
# ════════════════════════════════════════════
with tab4:
    st.header("Quarterly Estimated Tax Payments")
    st.caption("IRS Form 1040-ES | CA FTB Form 540-ES")

    col1, col2, col3 = st.columns(3)
    annual_federal_owed = max(0, taxes["total_federal"] - ytd_federal)
    annual_ca_owed = max(0, taxes["total_ca"] - ytd_ca)
    col1.metric("Annual Federal Owed (est.)", f"${annual_federal_owed:,.0f}")
    col2.metric("Annual CA Owed (est.)", f"${annual_ca_owed:,.0f}")
    col3.metric("Total Annual Owed", f"${annual_federal_owed + annual_ca_owed:,.0f}")

    st.subheader("Payment Schedule")

    def style_quarterly(df):
        styles = pd.DataFrame("", index=df.index, columns=df.columns)
        for i, row in df.iterrows():
            if row["Status"] == "Due next":
                styles.loc[i] = "background-color: #fff3cd; font-weight: bold"
            elif row["Status"] == "Past due":
                styles.loc[i] = "background-color: #f8d7da"
        return styles

    display_df = quarterly_df.copy()
    display_df["Federal ($)"] = display_df["Federal ($)"].apply(lambda x: f"${x:,.0f}")
    display_df["CA ($)"] = display_df["CA ($)"].apply(lambda x: f"${x:,.0f}")
    display_df["Total ($)"] = display_df["Total ($)"].apply(lambda x: f"${x:,.0f}")

    st.dataframe(
        quarterly_df.style.apply(style_quarterly, axis=None)
        .format({"Federal ($)": "${:,.0f}", "CA ($)": "${:,.0f}", "Total ($)": "${:,.0f}"}),
        use_container_width=True,
        hide_index=True,
    )

    # Waterfall chart
    fig_q = go.Figure()
    fig_q.add_trace(go.Bar(
        name="Federal",
        x=quarterly_df["Quarter"],
        y=quarterly_df["Federal ($)"],
        marker_color="steelblue",
    ))
    fig_q.add_trace(go.Bar(
        name="CA State",
        x=quarterly_df["Quarter"],
        y=quarterly_df["CA ($)"],
        marker_color="#c0392b",
    ))
    fig_q.update_layout(
        barmode="stack",
        title="Estimated Tax Payment Timeline",
        yaxis_title="Amount ($)",
        xaxis_title="Quarter",
    )
    st.plotly_chart(fig_q, use_container_width=True)

    st.subheader("Safe Harbor Rules")
    st.markdown(f"""
| Rule | Federal | California |
|---|---|---|
| **90% current year** | Pay 90% of 2025 tax | Pay 90% of 2025 CA tax |
| **100% prior year** | Pay 100% of 2024 tax | Pay 100% of 2024 CA tax |
| **110% prior year** | Required if 2024 AGI > $150k | Required if 2024 CA AGI > $150k |
| **Underpayment penalty** | ~8% annualized (2025) | 5% + 0.5%/month |

**Recommendation**: If your income varies (especially RSU vests), use the **annualized income installment method**
(IRS Form 2210 / FTB 5805) to avoid overpaying early quarters.

**How to Pay**:
- Federal: [IRS Direct Pay](https://www.irs.gov/payments/direct-pay) or EFTPS
- California: [CA Web Pay](https://www.ftb.ca.gov/pay/index.html) or FTB phone

**RSU Tip**: If you have a large RSU vest in Q3, you may want to pay more in Q3 to avoid underpayment
vs. spreading evenly across quarters.
""")


# ════════════════════════════════════════════
# TAB 5: HSA Optimizer
# ════════════════════════════════════════════
with tab5:
    st.header("HSA Optimization")

    hsa_limit = taxes["hsa_limit"]
    total_hsa = hsa_employee + hsa_employer
    remaining_hsa = max(0, hsa_limit - total_hsa)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("2025 HSA Limit", f"${hsa_limit:,}",
                 delta="+$1,000 catch-up" if age_55_plus else None)
    col2.metric("Your Contribution", f"${hsa_employee:,}")
    col3.metric("Employer Contribution", f"${hsa_employer:,}")
    col4.metric("Remaining Headroom", f"${remaining_hsa:,}",
                 delta="Maxed out!" if remaining_hsa == 0 else f"${remaining_hsa:,} untapped")

    st.divider()

    st.subheader("Tax Savings from HSA")

    # Show savings at different contribution levels
    contrib_range = range(0, hsa_limit + 500, 500)
    savings_data = []
    for contrib in contrib_range:
        contrib = min(contrib, hsa_limit - hsa_employer)
        fed_savings = contrib * (taxes["fed_marginal"] + MEDICARE_RATE)
        # CA does NOT allow HSA deduction — actually a tax INCREASE vs. non-HSA account
        # But federal + FICA savings usually outweigh CA cost
        ca_cost = contrib * taxes["ca_marginal"]  # CA taxes this as ordinary income anyway
        net_savings = fed_savings - 0  # CA taxes it at withdrawal too for non-medical, net neutral for CA
        savings_data.append({
            "Contribution": contrib,
            "Federal + FICA Savings": round(fed_savings, 0),
            "Net Tax Savings": round(fed_savings, 0),  # CA neutral (taxed same way)
        })
    savings_df = pd.DataFrame(savings_data)

    fig_hsa = px.line(savings_df, x="Contribution", y="Net Tax Savings",
                       title="Federal + FICA Tax Savings vs. HSA Contribution",
                       labels={"Contribution": "Your HSA Contribution ($)", "Net Tax Savings": "Tax Savings ($)"})
    fig_hsa.add_vline(x=hsa_employee, line_dash="dash", line_color="green",
                       annotation_text=f"Current: ${hsa_employee:,}")
    fig_hsa.add_vline(x=max(0, hsa_limit - hsa_employer), line_dash="dash", line_color="red",
                       annotation_text="Max Employee")
    st.plotly_chart(fig_hsa, use_container_width=True)

    max_employee_contrib = max(0, hsa_limit - hsa_employer)
    max_fed_savings = max_employee_contrib * (taxes["fed_marginal"] + MEDICARE_RATE)
    current_fed_savings = taxes["hsa_tax_savings"]

    col1, col2, col3 = st.columns(3)
    col1.metric("Current Federal + FICA Savings", f"${current_fed_savings:,.0f}")
    col2.metric("Max Possible Savings", f"${max_fed_savings:,.0f}")
    col3.metric("Additional Savings if Maxed", f"${max_fed_savings - current_fed_savings:,.0f}",
                 delta=f"+${remaining_hsa:,} more contribution")

    st.subheader("CA HSA Quirk")
    st.warning("""
**California does NOT conform to federal HSA tax treatment.**

| Tax | Federal | California |
|---|---|---|
| Contributions | Pre-tax (reduces AGI) | **Taxable** (no deduction) |
| Earnings/Growth | Tax-free | **Taxable** (treated as ordinary income) |
| Qualified medical withdrawals | Tax-free | Tax-free |
| Non-medical withdrawals (before 65) | Income + 20% penalty | Income tax only |

**Net Effect**: You still benefit from HSA because:
1. Federal + FICA savings (~{fed_rate:.0%} + 1.45%) outweigh CA cost ({ca_rate:.1%})
2. Medical withdrawals are always CA tax-free
3. After 65, withdrawals are treated like IRA (CA ordinary income — same as taxable account)

**CA Reporting**: You must track HSA investment gains and report them on CA Schedule CA.
""".format(fed_rate=taxes["fed_marginal"], ca_rate=taxes["ca_marginal"]))

    st.subheader("HSA Strategy Guide")
    st.markdown(f"""
**Maximize HSA as a stealth retirement account:**

1. **Contribute maximum**: ${hsa_limit:,}/year (you have ${remaining_hsa:,} of headroom)
2. **Invest your HSA**: Move to Fidelity HSA (low-cost index funds like FZROX/FZILX)
3. **Pay medical costs out-of-pocket** (if cash-flow allows) — let HSA grow tax-free federally
4. **Save ALL medical receipts** — you can reimburse yourself years later, tax-free (no time limit)
5. **After 65**: Withdraw for anything, pay only ordinary income tax (no penalty)

**Triple federal tax advantage** (HSA beats Roth IRA + 401k):
- Contribution: Pre-tax (deducted from federal AGI)
- Growth: Tax-free (federal)
- Withdrawal for medical: Tax-free forever

**Fidelity HSA**: Use `FIDELITY HSA` — no fees, access to all mutual funds including zero-cost index funds.
""")


st.divider()
st.caption(
    "Disclaimer: This tool provides estimates for educational purposes only. "
    "Tax laws change; consult a CPA or tax professional for your specific situation. "
    "Tax Year 2025 rates and brackets used. California-specific rules applied."
)
