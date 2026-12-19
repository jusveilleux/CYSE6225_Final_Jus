"""Portal Lambda: lets a signed-in employee see their shifts and set email notifications.

GET /me/schedule        -> {"employee_id", "name", "notify_opt_in", "shifts": [...]}
PUT /me/notifications   {"notify_opt_in": true|false} -> {"notify_opt_in": ...}

The employee ID always comes from the signed token, never from the request,
so one employee can't read or change another's data.
Needs pg8000:  pip install pg8000 --target portal
"""
import base64
import json
import os
import time

import boto3
import pg8000.native

kms = boto3.client("kms")
TOKEN_ALG = "RSASSA_PKCS1_V1_5_SHA_256"
STATUS_LABELS = {"OFF": "OFF", "ON_CALL": "On-Call", "NA": "N/A"}


def respond(status, payload):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(payload, default=str),
    }


def get_body_text(event):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body).decode("utf-8")
    return body


# ---------- sign-in tokens (verified with KMS) ----------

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
    except Exception:
        return None
    if not ok:
        return None
    claims = json.loads(unb64(payload))
    return claims if claims.get("exp", 0) > time.time() else None


# ---------- database ----------

def get_connection():
    return pg8000.native.Connection(
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ.get("DB_HOST", "postgres"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )


def fmt_shift(status, start_time):
    if status == "WORKING":
        return f"{start_time.hour}:{start_time.minute:02d}"
    return STATUS_LABELS.get(status, status)


def get_schedule(conn, eid):
    rows = conn.run("SELECT name, notify_opt_in FROM employees WHERE employee_id = :eid", eid=eid)
    if not rows:
        return respond(404, {"error": f"No employee record for '{eid}'"})
    name, opt_in = rows[0]
    shifts = conn.run(
        """
        SELECT shift_date, status, start_time
        FROM shifts
        WHERE employee_id = :eid AND shift_date >= CURRENT_DATE
        ORDER BY shift_date
        """,
        eid=eid,
    )
    return respond(200, {
        "employee_id": eid,
        "name": name,
        "notify_opt_in": opt_in,
        "shifts": [
            {"date": d.isoformat(), "day": f"{d:%a %b} {d.day}", "shift": fmt_shift(s, t)}
            for d, s, t in shifts
        ],
    })


def set_notifications(conn, eid, event):
    try:
        body = json.loads(get_body_text(event) or "{}")
    except (ValueError, UnicodeDecodeError):
        return respond(400, {"error": "Send JSON: {\"notify_opt_in\": true or false}"})
    opt = body.get("notify_opt_in")
    if not isinstance(opt, bool):
        return respond(400, {"error": "notify_opt_in must be true or false"})
    conn.run("UPDATE employees SET notify_opt_in = :opt WHERE employee_id = :eid", opt=opt, eid=eid)
    if conn.row_count == 0:
        return respond(404, {"error": f"No employee record for '{eid}'"})
    return respond(200, {"employee_id": eid, "notify_opt_in": opt})


def lambda_handler(event, context):
    claims = read_token(event)
    if claims is None:
        return respond(401, {"error": "Sign in again"})
    eid = claims["sub"]                       

    route = event.get("resource") or event.get("path") or ""
    method = event.get("httpMethod", "")
    conn = get_connection()
    try:
        if method == "GET" and route.endswith("/me/schedule"):
            return get_schedule(conn, eid)
        if method == "PUT" and route.endswith("/me/notifications"):
            return set_notifications(conn, eid, event)
        return respond(404, {"error": f"No route for {method} {route}"})
    finally:
        conn.close()
