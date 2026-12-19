import base64
import io
import json
import os
import time

import boto3
import openpyxl
import pg8000.native

ZIP_SIGNATURE = b"PK\x03\x04"

# Fixed layout of the current workbook (change these when you reformat it)
ROSTER_SHEET = "emailer_list"
ROSTER_FIRST_ROW = 2   # row 1 is the header
ROSTER_LAST_ROW = 6    # 5 employees
ROSTER_FIRST_COL = 2   # column B = Name
ROSTER_LAST_COL = 5    # column E = Employee_id


def respond(status, payload):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",   # the S3 page calls this from the browser
        },
        "body": json.dumps(payload, default=str),
    }


def get_file_bytes(event):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode("latin-1")


def to_bool(value):
    return str(value).strip().lower() in ("yes", "y", "true", "1")


def read_roster(file_bytes):
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    ws = wb[ROSTER_SHEET]
    employees = []
    for name, email, notify, employee_id in ws.iter_rows(
        min_row=ROSTER_FIRST_ROW,
        max_row=ROSTER_LAST_ROW,
        min_col=ROSTER_FIRST_COL,
        max_col=ROSTER_LAST_COL,
        values_only=True,
    ):
        if not employee_id:
            continue
        employees.append({
            "employee_id": str(employee_id).strip(),
            "name": str(name).strip(),
            "email": str(email).strip() if email else None,
            "notify_opt_in": to_bool(notify),
        })
    return employees


# ---------- sign-in tokens (verified with KMS) ----------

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


def get_connection():
    return pg8000.native.Connection(
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ.get("DB_HOST", "postgres"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )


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
        employees = read_roster(file_bytes)
    except KeyError:
        return respond(400, {"error": f"Workbook has no '{ROSTER_SHEET}' sheet"})
    except Exception as e:
        return respond(400, {"error": f"Could not read workbook: {e}"})

    conn = get_connection()
    try:
        for emp in employees:
            conn.run(
                """
                INSERT INTO employees (employee_id, name, email, notify_opt_in)
                VALUES (:employee_id, :name, :email, :notify_opt_in)
                ON CONFLICT (employee_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    email = EXCLUDED.email
                    -- notify_opt_in is NOT overwritten: once an employee exists,
                    -- their own choice (set on the website) wins over the roster
                """,
                **emp,
            )
    finally:
        conn.close()

    return respond(200, {"upserted": len(employees), "employees": employees})