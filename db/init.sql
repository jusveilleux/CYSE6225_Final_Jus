CREATE TABLE IF NOT EXISTS employees (
    employee_id    TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    email          TEXT UNIQUE,
    notify_opt_in  BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS shifts (
    employee_id  TEXT NOT NULL REFERENCES employees(employee_id),
    shift_date   DATE NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('WORKING', 'OFF', 'ON_CALL', 'NA')),
    start_time   TIME,
    updated_at   TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (employee_id, shift_date),
    -- a start time only when working, and always when working
    CHECK ((status = 'WORKING') = (start_time IS NOT NULL))
);