"""
STEP 3 - Run the SQL engine, score each discrepancy, and export an Excel report.

Flow:  recon.db --(02_reconcile.sql)--> exceptions --(pandas scoring)--> Excel workbook
"""
import sqlite3

import numpy as np
import pandas as pd
from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

DB = "recon.db"
OUT = "Reconciliation_Report.xlsx"

# ---------------------------------------------------------------- 1. run SQL
conn = sqlite3.connect(DB)
with open("02_reconcile.sql") as f:
    conn.executescript(f.read())

exc = pd.read_sql("SELECT * FROM exceptions", conn)
matched = pd.read_sql("""
    SELECT m.txn_id, m.bank_id, l.account, l.ref_no, l.amount AS ledger_amount,
           b.amount AS bank_amount, m.amt_diff, m.day_gap
    FROM matched m JOIN ledger l USING (txn_id) JOIN bank b USING (bank_id)
    ORDER BY m.txn_id""", conn)
n_ledger = conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
n_bank = conn.execute("SELECT COUNT(*) FROM bank").fetchone()[0]

# ------------------------------------------------- 2. anomaly scoring (0-100)
# Idea: a discrepancy is more severe if (a) its TYPE is riskier and (b) more
# money is at stake. We blend both into one number, then rank by it.
TYPE_WEIGHT = {"DUPLICATE_BANK": 80, "AMOUNT_MISMATCH": 70, "BANK_ONLY": 60, "LEDGER_ONLY": 50}
W_TYPE, W_AMOUNT = 0.4, 0.6
HIGH_CUTOFF, MEDIUM_CUTOFF = 75, 60

exc["abs_impact"] = exc["variance"].abs()
cap = exc["abs_impact"].quantile(0.95)            # big outliers don't squash everyone else
amount_score = (100 * np.log1p(exc["abs_impact"]) / np.log1p(cap)).clip(upper=100)
exc["score"] = (W_TYPE * exc["exception_type"].map(TYPE_WEIGHT) + W_AMOUNT * amount_score).round(1)
exc["severity"] = np.where(exc["score"] >= HIGH_CUTOFF, "High",
                  np.where(exc["score"] >= MEDIUM_CUTOFF, "Medium", "Low"))
exc = exc.sort_values("score", ascending=False).reset_index(drop=True)
exc.insert(0, "rank", exc.index + 1)

# ---------------------------------------------------- 3. sanity check vs truth
truth = pd.read_sql("SELECT * FROM _truth", conn)
expected = truth[truth.scenario != "MATCHED"].scenario.value_counts()
found = exc.exception_type.value_counts()
print("\nPipeline check (injected problems vs. flagged):")
for s in expected.index:
    print(f"  {s:16s} injected={expected[s]:3d}  flagged={found.get(s, 0):3d}")
print(f"  auto-matched {len(matched)} of {n_ledger} ledger rows "
      f"({len(matched) / n_ledger:.1%})")
print("  severity mix:", exc.severity.value_counts().to_dict())

# ------------------------------------------------------------ 4. Excel report
FONT = "Arial"
base = Font(name=FONT, size=10)
bold = Font(name=FONT, size=10, bold=True)
blue = Font(name=FONT, size=10, color="0000FF")        # hardcoded inputs = blue
white_bold = Font(name=FONT, size=10, bold=True, color="FFFFFF")
head_fill = PatternFill("solid", fgColor="1F3864")
thin = Side(style="thin", color="BFBFBF")
box = Border(left=thin, right=thin, top=thin, bottom=thin)
MONEY = '#,##0.00;(#,##0.00);"-"'


def write_table(ws, df, money_cols=(), widths=None):
    """Write a DataFrame with a styled header row, freeze panes and filter."""
    ws.append(list(df.columns))
    for c in ws[1]:
        c.font, c.fill = white_bold, head_fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in df.itertuples(index=False):
        ws.append([None if (isinstance(v, float) and np.isnan(v)) else v for v in row])
    for r in ws.iter_rows(min_row=2):
        for c in r:
            c.font = base
            if ws.cell(1, c.column).value in money_cols:
                c.number_format = MONEY
    for i, col in enumerate(df.columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(col, 16)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


wb = Workbook()
ws_sum = wb.active
ws_sum.title = "Summary"

# --- Exceptions sheet
ws_exc = wb.create_sheet("Exceptions")
exc_cols = ["rank", "exception_type", "account", "txn_id", "bank_id", "ref_no", "ledger_amount",
            "bank_amount", "variance", "abs_impact", "day_gap", "score", "severity", "reason"]
write_table(ws_exc, exc[exc_cols],
            money_cols=("ledger_amount", "bank_amount", "variance", "abs_impact"),
            widths={"reason": 58, "exception_type": 19})
n = len(exc) + 1  # last data row
sev_rng = f"M2:M{n}"
ws_exc.conditional_formatting.add(sev_rng, CellIsRule(operator="equal", formula=['"High"'],
    fill=PatternFill("solid", bgColor="F8CBAD"), font=Font(name=FONT, bold=True, color="9C0006")))
ws_exc.conditional_formatting.add(sev_rng, CellIsRule(operator="equal", formula=['"Medium"'],
    fill=PatternFill("solid", bgColor="FFE699"), font=Font(name=FONT, color="7F6000")))
ws_exc.conditional_formatting.add(sev_rng, CellIsRule(operator="equal", formula=['"Low"'],
    fill=PatternFill("solid", bgColor="C6E0B4"), font=Font(name=FONT, color="375623")))
ws_exc.conditional_formatting.add(f"L2:L{n}", DataBarRule(start_type="num", start_value=0,
    end_type="num", end_value=100, color="5B9BD5"))

# --- Matched sheet
ws_m = wb.create_sheet("Matched")
write_table(ws_m, matched, money_cols=("ledger_amount", "bank_amount", "amt_diff"))
m_last = len(matched) + 1

# --- Notes sheet
ws_n = wb.create_sheet("Notes")
notes = [
    ("Assumptions & method", None),
    ("Data", "Synthetic ledger and bank data generated by 01_generate_data.py (random seed 42)."),
    ("Tolerance", "Amount within $1.00 and bank posting 0-3 days after ledger date counts as a match."),
    ("Match rule", "Mutual best match: closest amount, then closest date, rank 1 from both sides."),
    ("Duplicates", "Bank rows with same account, ref and amount within 3 days of an earlier row (SQL LAG)."),
    ("Score", f"{W_TYPE:.0%} x type weight + {W_AMOUNT:.0%} x log-scaled dollar impact (capped at the 95th percentile)."),
    ("Type weights", ", ".join(f"{k}={v}" for k, v in TYPE_WEIGHT.items())),
    ("Severity", f"High >= {HIGH_CUTOFF}, Medium >= {MEDIUM_CUTOFF}, otherwise Low."),
    ("Variance sign", "variance = bank amount - ledger amount. LEDGER_ONLY is shown as a negative variance."),
    ("Summary sheet", "Counts and dollar totals are live formulas over the Exceptions and Matched sheets."),
]
for r, (a, b) in enumerate(notes, 1):
    ws_n.cell(r, 1, a).font = bold
    if b:
        ws_n.cell(r, 2, b).font = base
ws_n.column_dimensions["A"].width = 22
ws_n.column_dimensions["B"].width = 110

# --- Summary sheet (formulas, so it updates if someone edits the data)
s = ws_sum
s["A1"] = "Financial Reconciliation - Summary"
s["A1"].font = Font(name=FONT, size=14, bold=True)
s["A3"], s["B3"] = "Run statistics", None
s["A3"].font = bold
stats = [
    ("Ledger transactions", n_ledger, blue),
    ("Bank transactions", n_bank, blue),
    ("Auto-matched pairs", f"=COUNTA(Matched!A2:A{m_last})", base),
    ("Auto-match rate (of ledger)", "=B6/B4", base),
    ("Exceptions flagged", f"=COUNTA(Exceptions!A2:A{n})", base),
    ("Total $ impact of exceptions", f"=SUM(Exceptions!J2:J{n})", base),
]
for i, (label, val, f) in enumerate(stats, 4):
    s.cell(i, 1, label).font = base
    c = s.cell(i, 2, val)
    c.font = f
c_rate = s["B7"]; c_rate.number_format = "0.0%"
s["B9"].number_format = MONEY
s["C4"] = "Blue = values from the pipeline run (hardcoded); black = formulas"
s["C4"].font = Font(name=FONT, size=9, italic=True, color="7F7F7F")

hdr = ["Exception type", "High", "Medium", "Low", "Total count", "$ impact"]
for j, h in enumerate(hdr, 1):
    c = s.cell(12, j, h)
    c.font, c.fill, c.border = white_bold, head_fill, box
    c.alignment = Alignment(horizontal="center")
s["A11"] = "Pivot summary: exceptions by type and severity"
s["A11"].font = bold
types = list(TYPE_WEIGHT)
for i, t in enumerate(types, 13):
    s.cell(i, 1, t)
    for j, sev in enumerate(["High", "Medium", "Low"], 2):
        s.cell(i, j, f'=COUNTIFS(Exceptions!$B$2:$B${n},$A{i},Exceptions!$M$2:$M${n},{get_column_letter(j)}$12)')
    s.cell(i, 5, f"=SUM(B{i}:D{i})")
    s.cell(i, 6, f'=SUMIFS(Exceptions!$J$2:$J${n},Exceptions!$B$2:$B${n},$A{i})').number_format = MONEY
tot = 13 + len(types)
s.cell(tot, 1, "Total")
for j in range(2, 7):
    L = get_column_letter(j)
    c = s.cell(tot, j, f"=SUM({L}13:{L}{tot - 1})")
    if j == 6:
        c.number_format = MONEY
for r in range(13, tot + 1):
    for j in range(1, 7):
        c = s.cell(r, j)
        c.font = bold if r == tot else base
        c.border = box
s.conditional_formatting.add(f"B13:B{tot - 1}", CellIsRule(operator="greaterThan", formula=["0"],
    fill=PatternFill("solid", bgColor="F8CBAD")))
s.conditional_formatting.add(f"C13:C{tot - 1}", CellIsRule(operator="greaterThan", formula=["0"],
    fill=PatternFill("solid", bgColor="FFE699")))
s.conditional_formatting.add(f"D13:D{tot - 1}", CellIsRule(operator="greaterThan", formula=["0"],
    fill=PatternFill("solid", bgColor="C6E0B4")))
s.column_dimensions["A"].width = 32
for L in "BCDEF":
    s.column_dimensions[L].width = 16

wb.save(OUT)
print(f"\nSaved {OUT}")
conn.close()
