-- STEP 2 - The reconciliation engine, written in pure SQL (SQLite).
-- Goal: pair each ledger row with its bank row automatically, and list what is left over.

-- ---------------------------------------------------------------------------
-- 0. Settings. Change these two numbers to make matching stricter or looser.
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS params;
CREATE TABLE params AS SELECT 1.00 AS tolerance_amt, 3 AS max_days;

-- ---------------------------------------------------------------------------
-- 1. WINDOW FUNCTIONS (LAG / LEAD): find duplicate bank rows.
--    A "window" lets each row peek at its neighbours. We group bank rows that
--    share account + ref + amount, sort them by date, then:
--      LAG  = look at the PREVIOUS row in that group
--      LEAD = look at the NEXT row in that group
--    If the previous one is <=3 days earlier, this row is a duplicate.
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS bank_flagged;
CREATE TABLE bank_flagged AS
SELECT b.*,
       LAG(post_date)  OVER w AS prev_date,
       LEAD(post_date) OVER w AS next_date
FROM bank b
WINDOW w AS (PARTITION BY account, ref_no, amount ORDER BY post_date, bank_id);

DROP TABLE IF EXISTS bank_clean;
CREATE TABLE bank_clean AS
SELECT *,
       CASE WHEN prev_date IS NOT NULL
             AND julianday(post_date) - julianday(prev_date) <= 3 THEN 1 ELSE 0 END AS is_dup,
       CASE WHEN next_date IS NOT NULL
             AND julianday(next_date) - julianday(post_date) <= 3 THEN 1 ELSE 0 END AS has_dup
FROM bank_flagged;

-- ---------------------------------------------------------------------------
-- 2. TOLERANCE JOIN: instead of requiring amount = amount and date = date
--    (which almost never holds in real data), we allow a small gap in both.
--    The bank can post on the same day or up to max_days AFTER our booking.
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS candidates;
CREATE TABLE candidates AS
SELECT l.txn_id,
       b.bank_id,
       ROUND(b.amount - l.amount, 2)                                   AS amt_diff,
       CAST(julianday(b.post_date) - julianday(l.txn_date) AS INTEGER) AS day_gap
FROM ledger l
JOIN bank_clean b
  ON  b.account = l.account
  AND b.is_dup  = 0                                    -- ignore duplicate bank rows
  AND ABS(b.amount - l.amount) <= (SELECT tolerance_amt FROM params)
  AND julianday(b.post_date) - julianday(l.txn_date)
        BETWEEN 0 AND (SELECT max_days FROM params);

-- ---------------------------------------------------------------------------
-- 3. One ledger row might have several candidate bank rows (and vice versa).
--    ROW_NUMBER() ranks the candidates by "closest amount, then closest date".
--    We keep a pair only if it is rank 1 from BOTH sides ("mutual best match").
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS ranked;
CREATE TABLE ranked AS
SELECT *,
       ROW_NUMBER() OVER (PARTITION BY txn_id  ORDER BY ABS(amt_diff), day_gap, bank_id) AS rk_ledger,
       ROW_NUMBER() OVER (PARTITION BY bank_id ORDER BY ABS(amt_diff), day_gap, txn_id)  AS rk_bank
FROM candidates;

DROP TABLE IF EXISTS matched;
CREATE TABLE matched AS
SELECT txn_id, bank_id, amt_diff, day_gap
FROM ranked
WHERE rk_ledger = 1 AND rk_bank = 1;          -- these are "automatically resolved"

-- ---------------------------------------------------------------------------
-- 4. Leftovers = everything not matched (and bank duplicates are set aside).
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS unmatched_ledger;
CREATE TABLE unmatched_ledger AS
SELECT * FROM ledger WHERE txn_id NOT IN (SELECT txn_id FROM matched);

DROP TABLE IF EXISTS unmatched_bank;
CREATE TABLE unmatched_bank AS
SELECT * FROM bank_clean
WHERE is_dup = 0 AND bank_id NOT IN (SELECT bank_id FROM matched);

-- ---------------------------------------------------------------------------
-- 5. Build the EXCEPTIONS list (the discrepancies a human auditor must review).
--    variance = bank amount - ledger amount  (sign shows the direction)
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS exceptions;
CREATE TABLE exceptions AS

-- 5a. Same reference on both sides but the amount is clearly different
SELECT 'AMOUNT_MISMATCH' AS exception_type, l.account, l.txn_id, b.bank_id, l.ref_no,
       l.amount AS ledger_amount, b.amount AS bank_amount,
       ROUND(b.amount - l.amount, 2) AS variance,
       CAST(julianday(b.post_date) - julianday(l.txn_date) AS INTEGER) AS day_gap,
       'Ledger and bank amounts differ by more than the tolerance' AS reason
FROM unmatched_ledger l JOIN unmatched_bank b ON b.ref_no = l.ref_no

UNION ALL
-- 5b. In our books, never reached the bank
SELECT 'LEDGER_ONLY', l.account, l.txn_id, NULL, l.ref_no,
       l.amount, NULL, -l.amount, NULL,
       'Booked in ledger but no matching bank transaction found'
FROM unmatched_ledger l
WHERE l.ref_no NOT IN (SELECT ref_no FROM unmatched_bank)

UNION ALL
-- 5c. At the bank, but we never booked it
SELECT 'BANK_ONLY', b.account, NULL, b.bank_id, b.ref_no,
       NULL, b.amount, b.amount, NULL,
       'Bank transaction with no matching ledger entry'
FROM unmatched_bank b
WHERE b.ref_no NOT IN (SELECT ref_no FROM unmatched_ledger)

UNION ALL
-- 5d. Bank posted the same transaction more than once (found with LAG above)
SELECT 'DUPLICATE_BANK', b.account, NULL, b.bank_id, b.ref_no,
       NULL, b.amount, b.amount, NULL,
       'Same account, reference and amount posted again within 3 days'
FROM bank_clean b
WHERE b.is_dup = 1;
