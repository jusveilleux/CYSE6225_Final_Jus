"""End-to-end tests for the shift change notifier, run against the live system.

Start everything first (docker compose up -d, then terraform apply), then run
from the project folder, either way:

    python test_system.py

It finds the API and website addresses with `terraform output`. To point it
somewhere else, set API_BASE_URL and WEBSITE_URL before running. Uses only the
standard library, so there is nothing to install.

Each test class sets up the data it needs, so the classes can run in any order.
The upload tests send real (LocalStack) emails and leave the database holding
schedule_data.xlsx; emp2's notification setting is put back afterwards.

If a test fails, the Lambda's own error is in:
    docker compose logs --tail 80 localstack
"""
import base64
import json
import os
import subprocess
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LOCALSTACK = "http://localhost:4566"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ADMIN = ("admin", os.environ.get("ADMIN_PASSWORD", "adminpass"))
EMPLOYEE = ("emp2", os.environ.get("EMPLOYEE_PASSWORD", "empass"))
EMPLOYEE_EMAIL = "dogh.jane@email.com"
ROSTER_FILE = os.path.join(HERE, "schedule_data.xlsx")
CHANGED_FILE = os.path.join(HERE, "schedule_data_1.xlsx")
SERVICES = ("lambda", "apigateway", "kms", "secretsmanager", "ses", "s3")

API = ""   
SITE = ""



def terraform_output(name):
    try:
        out = subprocess.run(["terraform", "output", "-raw", name], cwd=os.path.join(HERE, "terraform"),
                             capture_output=True, text=True, timeout=60, shell=(os.name == "nt"))
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def request(method, url, body=None, token=None, content_type="application/json"):
    """Send a request; return (status, parsed JSON or text, headers). Status 0 means no connection."""
    headers = {}
    if body is not None:
        headers["Content-Type"] = content_type
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            status, raw, hdrs = resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        status, raw, hdrs = e.code, e.read(), e.headers
    except (urllib.error.URLError, OSError) as e:      # nothing listening, timeout, etc.
        return 0, str(getattr(e, "reason", e)), {}
    text = raw.decode("utf-8", errors="replace")
    try:
        return status, json.loads(text), hdrs
    except ValueError:
        return status, text, hdrs


def login(username, password):
    return request("POST", API + "/login", {"username": username, "password": password})


def sign_in(username, password):
    """Return a token, or raise so the whole test class reports why it couldn't start."""
    status, data, _ = login(username, password)
    if status != 200 or not isinstance(data, dict) or "token" not in data:
        raise AssertionError(f"could not sign in as {username}: status {status}, {data}")
    return data["token"]


def upload(kind, path, token):
    with open(path, "rb") as f:
        return request("POST", API + "/" + kind, f.read(), token, XLSX_TYPE)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def claims_of(token):
    payload = token.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def emails_to(address, since):
    """LocalStack SES messages sent to `address` at or after `since` (UTC 'YYYY-MM-DDTHH:MM:SS')."""
    status, data, _ = request("GET", LOCALSTACK + "/_aws/ses")
    if status != 200 or not isinstance(data, dict):
        return []
    return [m for m in data.get("messages", [])
            if address in (m.get("Destination") or {}).get("ToAddresses", [])
            and str(m.get("Timestamp", "")) >= since]


def setUpModule():
    global API, SITE
    API = (os.environ.get("API_BASE_URL") or terraform_output("api_base_url")).rstrip("/")
    SITE = os.environ.get("WEBSITE_URL") or terraform_output("website_url")
    if not API:
        raise RuntimeError("No API address. Run `terraform apply` first, or set API_BASE_URL.")
    status, data, _ = request("GET", LOCALSTACK + "/_localstack/health")
    if status != 200:
        raise RuntimeError(f"LocalStack isn't answering ({data}). Run `docker compose up -d`, "
                           "wait 20 seconds, and try again.")
    for path in (ROSTER_FILE, CHANGED_FILE):
        if not os.path.exists(path):
            raise RuntimeError(f"{os.path.basename(path)} must be next to test_system.py.")
    print(f"\nAPI:     {API}\nWebsite: {SITE or '(not found; website tests will be skipped)'}\n")



class InfrastructureTests(unittest.TestCase):
    def test_services_available(self):
        """LocalStack has every service the system uses"""
        status, data, _ = request("GET", LOCALSTACK + "/_localstack/health")
        services = data.get("services", {}) if isinstance(data, dict) else {}
        for svc in SERVICES:
            with self.subTest(service=svc):
                self.assertIn(services.get(svc), ("available", "running"), f"{svc} is {services.get(svc)}")


class SignInTests(unittest.TestCase):
    def test_admin_signs_in(self):
        """admin signs in and gets a token in the admins group"""
        status, data, _ = login(*ADMIN)
        self.assertEqual(status, 200, data)
        self.assertIn("admins", claims_of(data["token"]).get("groups", []))

    def test_employee_signs_in(self):
        """an employee signs in and gets a token in the employees group"""
        status, data, _ = login(*EMPLOYEE)
        self.assertEqual(status, 200, data)
        self.assertEqual(claims_of(data["token"]).get("sub"), EMPLOYEE[0])

    def test_wrong_password_is_refused(self):
        """a wrong password is refused (401)"""
        status, data, _ = login(ADMIN[0], "wrong-password")
        self.assertEqual(status, 401, data)

    def test_unknown_user_is_refused(self):
        """an unknown user is refused (401)"""
        status, data, _ = login("nobody", EMPLOYEE[1])
        self.assertEqual(status, 401, data)

    def test_failures_look_the_same(self):
        """wrong password and unknown user give the same message"""
        _, wrong_password, _ = login(ADMIN[0], "wrong-password")
        _, unknown_user, _ = login("nobody", EMPLOYEE[1])
        self.assertEqual(wrong_password, unknown_user)


class UploadAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = sign_in(*ADMIN)
        cls.jane = sign_in(*EMPLOYEE)

    def test_no_token_is_refused(self):
        """an upload with no token is refused (401)"""
        status, _, _ = upload("employees", ROSTER_FILE, None)
        self.assertEqual(status, 401)

    def test_employee_token_is_refused(self):
        """an upload with an employee's token is refused (403)"""
        status, _, _ = upload("employees", ROSTER_FILE, self.jane)
        self.assertEqual(status, 403)

    def test_forged_admin_token_is_refused(self):
        """a token edited to claim admin is refused (401)"""
        claims = claims_of(self.jane)
        claims["groups"] = ["admins"]
        forged = b64url(json.dumps(claims).encode()) + "." + self.jane.split(".")[1]
        status, _, _ = upload("employees", ROSTER_FILE, forged)
        self.assertEqual(status, 401)

    def test_garbage_token_is_refused(self):
        """a garbage token is refused (401)"""
        status, _, _ = upload("schedules", ROSTER_FILE, "not-a-token")
        self.assertEqual(status, 401)

    def test_non_xlsx_is_refused(self):
        """a file that isn't .xlsx is refused (400)"""
        status, data, _ = request("POST", API + "/employees", b"hello", self.admin, XLSX_TYPE)
        self.assertEqual(status, 400, data)

    def test_admin_uploads_roster(self):
        """admin uploads the roster"""
        status, data, _ = upload("employees", ROSTER_FILE, self.admin)
        self.assertEqual(status, 200, data)
        self.assertGreater(data.get("upserted", 0), 0, data)


class PortalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = sign_in(*ADMIN)
        cls.jane = sign_in(*EMPLOYEE)
        status, data, _ = upload("employees", ROSTER_FILE, cls.admin)   # make sure emp2 exists
        if status != 200:
            raise AssertionError(f"roster upload failed: {status}, {data}")

    def test_reads_own_schedule(self):
        """an employee reads their own schedule"""
        status, data, _ = request("GET", API + "/me/schedule", token=self.jane)
        self.assertEqual(status, 200, data)
        self.assertEqual(data.get("employee_id"), EMPLOYEE[0])
        self.assertIsInstance(data.get("shifts"), list)

    def test_id_in_url_is_ignored(self):
        """?id=emp4 is ignored: the ID comes from the token (no IDOR)"""
        status, data, _ = request("GET", API + "/me/schedule?id=emp4", token=self.jane)
        self.assertEqual(status, 200, data)
        self.assertEqual(data.get("employee_id"), EMPLOYEE[0])

    def test_no_token_is_refused(self):
        """reading a schedule with no token is refused (401)"""
        status, _, _ = request("GET", API + "/me/schedule")
        self.assertEqual(status, 401)

    def test_non_boolean_setting_is_refused(self):
        """a notification setting that isn't true/false is refused (400)"""
        status, _, _ = request("PUT", API + "/me/notifications", {"notify_opt_in": "yes"}, self.jane)
        self.assertEqual(status, 400)


class ScheduleEmailTests(unittest.TestCase):
    """Uploads, change detection, emails and opt-out. Restores emp2's setting afterwards."""

    @classmethod
    def setUpClass(cls):
        cls.admin = sign_in(*ADMIN)
        cls.jane = sign_in(*EMPLOYEE)
        status, data, _ = upload("employees", ROSTER_FILE, cls.admin)
        if status != 200:
            raise AssertionError(f"roster upload failed: {status}, {data}")
        _, me, _ = request("GET", API + "/me/schedule", token=cls.jane)
        cls.original_opt_in = bool(me.get("notify_opt_in", True)) if isinstance(me, dict) else True

    @classmethod
    def tearDownClass(cls):
        request("PUT", API + "/me/notifications", {"notify_opt_in": cls.original_opt_in}, cls.jane)

    def set_opt_in(self, value):
        status, data, _ = request("PUT", API + "/me/notifications", {"notify_opt_in": value}, self.jane)
        self.assertEqual(status, 200, data)

    def test_change_detection_and_email(self):
        """unchanged uploads email nobody; a changed schedule emails opted-in employees"""
        self.set_opt_in(True)

        with self.subTest("upload schedule_data.xlsx"):
            status, data, _ = upload("schedules", ROSTER_FILE, self.admin)
            self.assertEqual(status, 200, data)
            self.assertEqual(data.get("problems"), [], "unreadable cells")

        with self.subTest("re-upload the same file"):
            status, data, _ = upload("schedules", ROSTER_FILE, self.admin)
            self.assertEqual((data.get("new"), data.get("changed")), (0, 0), data)
            self.assertEqual(data.get("emailed"), [], data)

        since = utc_now()
        with self.subTest("upload schedule_data_1.xlsx"):
            status, data, _ = upload("schedules", CHANGED_FILE, self.admin)
            self.assertEqual(status, 200, data)
            self.assertGreater(data.get("changed", 0), 0, data)
            self.assertIn(EMPLOYEE[0], data.get("emailed", []), data)

        with self.subTest("the email is in the SES inbox"):
            time.sleep(1)
            mail = emails_to(EMPLOYEE_EMAIL, since)
            self.assertTrue(mail, f"no email to {EMPLOYEE_EMAIL} in /_aws/ses")
            self.assertIn("Changed shifts", (mail[-1].get("Body") or {}).get("text_part") or "")

    def test_opt_out(self):
        """an opted-out employee isn't emailed, and a roster upload doesn't opt them back in"""
        self.set_opt_in(False)
        upload("schedules", ROSTER_FILE, self.admin)          # start from a known state

        with self.subTest("changes are saved, but emp2 isn't emailed"):
            status, data, _ = upload("schedules", CHANGED_FILE, self.admin)
            self.assertEqual(status, 200, data)
            self.assertGreater(data.get("changed", 0), 0, data)
            self.assertNotIn(EMPLOYEE[0], data.get("emailed", []), data)

        with self.subTest("a roster re-upload keeps the employee's choice"):
            upload("employees", ROSTER_FILE, self.admin)      # the roster still says "Yes" for emp2
            _, me, _ = request("GET", API + "/me/schedule", token=self.jane)
            self.assertIs(me.get("notify_opt_in"), False, me)

        upload("schedules", ROSTER_FILE, self.admin)          # leave schedule_data.xlsx in place


class BrowserTests(unittest.TestCase):
    def test_cors_preflight(self):
        """the CORS preflight for /login allows the browser"""
        status, _, headers = request("OPTIONS", API + "/login")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")

    def test_website_is_served(self):
        """the website is served with the API address filled in"""
        if not SITE:
            self.skipTest("no website address")
        status, page, _ = request("GET", SITE)
        self.assertEqual(status, 200)
        self.assertIn("Shift change notifier", str(page))
        self.assertIn(API, str(page), "the API URL wasn't filled into the page")

    def test_inbox_is_served(self):
        """the SES inbox page is served"""
        if not SITE:
            self.skipTest("no website address")
        status, page, _ = request("GET", SITE.rsplit("/", 1)[0] + "/inbox.html")
        self.assertEqual(status, 200)
        self.assertIn("SES inbox", str(page))


if __name__ == "__main__":
    unittest.main(verbosity=2)
