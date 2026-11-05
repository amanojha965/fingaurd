-- ==============================================================================
-- FinGuard — Synthetic Financial Lending & Customer Retention Schema
-- PostgreSQL 16 Initialization Script:
--   1. Core relational schema (customers, loans, repayments, credit_events)
--   2. Deterministic synthetic seed data (120 customers, 180 loans,
--      640+ repayments, 240 credit_events) including NULL/refund/zero-loan cases
--   3. Least-privilege role `finguard_readonly` with column-level PII exclusion
--      and 5000ms statement_timeout
--   4. Row-Level Security (RLS) policy on `loans`
-- ==============================================================================

BEGIN;

-- ------------------------------------------------------------------------------
-- 1. Tables & Foreign Keys
-- ------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS customers (
    customer_id SERIAL PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,      -- PII: blocked from readonly & AST
    phone VARCHAR(32) NOT NULL,              -- PII: blocked from readonly & AST
    ssn_last4 CHAR(4) NOT NULL,              -- PII: blocked from readonly & AST
    segment VARCHAR(40) NOT NULL CHECK (segment IN ('prime', 'near_prime', 'subprime', 'small_business')),
    city VARCHAR(80) NOT NULL,
    region VARCHAR(40) NOT NULL CHECK (region IN ('Northeast', 'Midwest', 'South', 'West')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS loans (
    loan_id SERIAL PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    loan_type VARCHAR(40) NOT NULL CHECK (loan_type IN ('personal', 'auto', 'mortgage', 'small_business', 'credit_builder')),
    principal_amount NUMERIC(12, 2) NOT NULL CHECK (principal_amount > 0),
    interest_rate NUMERIC(5, 2) NOT NULL CHECK (interest_rate >= 0),
    tenure_months INT NOT NULL CHECK (tenure_months > 0),
    status VARCHAR(20) NOT NULL CHECK (status IN ('active', 'closed', 'defaulted', 'charged_off')),
    disbursed_at DATE NOT NULL,
    maturity_at DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS repayments (
    repayment_id SERIAL PRIMARY KEY,
    loan_id INT NOT NULL REFERENCES loans(loan_id) ON DELETE RESTRICT,
    due_date DATE NOT NULL,
    paid_date DATE NULL, -- NULL for missed repayments
    amount_due NUMERIC(12, 2) NOT NULL CHECK (amount_due > 0),
    amount_paid NUMERIC(12, 2) NOT NULL CHECK (amount_paid >= 0),
    status VARCHAR(20) NOT NULL CHECK (status IN ('on_time', 'late', 'missed', 'refunded'))
);

CREATE TABLE IF NOT EXISTS credit_events (
    event_id SERIAL PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    event_type VARCHAR(50) NOT NULL CHECK (
        event_type IN (
            'hard_inquiry',
            'delinquency_30d',
            'delinquency_60d',
            'delinquency_90d',
            'credit_limit_increase',
            'payoff',
            'charge_off',
            'bureau_score_refresh'
        )
    ),
    score_delta INT NOT NULL,
    event_date DATE NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_customers_region_segment ON customers(region, segment);
CREATE INDEX IF NOT EXISTS idx_loans_customer_status ON loans(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_loans_disbursed_at ON loans(disbursed_at);
CREATE INDEX IF NOT EXISTS idx_repayments_loan_status ON repayments(loan_id, status);
CREATE INDEX IF NOT EXISTS idx_repayments_due_date ON repayments(due_date);
CREATE INDEX IF NOT EXISTS idx_credit_events_customer_date ON credit_events(customer_id, event_date);

-- ------------------------------------------------------------------------------
-- 2. Deterministic Seed Data
-- ------------------------------------------------------------------------------

-- 2a. Seed 120 customers across 4 regions and 4 segments
INSERT INTO customers (
    customer_id,
    full_name,
    email,
    phone,
    ssn_last4,
    segment,
    city,
    region,
    created_at
)
SELECT
    i AS customer_id,
    (ARRAY['Aarav','Elena','Marcus','Priya','Liam','Sofia','Noah','Maya','Ethan','Nadia','Lucas','Chloe'])[1 + ((i - 1) % 12)]
        || ' ' ||
        (ARRAY['Patel','Rivera','Bennett','Nair','Carter','Kim','Brooks','Hassan','Foster','Morales'])[1 + (((i - 1) / 12) % 10)] AS full_name,
    'borrower_' || i || '@synthetic-lending.test' AS email,
    '+1-555-' || LPAD((100 + i)::text, 3, '0') || '-' || LPAD(((i * 73) % 9000 + 1000)::text, 4, '0') AS phone,
    LPAD(((1000 + i * 79) % 9000 + 1000)::text, 4, '0') AS ssn_last4,
    (ARRAY['prime','near_prime','subprime','small_business','prime','near_prime'])[1 + ((i - 1) % 6)] AS segment,
    CASE ((i - 1) % 4)
        WHEN 0 THEN (ARRAY['New York','Boston','Philadelphia'])[1 + ((i - 1) % 3)]
        WHEN 1 THEN (ARRAY['Chicago','Minneapolis','Columbus'])[1 + ((i - 1) % 3)]
        WHEN 2 THEN (ARRAY['Austin','Atlanta','Charlotte'])[1 + ((i - 1) % 3)]
        ELSE (ARRAY['San Francisco','Seattle','Denver'])[1 + ((i - 1) % 3)]
    END AS city,
    (ARRAY['Northeast','Midwest','South','West'])[1 + ((i - 1) % 4)] AS region,
    NOW() - MAKE_INTERVAL(days => 40 + ((i * 11) % 900)) AS created_at
FROM generate_series(1, 120) AS s(i)
ON CONFLICT (customer_id) DO NOTHING;

-- 2b. Seed 180 loans:
--     - Loans 1..115: Customers 1..85 (mix of active, closed, defaulted, charged_off)
--     - Loans 116..140: Customers 86..100 (strictly closed > 90 days ago => churned borrowers)
--     - Loans 141..155: Customers 101..110 (closed within last 60 days => non-churned closed)
--     - Loans 156..175: Customers 111..115 + recent 90-day disbursements (mix of active/defaulted)
--     - Loans 176..180: Customers 1..5 (brand new active loans with 0 repayments yet)
--     - Customers 116..120 intentionally have 0 loans (LEFT JOIN edge case)
WITH loan_base AS (
    SELECT
        i AS loan_id,
        CASE
            WHEN i <= 115 THEN 1 + ((i - 1) % 85)
            WHEN i <= 140 THEN 86 + ((i - 116) % 15)
            WHEN i <= 155 THEN 101 + ((i - 141) % 10)
            WHEN i <= 175 THEN 111 + ((i - 156) % 5)
            ELSE 1 + (i - 176)
        END AS customer_id,
        (ARRAY['personal','auto','mortgage','small_business','credit_builder'])[1 + ((i - 1) % 5)] AS loan_type,
        ROUND((
            CASE (i % 5)
                WHEN 0 THEN 18000 + ((i * 750) % 25000)
                WHEN 1 THEN 8500 + ((i * 420) % 16000)
                WHEN 2 THEN 140000 + ((i * 3100) % 220000)
                WHEN 3 THEN 25000 + ((i * 1100) % 60000)
                ELSE 2500 + ((i * 180) % 5500)
            END
        )::numeric, 2) AS principal_amount,
        ROUND((
            CASE (i % 5)
                WHEN 2 THEN 5.75 + ((i % 7) * 0.35)
                WHEN 4 THEN 14.50 + ((i % 9) * 0.65)
                ELSE 7.90 + ((i % 10) * 0.85)
            END
        )::numeric, 2) AS interest_rate,
        CASE
            WHEN i BETWEEN 116 AND 155 THEN 12
            ELSE (ARRAY[12, 24, 36, 48, 60])[1 + ((i - 1) % 5)]
        END AS tenure_months,
        CASE
            WHEN i BETWEEN 116 AND 155 THEN 'closed'
            WHEN i BETWEEN 176 AND 180 THEN 'active'
            WHEN (i % 11) = 0 THEN 'charged_off'
            WHEN (i % 7) = 0 THEN 'defaulted'
            WHEN (i % 4) = 0 THEN 'closed'
            ELSE 'active'
        END AS status,
        CASE
            WHEN i BETWEEN 116 AND 140 THEN (CURRENT_DATE - MAKE_INTERVAL(days => 520 + ((i * 7) % 180)))::date
            WHEN i BETWEEN 141 AND 155 THEN (CURRENT_DATE - MAKE_INTERVAL(days => 380 + (i % 40)))::date
            WHEN i BETWEEN 156 AND 175 THEN (CURRENT_DATE - MAKE_INTERVAL(days => 40 + ((i * 3) % 45)))::date
            WHEN i BETWEEN 176 AND 180 THEN (CURRENT_DATE - MAKE_INTERVAL(days => 5 + (i % 8)))::date
            ELSE (CURRENT_DATE - MAKE_INTERVAL(days => 150 + ((i * 13) % 540)))::date
        END AS disbursed_at
    FROM generate_series(1, 180) AS s(i)
)
INSERT INTO loans (
    loan_id,
    customer_id,
    loan_type,
    principal_amount,
    interest_rate,
    tenure_months,
    status,
    disbursed_at,
    maturity_at
)
SELECT
    loan_id,
    customer_id,
    loan_type,
    principal_amount,
    interest_rate,
    tenure_months,
    status,
    disbursed_at,
    (disbursed_at + MAKE_INTERVAL(months => tenure_months))::date AS maturity_at
FROM loan_base
ON CONFLICT (loan_id) DO NOTHING;

-- 2c. Seed ~640+ repayments across loans 1..175 (loans 176..180 have 0 repayments intentionally)
--     Covers on_time, late (1-30, 31-60, 61-90, 90+ DPD), missed (paid_date IS NULL),
--     and refunded (amount_paid = amount_due, must be excluded from net collected metrics).
WITH installment_plan AS (
    SELECT
        l.loan_id,
        l.status AS loan_status,
        g.inst_num,
        (l.disbursed_at + MAKE_INTERVAL(months => g.inst_num))::date AS due_date,
        ROUND(((l.principal_amount / l.tenure_months) * (1 + l.interest_rate / 1200.0))::numeric, 2) AS amount_due
    FROM loans l
    CROSS JOIN generate_series(1, 4) AS g(inst_num)
    WHERE l.loan_id <= 175
      AND (l.disbursed_at + MAKE_INTERVAL(months => g.inst_num))::date <= CURRENT_DATE
),
classified_repayments AS (
    SELECT
        loan_id,
        due_date,
        amount_due,
        CASE
            WHEN ((loan_id + inst_num) % 19) = 0 THEN 'refunded'
            WHEN loan_status IN ('defaulted', 'charged_off') AND inst_num >= 3 THEN 'missed'
            WHEN loan_status IN ('defaulted', 'charged_off') AND inst_num = 2 THEN 'late'
            WHEN loan_status = 'active' AND ((loan_id * 3 + inst_num) % 13) = 0 THEN 'missed'
            WHEN ((loan_id * 5 + inst_num) % 6) = 0 THEN 'late'
            ELSE 'on_time'
        END AS rep_status,
        CASE
            WHEN ((loan_id + inst_num) % 4) = 0 THEN 105
            WHEN ((loan_id + inst_num) % 4) = 1 THEN 72
            WHEN ((loan_id + inst_num) % 4) = 2 THEN 41
            ELSE 14
        END AS late_days
    FROM installment_plan
)
INSERT INTO repayments (
    loan_id,
    due_date,
    paid_date,
    amount_due,
    amount_paid,
    status
)
SELECT
    loan_id,
    due_date,
    CASE
        WHEN rep_status = 'missed' THEN NULL
        WHEN rep_status = 'on_time' THEN (due_date - MAKE_INTERVAL(days => (loan_id % 4)))::date
        WHEN rep_status = 'refunded' THEN (due_date + INTERVAL '2 days')::date
        ELSE LEAST((due_date + MAKE_INTERVAL(days => late_days))::date, CURRENT_DATE)
    END AS paid_date,
    amount_due,
    CASE
        WHEN rep_status = 'missed' THEN 0.00
        WHEN rep_status = 'late' AND (loan_id % 3 = 0) THEN ROUND((amount_due * 0.75)::numeric, 2)
        ELSE amount_due
    END AS amount_paid,
    rep_status
FROM classified_repayments;

-- 2d. Seed 240 credit_events (2 events for customers 1..117 + 6 additional events;
--     customers 118..120 intentionally have 0 credit events for LEFT JOIN coverage)
INSERT INTO credit_events (
    event_id,
    customer_id,
    event_type,
    score_delta,
    event_date
)
SELECT
    i AS event_id,
    CASE
        WHEN i <= 234 THEN 1 + ((i - 1) % 117)
        ELSE 1 + (i - 235)
    END AS customer_id,
    (ARRAY[
        'hard_inquiry',
        'delinquency_30d',
        'delinquency_60d',
        'delinquency_90d',
        'credit_limit_increase',
        'payoff',
        'charge_off',
        'bureau_score_refresh'
    ])[1 + ((i - 1) % 8)] AS event_type,
    CASE ((i - 1) % 8)
        WHEN 0 THEN -8
        WHEN 1 THEN -28
        WHEN 2 THEN -45
        WHEN 3 THEN -65
        WHEN 4 THEN 18
        WHEN 5 THEN 25
        WHEN 6 THEN -85
        ELSE 12
    END AS score_delta,
    (CURRENT_DATE - MAKE_INTERVAL(days => (i * 5) % 360))::date AS event_date
FROM generate_series(1, 240) AS s(i)
ON CONFLICT (event_id) DO NOTHING;

-- Synchronize serial sequences with explicitly seeded IDs
SELECT setval(pg_get_serial_sequence('customers', 'customer_id'), COALESCE((SELECT MAX(customer_id) FROM customers), 1));
SELECT setval(pg_get_serial_sequence('loans', 'loan_id'), COALESCE((SELECT MAX(loan_id) FROM loans), 1));
SELECT setval(pg_get_serial_sequence('repayments', 'repayment_id'), COALESCE((SELECT MAX(repayment_id) FROM repayments), 1));
SELECT setval(pg_get_serial_sequence('credit_events', 'event_id'), COALESCE((SELECT MAX(event_id) FROM credit_events), 1));

-- ------------------------------------------------------------------------------
-- 3. Least-Privilege Read-Only Role & PII Column-Level Protection
-- ------------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finguard_readonly') THEN
        CREATE ROLE finguard_readonly WITH LOGIN PASSWORD 'finguard_readonly_pass';
    END IF;
END
$$;

ALTER ROLE finguard_readonly SET statement_timeout = '5000ms';
ALTER ROLE finguard_readonly SET default_transaction_read_only = on;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;

GRANT USAGE ON SCHEMA public TO finguard_readonly;

-- Column-level SELECT on customers explicitly EXCLUDES email, phone, ssn_last4
GRANT SELECT (customer_id, full_name, segment, city, region, created_at) ON customers TO finguard_readonly;
GRANT SELECT ON loans, repayments, credit_events TO finguard_readonly;

-- ------------------------------------------------------------------------------
-- 4. Row-Level Security (RLS) Policy on `loans`
-- ------------------------------------------------------------------------------
-- By default (app.allowed_region unset or '*'), finguard_readonly accesses all
-- rows. Setting `SET LOCAL app.allowed_region = 'Northeast'` restricts rows to
-- loans belonging to customers in that region.

ALTER TABLE loans ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS loans_region_isolation_policy ON loans;

CREATE POLICY loans_region_isolation_policy ON loans
    FOR SELECT
    TO finguard_readonly
    USING (
        NULLIF(current_setting('app.allowed_region', true), '') IS NULL
        OR current_setting('app.allowed_region', true) = '*'
        OR EXISTS (
            SELECT 1
            FROM customers c
            WHERE c.customer_id = loans.customer_id
              AND c.region = current_setting('app.allowed_region', true)
        )
    );

COMMIT;
