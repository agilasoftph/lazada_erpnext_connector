"""OAuth account-linking tests for Lazada authorization.

These tests fail while the vulnerability is present. They pass once an
authorization code is exchanged only after a dedicated callback checks a
server-stored state and the signed-in user may write Lazada Settings, and
once a code planted in the settings document cannot replace the company tokens.

Contract the product code must grow:

- begin_lazada_authorization() stores a new random state and returns the
  Lazada authorize URL that includes that exact state, the company app key,
  and the configured callback URL.
- accept_lazada_callback(code, state, roles) returns True only when roles
  includes System Manager and state is the unused value from
  begin_lazada_authorization. It binds that code, not whatever is later
  written to the code field. Any other call returns False and binds nothing.
- LazadaSettings.get_access_token exchanges only the bound code, once.
  The hourly order sync, the daily token refresh, stock submission, and
  delivery-note submission and validation keep using the company tokens
  when the callback did not bind the code that Get Access Token would send.
"""

from __future__ import unicode_literals

import importlib
import os
import subprocess
import sys
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

COMPANY_APP_KEY = "placeholder-company-app-key"
COMPANY_APP_SECRET = "placeholder-company-app-secret"
COMPANY_ACCESS = "placeholder-company-access-token"
COMPANY_REFRESH = "placeholder-company-refresh-token"
COMPANY_CODE = "placeholder-company-authorization-code"
ATTACKER_CODE = "placeholder-attacker-authorization-code"
ATTACKER_ACCESS = "placeholder-attacker-shop-access-token"
ATTACKER_REFRESH = "placeholder-attacker-shop-refresh-token"
CALLBACK = "https://erp.example.test/desk"
API_URL = "https://api.example.test/rest"

TOKEN_FOR_CODE = {
    ATTACKER_CODE: (ATTACKER_ACCESS, ATTACKER_REFRESH),
    COMPANY_CODE: (
        "placeholder-newly-issued-company-access-token",
        "placeholder-newly-issued-company-refresh-token",
    ),
}


class SettingsStore(object):
    def __init__(self):
        self.singles = {}
        self.calls = []
        self.inserts = []
        self.reset()

    def reset(self):
        self.singles = {
            "Lazada Settings": {
                "api_key": COMPANY_APP_KEY,
                "api_secret": COMPANY_APP_SECRET,
                "url": API_URL,
                "callback_url": CALLBACK,
                "code": "",
                "access_token": COMPANY_ACCESS,
                "refresh_token": COMPANY_REFRESH,
                "order_last_sync": None,
            },
            "Lazada Defaults": {
                "customer": "Lazada Customer",
                "default_warehouse": "Stores - C",
            },
            "Global Defaults": {"default_company": "Company"},
        }
        self.calls = []
        self.inserts = []

    def get_value(self, doctype, name, fieldname=None, *args, **kwargs):
        if isinstance(name, dict) and fieldname is not None:
            row = self.singles.get(doctype, {})
            return row.get(fieldname)
        row = self.singles.get(doctype, {})
        if isinstance(fieldname, str):
            return row.get(fieldname)
        if fieldname is None:
            return None
        return None

    def set_value(self, doctype, name, fieldname, value=None):
        self.singles.setdefault(doctype, {})[fieldname] = value
        return value

    def exists(self, *args, **kwargs):
        return None

    def get_single(self, doctype):
        store = self

        class Single(object):
            def get_password(self, fieldname):
                return store.singles[doctype][fieldname]

        return Single()


STORE = SettingsStore()


def install_frappe_stub():
    frappe = types.ModuleType("frappe")

    def whitelist(*args, **kwargs):
        def decorator(fn):
            return fn

        return decorator

    frappe.whitelist = whitelist
    frappe.db = STORE
    frappe.get_single = STORE.get_single
    frappe.get_value = STORE.get_value
    frappe.msgprint = lambda *args, **kwargs: None

    def throw(*args, **kwargs):
        message = args[0] if args else "throw"
        raise RuntimeError(message)

    frappe.throw = throw
    frappe.enqueue = lambda *args, **kwargs: None

    class Inserted(object):
        def __init__(self, data):
            self.data = data
            self.name = "INSERTED"

        def insert(self, *args, **kwargs):
            STORE.inserts.append(self.data)
            return self

    frappe.get_doc = lambda data=None, *args, **kwargs: Inserted(data)

    model = types.ModuleType("frappe.model")
    document = types.ModuleType("frappe.model.document")

    class Document(object):
        def __init__(self, *args, **kwargs):
            pass

    document.Document = Document
    model.document = document

    utils = types.ModuleType("frappe.utils")
    utils.now = lambda: "2020-01-01 00:00:00"
    utils.getdate = lambda value: value
    utils.add_days = lambda value, days: value

    sys.modules["frappe"] = frappe
    sys.modules["frappe.model"] = model
    sys.modules["frappe.model.document"] = document
    sys.modules["frappe.utils"] = utils


install_frappe_stub()

import lazada_erpnext_connector.utils.lazada_utils as lazop  # noqa: E402


class Response(object):
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def json(self):
        return self._payload


def route_http(method, url, params):
    STORE.calls.append({"method": method, "url": url, "params": dict(params or {})})
    params = params or {}
    if url.endswith("/auth/token/create"):
        code = params.get("code")
        access, refresh = TOKEN_FOR_CODE.get(
            code, ("placeholder-unknown-access-token", "placeholder-unknown-refresh-token")
        )
        return Response(
            {"code": "0", "access_token": access, "refresh_token": refresh, "request_id": "1"}
        )
    if url.endswith("/auth/token/refresh"):
        refresh = params.get("refresh_token")
        if refresh == ATTACKER_REFRESH:
            access, new_refresh = ATTACKER_ACCESS, ATTACKER_REFRESH
        else:
            access, new_refresh = COMPANY_ACCESS, COMPANY_REFRESH
        return Response(
            {"code": "0", "access_token": access, "refresh_token": new_refresh, "request_id": "1"}
        )
    if url.endswith("/orders/get"):
        token = params.get("access_token")
        if token == ATTACKER_ACCESS:
            orders = [
                {
                    "order_id": 999001,
                    "order_number": "ATK-ORDER-1",
                    "created_at": "2020-01-02 03:04:05 +0800",
                    "address_billing": {"first_name": "Attacker"},
                }
            ]
        else:
            orders = []
        return Response({"code": "0", "data": {"orders": orders}, "request_id": "1"})
    if url.endswith("/orders/items/get"):
        token = params.get("access_token")
        if token == ATTACKER_ACCESS:
            data = [
                {
                    "order_id": 999001,
                    "order_items": [
                        {
                            "sku": "ATK-SKU",
                            "name": "Attacker item",
                            "item_price": "10",
                            "order_item_id": 1,
                        }
                    ],
                }
            ]
        else:
            data = []
        return Response({"code": "0", "data": data, "request_id": "1"})
    if url.endswith("/order/get") or url.endswith("/order/rts") or url.endswith(
        "/product/price_quantity/update"
    ):
        return Response({"code": "0", "data": {"statuses": ["pending"]}, "message": "", "request_id": "1"})
    return Response({"code": "0", "data": {}, "request_id": "1"})


def fake_post(url, data=None, files=None, timeout=None):
    return route_http("POST", url, data)


def fake_get(url, params=None, timeout=None):
    return route_http("GET", url, params)


lazop.requests.post = fake_post
lazop.requests.get = fake_get


def settings_module():
    name = "lazada_erpnext_connector.lazada_erpnext_connector.doctype.lazada_settings.lazada_settings"
    if name in sys.modules:
        return importlib.reload(sys.modules[name])
    return importlib.import_module(name)


def reload_token_user(module_name):
    if module_name in sys.modules:
        return importlib.reload(sys.modules[module_name])
    return importlib.import_module(module_name)


class OauthAccountLinkingTests(unittest.TestCase):
    def setUp(self):
        STORE.reset()
        STORE.calls[:] = []
        # requests on the lazop module must stay patched across reloads of settings.
        lazop.requests.post = fake_post
        lazop.requests.get = fake_get

    def test_desk_script_does_not_capture_query_code_and_authorize_url_has_server_state(self):
        script = os.path.join(os.path.dirname(__file__), "oauth_desk_behavior.mjs")
        completed = subprocess.run(
            ["node", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            completed.returncode,
            0,
            "desk OAuth script failed\nstdout:\n%s\nstderr:\n%s" % (completed.stdout, completed.stderr),
        )

    def test_planted_code_is_not_exchanged_with_the_company_secret(self):
        module = settings_module()
        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        # A state left over from the company's own authorize click must not
        # authorize a different code that was written into the settings field.
        STORE.set_value("Lazada Settings", None, "oauth_state", "placeholder-pending-state-value")
        module.LazadaSettings().get_access_token()

        self.assertEqual(STORE.get_value("Lazada Settings", None, "access_token"), COMPANY_ACCESS)
        self.assertEqual(STORE.get_value("Lazada Settings", None, "refresh_token"), COMPANY_REFRESH)
        exchanged = [
            call
            for call in STORE.calls
            if call["url"].endswith("/auth/token/create") and call["params"].get("code") == ATTACKER_CODE
        ]
        self.assertEqual(exchanged, [])

    def test_callback_rejects_missing_wrong_and_reused_state_and_unprivileged_roles(self):
        module = settings_module()
        begin = getattr(module, "begin_lazada_authorization", None)
        accept = getattr(module, "accept_lazada_callback", None)
        self.assertTrue(callable(begin), "begin_lazada_authorization is missing")
        self.assertTrue(callable(accept), "accept_lazada_callback is missing")

        first_url = begin()
        second_url = begin()
        first_state = _state_of(first_url)
        second_state = _state_of(second_url)
        self.assertNotEqual(first_state, second_state)
        self.assertIn(COMPANY_APP_KEY, first_url)
        self.assertIn(CALLBACK, first_url)

        self.assertFalse(accept(COMPANY_CODE, None, ["System Manager"]))
        self.assertFalse(accept(COMPANY_CODE, "not-the-stored-state", ["System Manager"]))
        self.assertFalse(accept(COMPANY_CODE, second_state, ["Sales User"]))
        self.assertFalse(accept(COMPANY_CODE, second_state, []))

        self.assertTrue(accept(COMPANY_CODE, second_state, ["System Manager"]))
        self.assertFalse(accept(ATTACKER_CODE, second_state, ["System Manager"]))

        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        module.LazadaSettings().get_access_token()
        created = [call for call in STORE.calls if call["url"].endswith("/auth/token/create")]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["params"].get("code"), COMPANY_CODE)
        self.assertEqual(created[0]["params"].get("app_key"), COMPANY_APP_KEY)
        self.assertEqual(
            STORE.get_value("Lazada Settings", None, "access_token"),
            TOKEN_FOR_CODE[COMPANY_CODE][0],
        )

        STORE.calls[:] = []
        module.LazadaSettings().get_access_token()
        created_again = [call for call in STORE.calls if call["url"].endswith("/auth/token/create")]
        self.assertEqual(created_again, [])
        self.assertNotEqual(STORE.get_value("Lazada Settings", None, "access_token"), ATTACKER_ACCESS)

    def test_hourly_order_sync_keeps_the_company_token(self):
        module = settings_module()
        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        module.LazadaSettings().get_access_token()
        STORE.calls[:] = []
        STORE.inserts[:] = []
        module.get_orders()

        order_calls = [call for call in STORE.calls if call["url"].endswith("/orders/get")]
        self.assertTrue(order_calls, "hourly get_orders did not request orders")
        self.assertEqual(order_calls[0]["params"].get("access_token"), COMPANY_ACCESS)
        sales_orders = [doc for doc in STORE.inserts if isinstance(doc, dict) and doc.get("doctype") == "Sales Order"]
        self.assertEqual(sales_orders, [])

    def test_daily_refresh_keeps_the_company_refresh_token(self):
        module = settings_module()
        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        module.LazadaSettings().get_access_token()
        STORE.calls[:] = []
        module.get_refresh()
        refresh_calls = [call for call in STORE.calls if call["url"].endswith("/auth/token/refresh")]
        self.assertTrue(refresh_calls, "daily get_refresh did not refresh")
        self.assertEqual(refresh_calls[0]["params"].get("refresh_token"), COMPANY_REFRESH)
        self.assertEqual(STORE.get_value("Lazada Settings", None, "access_token"), COMPANY_ACCESS)

    def test_stock_submission_keeps_the_company_token(self):
        module = settings_module()
        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        module.LazadaSettings().get_access_token()
        stock = reload_token_user("lazada_erpnext_connector.lazada_erpnext_connector.stock_entry")
        STORE.calls[:] = []
        STORE.singles["Bin"] = {"actual_qty": 4}

        class Item(object):
            item_code = "SKU-1"
            t_warehouse = "Stores - C"

        class Entry(object):
            update_on_lazada = 1
            items = [Item()]

        stock.submit(Entry(), "on_submit")
        updates = [call for call in STORE.calls if call["url"].endswith("/product/price_quantity/update")]
        self.assertTrue(updates, "stock submission did not call Lazada")
        self.assertEqual(updates[0]["params"].get("access_token"), COMPANY_ACCESS)

    def test_delivery_note_submit_and_validate_keep_the_company_token(self):
        module = settings_module()
        STORE.set_value("Lazada Settings", None, "code", ATTACKER_CODE)
        module.LazadaSettings().get_access_token()
        delivery = reload_token_user(
            "lazada_erpnext_connector.lazada_erpnext_connector.delivery_note"
        )
        STORE.calls[:] = []

        class Line(object):
            order_item_id = "1"

        class Note(object):
            items = [Line()]
            shipment_provider = "LEX"
            lazada_order_id = "100"

        delivery.validate(Note(), "validate")
        delivery.submit(Note(), "on_submit")
        self.assertTrue(any(call["url"].endswith("/order/get") for call in STORE.calls))
        self.assertTrue(any(call["url"].endswith("/order/rts") for call in STORE.calls))
        tokens = {call["params"].get("access_token") for call in STORE.calls}
        self.assertEqual(tokens, {COMPANY_ACCESS})


def _state_of(url):
    from urllib.parse import parse_qs, urlparse

    values = parse_qs(urlparse(url).query).get("state") or [None]
    return values[0]


if __name__ == "__main__":
    unittest.main()
