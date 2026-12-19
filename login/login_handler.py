"""Login Lambda: checks a username and password, and returns a token signed by KMS.

POST /login  {"username": "...", "password": "..."}
  200 {"token": "...", "username": "...", "groups": [...], "expires_in": 3600}
  401 {"error": "Incorrect username or password"}

Uses only boto3 and the standard library, so nothing needs to be pip-installed here.
"""
import base64
import hashlib
import hmac
import json
import os
import time

import boto3

kms = boto3.client("kms")
secrets = boto3.client("secretsmanager")
TOKEN_ALG = "RSASSA_PKCS1_V1_5_SHA_256"


def respond(status, payload):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(payload),
    }


def get_body_text(event):
    # The API treats every body as binary (binary_media_types = ["*/*"]),
    # so JSON can arrive base64-encoded too.
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body).decode("utf-8")
    return body


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def load_users():
    secret = secrets.get_secret_value(SecretId=os.environ["USERS_SECRET"])
    return json.loads(secret["SecretString"])


def check_password(users, username, password):
    user = users.get(username)
    if not user:
        return None
    attempt = hashlib.sha256((user["salt"] + password).encode()).hexdigest()
    return user if hmac.compare_digest(attempt, user["hash"]) else None


def make_token(username, groups, minutes):
    payload = b64(json.dumps({
        "sub": username,
        "groups": groups,
        "exp": int(time.time()) + minutes * 60,
    }).encode())
    sig = kms.sign(KeyId=os.environ["TOKEN_KEY_ID"], Message=payload.encode(),
                   MessageType="RAW", SigningAlgorithm=TOKEN_ALG)["Signature"]
    return f"{payload}.{b64(sig)}"


def lambda_handler(event, context):
    try:
        body = json.loads(get_body_text(event) or "{}")
    except (ValueError, UnicodeDecodeError):
        return respond(400, {"error": "Send JSON: {\"username\": ..., \"password\": ...}"})

    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    if not username or not password:
        return respond(400, {"error": "Username and password are required"})

    user = check_password(load_users(), username, password)
    if not user:
        # Same message for an unknown user and a wrong password
        return respond(401, {"error": "Incorrect username or password"})

    minutes = int(os.environ.get("TOKEN_MINUTES", "60"))
    return respond(200, {
        "token": make_token(username, user["groups"], minutes),
        "username": username,
        "groups": user["groups"],
        "expires_in": minutes * 60,
    })
