import base64
import datetime as dt
import html
import io
import json
import os
import time

import boto3
import openpyxl
import pg8000.native

ZIP_SIGNATURE = b"PK\x03\x04"

# Layout of the workbook (change these if you reformat it).
# Every sheet except the roster sheet is one week:
#   row 1      = header: "Name", seven dates like "7-Dec-26", "Employee_id"
#   rows 2+    = one employee per row
ROSTER_SHEET = "emailer_list"   # read by the Employees Lambda, skipped here
HEADER_ROW = 1
FIRST_DAY_COL = 3   # column C = first day of the week
LAST_DAY_COL = 9    # column I = last day of the week
ID_COL = 10         # column J = Employee_id (e.g. emp2)
HEADER_DATE_FORMATS = ("%d-%b-%y", "%d-%b-%Y", "%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d")

# Past shifts are still saved, but left out of emails.
SKIP_PAST_SHIFTS = True

# Cell text (uppercased, without spaces, dashes, slashes or underscores) -> status
STATUS_ALIASES = {"OFF": "OFF", "ONCALL": "ON_CALL", "NA": "NA"}
STATUS_LABELS = {"OFF": "OFF", "ON_CALL": "On-Call", "NA": "N/A"}
TIME_FORMATS = ("%H:%M", "%I:%M %p", "%I:%M%p", "%I %p", "%I%p")



def respond(status, payload):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",  
        },
        "body": json.dumps(payload, default=str),
    }


def get_file_bytes(event):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode("latin-1")


def get_connection():
    return pg8000.native.Connection(
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ.get("DB_HOST", "postgres"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )




kms = boto3.client("kms")
TOKEN_ALG = "RSASSA_PKCS1_V1_5_SHA_256"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def read_token(event):
    """Return the token's claims if KMS confirms the signature and it hasn't expired, else None."""
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    token = headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        payload, sig = token.split(".")
        ok = kms.verify(KeyId=os.environ["TOKEN_KEY_ID"], Message=payload.encode(),
                        MessageType="RAW", Signature=unb64(sig),
                        SigningAlgorithm=TOKEN_ALG)["SignatureValid"]
    except Exception:          # bad format, or real AWS raising on a bad signature
        return None
    if not ok:
        return None
    claims = json.loads(unb64(payload))
    return claims if claims.get("exp", 0) > time.time() else None



def to_header_date(value):
    """A header cell -> date, or None. Accepts real Excel dates and text like '7-Dec-26'."""
    if isinstance(value, dt.datetime):
        return value.date() if value.year > 1900 else None
    if isinstance(value, dt.date):
        return value if value.year > 1900 else None
    if isinstance(value, str):
        for fmt in HEADER_DATE_FORMATS:
            try:
                return dt.datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                pass
    return None


def normalize_cell(value):
    """Turn one schedule cell into (status, start_time), or None if blank."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, dt.datetime):
        value = value.time()
    if isinstance(value, dt.time):
        return ("WORKING", value.replace(second=0, microsecond=0, tzinfo=None))
    if isinstance(value, float) and 0 <= value < 1:  # time as a fraction of a day
        minutes = round(value * 24 * 60) % (24 * 60)
        return ("WORKING", dt.time(minutes // 60, minutes % 60))

    text = str(value).strip()
    key = text.upper()
    for ch in " -/_":
        key = key.replace(ch, "")
    if key in STATUS_ALIASES:
        return (STATUS_ALIASES[key], None)
    for fmt in TIME_FORMATS:
        try:
            return ("WORKING", dt.datetime.strptime(text.upper(), fmt).time())
        except ValueError:
            pass
    raise ValueError(f"unrecognized value {text!r}")


def read_schedule(file_bytes):
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    shifts = {}     
    problems = []
    week_sheets = 0

    for ws in wb.worksheets:
        sheet = ws.title.strip()
        if sheet.lower() == ROSTER_SHEET.lower():
            continue
        header = next(ws.iter_rows(min_row=HEADER_ROW, max_row=HEADER_ROW,
                                   min_col=FIRST_DAY_COL, max_col=LAST_DAY_COL,
                                   values_only=True), ())
        dates = [to_header_date(v) for v in header]
        if not any(dates):
            problems.append(f"sheet '{sheet}': no dates in row {HEADER_ROW}, skipped")
            continue
        week_sheets += 1

        for row_num, row in enumerate(
            ws.iter_rows(min_row=HEADER_ROW + 1, min_col=FIRST_DAY_COL, max_col=ID_COL,
                         values_only=True),
            start=HEADER_ROW + 1,
        ):
            id_cell = row[ID_COL - FIRST_DAY_COL]
            if id_cell is None or not str(id_cell).strip():
                continue
            employee_id = str(id_cell).strip()
            day_cells = row[:LAST_DAY_COL - FIRST_DAY_COL + 1]
            for shift_date, value in zip(dates, day_cells):
                if shift_date is None:
                    continue
                try:
                    parsed = normalize_cell(value)
                except ValueError as e:
                    problems.append(f"sheet '{sheet}' row {row_num}, {fmt_date(shift_date)}: {e}")
                    continue
                if parsed is None:
                    continue
                status, start_time = parsed
                shifts[(employee_id, shift_date)] = {
                    "employee_id": employee_id,
                    "shift_date": shift_date,
                    "status": status,
                    "start_time": start_time,
                }

    if week_sheets == 0:
        raise ValueError("no week sheets with dates were found")
    return list(shifts.values()), problems



def load_employees(conn, ids):
    rows = conn.run(
        """
        SELECT employee_id, name, email, notify_opt_in
        FROM employees
        WHERE employee_id = ANY(CAST(:ids AS TEXT[]))
        """,
        ids=list(ids),
    )
    return {r[0]: {"name": r[1], "email": r[2], "notify_opt_in": r[3]} for r in rows}


def load_existing_shifts(conn, shifts):
    rows = conn.run(
        """
        SELECT employee_id, shift_date, status, start_time
        FROM shifts
        WHERE employee_id = ANY(CAST(:ids AS TEXT[]))
          AND shift_date BETWEEN :first AND :last
        """,
        ids=sorted({s["employee_id"] for s in shifts}),
        first=min(s["shift_date"] for s in shifts),
        last=max(s["shift_date"] for s in shifts),
    )
    return {(r[0], r[1]): (r[2], r[3]) for r in rows}


def find_changes(shifts, existing):
    changes, unchanged = [], 0
    for s in shifts:
        new_value = (s["status"], s["start_time"])
        old_value = existing.get((s["employee_id"], s["shift_date"]))
        if old_value == new_value:
            unchanged += 1
        else:
            changes.append({**s, "old": old_value})   
    return changes, unchanged




def upsert_shift(conn, shift):
    conn.run(
        """
        INSERT INTO shifts (employee_id, shift_date, status, start_time)
        VALUES (:employee_id, :shift_date, :status, :start_time)
        ON CONFLICT (employee_id, shift_date) DO UPDATE SET
            status = EXCLUDED.status,
            start_time = EXCLUDED.start_time,
            updated_at = now()
        """,
        employee_id=shift["employee_id"],
        shift_date=shift["shift_date"],
        status=shift["status"],
        start_time=shift["start_time"],
    )




def fmt_date(d):
    return f"{d:%a %b} {d.day}"           


def fmt_value(status, start_time):
    if status == "WORKING":
        return f"{start_time.hour}:{start_time.minute:02d}"
    return STATUS_LABELS.get(status, status)


def build_email(name, items):
    items = sorted(items, key=lambda c: c["shift_date"])
    new = [c for c in items if c["old"] is None]
    changed = [c for c in items if c["old"] is not None]
    count = len(items)
    subject = (f"Schedule update: {count} shift{'s' if count != 1 else ''}, "
               f"starting {fmt_date(items[0]['shift_date'])}")

    text = [f"Hi {name},", "", "Your schedule has been updated.", ""]
    parts = [f"<p>Hi {html.escape(name)},</p><p>Your schedule has been updated.</p>"]

    if new:
        text.append("New shifts:")
        parts.append("<h3>New shifts</h3><ul>")
        for c in new:
            value = fmt_value(c["status"], c["start_time"])
            text.append(f"  {fmt_date(c['shift_date'])}: {value}")
            parts.append(f"<li>{fmt_date(c['shift_date'])}: <b>{value}</b></li>")
        text.append("")
        parts.append("</ul>")

    if changed:
        text.append("Changed shifts:")
        parts.append("<h3>Changed shifts</h3><ul>")
        for c in changed:
            old = fmt_value(*c["old"])
            value = fmt_value(c["status"], c["start_time"])
            text.append(f"  {fmt_date(c['shift_date'])}: {old} -> {value}")
            parts.append(f"<li>{fmt_date(c['shift_date'])}: <s>{old}</s> → <b>{value}</b></li>")
        text.append("")
        parts.append("</ul>")

    text.append("You're getting this because you opted in to schedule notifications.")
    parts.append("<p><small>You're getting this because you opted in to "
                 "schedule notifications.</small></p>")
    return subject, "\n".join(text), "".join(parts)


def send_notifications(changes, employees):
    today = dt.date.today()
    by_employee = {}
    for c in changes:
        if SKIP_PAST_SHIFTS and c["shift_date"] < today:
            continue
        by_employee.setdefault(c["employee_id"], []).append(c)

    ses = boto3.client("ses", endpoint_url=os.environ.get("SES_ENDPOINT") or None)
    emailed, failed = [], []
    for employee_id, items in by_employee.items():
        emp = employees[employee_id]
        if not emp["notify_opt_in"] or not emp["email"]:
            continue
        subject, text, html_body = build_email(emp["name"], items)
        try:
            ses.send_email(
                Source=os.environ["SENDER_EMAIL"],
                Destination={"ToAddresses": [emp["email"]]},
                Message={
                    "Subject": {"Data": subject},
                    "Body": {"Text": {"Data": text}, "Html": {"Data": html_body}},
                },
            )
            emailed.append(employee_id)
        except Exception as e:   # one bad address shouldn't hide the others
            failed.append({"employee_id": employee_id, "error": str(e)})
    return emailed, failed




def lambda_handler(event, context):
    claims = read_token(event)
    if claims is None:
        return respond(401, {"error": "Sign in again"})
    if "admins" not in claims.get("groups", []):
        return respond(403, {"error": "Admins only"})

    file_bytes = get_file_bytes(event)
    if not file_bytes.startswith(ZIP_SIGNATURE):
        return respond(400, {"error": "Upload must be an .xlsx file"})

    try:
        shifts, problems = read_schedule(file_bytes)
    except Exception as e:
        return respond(400, {"error": f"Could not read workbook: {e}"})

    if not shifts:
        return respond(400, {"error": "No shifts found in the workbook", "problems": problems})

    conn = get_connection()
    try:
        conn.run("START TRANSACTION")
        employees = load_employees(conn, {s["employee_id"] for s in shifts})
        unknown = sorted({s["employee_id"] for s in shifts} - employees.keys())
        shifts = [s for s in shifts if s["employee_id"] in employees]

        changes, unchanged = [], 0
        if shifts:
            existing = load_existing_shifts(conn, shifts)
            changes, unchanged = find_changes(shifts, existing)
            for change in changes:
                upsert_shift(conn, change)
        conn.run("COMMIT")
    except Exception:
        try:
            conn.run("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()

    emailed, failed = send_notifications(changes, employees)

    return respond(200, {
        "new": sum(1 for c in changes if c["old"] is None),
        "changed": sum(1 for c in changes if c["old"] is not None),
        "unchanged": unchanged,
        "emailed": emailed,
        "email_failures": failed,
        "unknown_employees": unknown,
        "problems": problems,
    })
