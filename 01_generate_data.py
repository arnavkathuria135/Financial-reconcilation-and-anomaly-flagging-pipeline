"""
STEP 1 - Create two fake financial data sources inside a SQLite database.

WHY: Real company data is private, so we simulate it. In real life:
  - `ledger` = the company's own books (what we THINK we paid/received)
  - `bank`   = the bank statement      (what ACTUALLY happened)
Reconciliation = proving those two agree, and investigating where they don't.

We deliberately inject known problems (missing rows, duplicates, wrong amounts,
rounding noise, delayed posting). We store the "answer key" in a table called
`_truth` so that later we can check whether our pipeline caught them.
"""
import random
import sqlite3
from datetime import date, timedelta

random.seed(42)  # same fake data every run -> reproducible results
DB = "recon.db"
N_LEDGER = 2000
ACCOUNTS = ["ACC-1001", "ACC-1002", "ACC-1003", "ACC-1004"]
VENDORS = ["Acme Corp", "Globex", "Initech", "Umbrella Ltd", "Stark Supplies",
           "Wayne Logistics", "Hooli Cloud", "Wonka Foods"]

conn = sqlite3.connect(DB)
cur = conn.cursor()
cur.executescript("""
DROP TABLE IF EXISTS ledger;  DROP TABLE IF EXISTS bank;  DROP TABLE IF EXISTS _truth;
CREATE TABLE ledger (txn_id INTEGER PRIMARY KEY, account TEXT, txn_date TEXT,
                     amount REAL, vendor TEXT, ref_no TEXT);
CREATE TABLE bank   (bank_id INTEGER PRIMARY KEY, account TEXT, post_date TEXT,
                     amount REAL, description TEXT, ref_no TEXT);
CREATE TABLE _truth (txn_id INTEGER, bank_id INTEGER, scenario TEXT);  -- answer key
""")

start = date(2026, 1, 1)
bank_id = 0


def add_bank(account, d, amount, desc, ref):
    """Insert one bank row and return its id."""
    global bank_id
    bank_id += 1
    cur.execute("INSERT INTO bank VALUES (?,?,?,?,?,?)",
                (bank_id, account, d.isoformat(), round(amount, 2), desc, ref))
    return bank_id


for i in range(1, N_LEDGER + 1):
    acct = random.choice(ACCOUNTS)
    d = start + timedelta(days=random.randint(0, 330))
    amt = round(min(random.lognormvariate(6.2, 1.0), 60000), 2)  # mostly small, a few large
    amt = max(amt, 50.0)
    ref = f"REF-{i:06d}"
    cur.execute("INSERT INTO ledger VALUES (?,?,?,?,?,?)",
                (i, acct, d.isoformat(), amt, random.choice(VENDORS), ref))

    lag = random.choices([0, 1, 2, 3], weights=[40, 35, 15, 10])[0]  # bank posts a bit later
    bd = d + timedelta(days=lag)
    p = random.random()

    if p < 0.04:                                   # never reached the bank
        cur.execute("INSERT INTO _truth VALUES (?,?,?)", (i, None, "LEDGER_ONLY"))
    elif p < 0.07:                                 # bank amount is clearly different
        factor = random.choice([random.uniform(0.85, 0.95), random.uniform(1.05, 1.15)])
        b = add_bank(acct, bd, amt * factor, f"PAYMENT {ref}", ref)
        cur.execute("INSERT INTO _truth VALUES (?,?,?)", (i, b, "AMOUNT_MISMATCH"))
    elif p < 0.10:                                 # bank charged us twice
        b1 = add_bank(acct, bd, amt, f"PAYMENT {ref}", ref)
        b2 = add_bank(acct, bd + timedelta(days=random.randint(0, 2)), amt, f"PAYMENT {ref}", ref)
        cur.execute("INSERT INTO _truth VALUES (?,?,?)", (i, b1, "MATCHED"))
        cur.execute("INSERT INTO _truth VALUES (?,?,?)", (None, b2, "DUPLICATE_BANK"))
    else:                                          # normal row (maybe with tiny rounding noise)
        noise = 0.0 if random.random() < 0.7 else round(random.uniform(-0.75, 0.75), 2)
        b = add_bank(acct, bd, amt + noise, f"PAYMENT {ref}", ref)
        cur.execute("INSERT INTO _truth VALUES (?,?,?)", (i, b, "MATCHED"))

# Bank-only rows: fees / unknown transactions that exist in the bank but not our books
for k in range(40):
    d = start + timedelta(days=random.randint(0, 335))
    b = add_bank(random.choice(ACCOUNTS), d, round(random.uniform(20, 4000), 2),
                 "UNIDENTIFIED DEBIT", f"BNK-{k:04d}")
    cur.execute("INSERT INTO _truth VALUES (?,?,?)", (None, b, "BANK_ONLY"))

conn.commit()
print(f"ledger rows: {N_LEDGER}, bank rows: {bank_id}")
conn.close()
