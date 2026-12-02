# Automated Financial Reconciliation & Anomaly Flagging Pipeline
Run in order:
    python 01_generate_data.py   # fake ledger + bank data -> recon.db
    python 03_run_pipeline.py    # runs 02_reconcile.sql, scores anomalies, writes Reconciliation_Report.xlsx
Requires: Python 3, pandas, numpy, openpyxl (SQLite is built into Python).
