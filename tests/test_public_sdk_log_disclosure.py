"""Credential disclosure through the Lazada SDK public log.

These tests fail while a token-request URL in the app public directory still
carries credential query parameters, and while SDK error logging records that
URL. They pass once that file is gone from the public directory and error lines
record only the API path and status.
"""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest
from werkzeug.middleware.shared_data import SharedDataMiddleware
from werkzeug.test import Client

REPO = Path(__file__).resolve().parents[1]
APP_PACKAGE = REPO / "lazada_erpnext_connector"
PUBLIC_DIR = APP_PACKAGE / "public"
SDK_MODULES = {
    "public_lazop_base": PUBLIC_DIR / "lazop" / "base.py",
    "lazada_utils": APP_PACKAGE / "utils" / "lazada_utils.py",
}

# Obvious placeholders. The tests never embed a real credential.
APP_KEY = "placeholder-app-key"
APP_SECRET = "placeholder-app-secret"
AUTH_CODE = "placeholder-auth-code"
ACCESS_TOKEN = "placeholder-access-token"
REFRESH_TOKEN = "placeholder-refresh-token"
AUTH_SERVER = "https://auth.lazada.com/rest"
TOKEN_CREATE = "/auth/token/create"
TOKEN_REFRESH = "/auth/token/refresh"

# Query keys the token URL carries. Names only; values are never stored here.
SENSITIVE_QUERY_KEYS = ("app_key", "code", "access_token", "refresh_token", "sign")
MARKERS = (
    ("application key", APP_KEY),
    ("application secret", APP_SECRET),
    ("authorization code", AUTH_CODE),
    ("access token", ACCESS_TOKEN),
    ("refresh token", REFRESH_TOKEN),
)


def sensitive_query_keys(text):
    """Return sensitive query-parameter names that have a value in any URL."""
    found = set()
    for chunk in text.split("http"):
        if "://" not in chunk:
            continue
        url = "http" + chunk
        query_at = url.find("?")
        if query_at < 0:
            continue
        query = url[query_at + 1 :]
        # The SDK log delimiter is not whitespace, so stop there too.
        for stopper in (" ", "\n", "\r", "\t", "^_^"):
            stop = query.find(stopper)
            if stop >= 0:
                query = query[:stop]
        for part in query.split("&"):
            if "=" not in part:
                continue
            key, _value = part.split("=", 1)
            if key in SENSITIVE_QUERY_KEYS:
                found.add(key)
    return found


def leaked_marker_names(text):
    return [name for name, value in MARKERS if value and value in text]


def assert_no_credential_disclosure(text, where):
    keys = sorted(sensitive_query_keys(text))
    names = leaked_marker_names(text)
    problems = []
    if keys:
        problems.append("query keys " + ", ".join(keys))
    if names:
        problems.append("values for " + ", ".join(names))
    assert not problems, where + " discloses " + "; ".join(problems)


def assert_log_records_path_and_status_only(log_text, api_path, status):
    assert_no_credential_disclosure(log_text, "SDK error log")
    assert api_path in log_text, "SDK error log omitted the API path"
    assert status in log_text, "SDK error log omitted the status"


def _install_frappe_stub():
    if "frappe" in sys.modules:
        return
    frappe = types.ModuleType("frappe")
    frappe.utils = types.ModuleType("frappe.utils")
    frappe.utils.now = lambda: ""
    frappe.utils.getdate = lambda value: value
    frappe.utils.add_days = lambda *args, **kwargs: None
    frappe.enqueue = lambda *args, **kwargs: None
    frappe.model = types.ModuleType("frappe.model")
    frappe.model.document = types.ModuleType("frappe.model.document")

    class Document(object):
        pass

    frappe.model.document.Document = Document
    sys.modules["frappe"] = frappe
    sys.modules["frappe.utils"] = frappe.utils
    sys.modules["frappe.model"] = frappe.model
    sys.modules["frappe.model.document"] = frappe.model.document


def load_sdk(module_key, home):
    """Import one SDK copy with its log directory forced under ``home``."""
    os.environ["HOME"] = str(home)
    if module_key == "lazada_utils":
        _install_frappe_stub()
    module_name = "lazop_under_test_" + module_key + "_" + str(os.getpid())
    # A previous case in this process may have used the same name.
    sys.modules.pop(module_name, None)
    spec = importlib.util.spec_from_file_location(module_name, SDK_MODULES[module_key])
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def close_sdk(module):
    for handler in list(module.logger.handlers):
        handler.flush()
        handler.close()
        module.logger.removeHandler(handler)


def read_sdk_logs(home):
    log_dir = Path(home) / "logs"
    if not log_dir.is_dir():
        return ""
    parts = []
    for path in sorted(log_dir.iterdir()):
        if path.is_file():
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)


class _JsonResponse(object):
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def patch_transport(module, payload=None, exc=None):
    def fake(*args, **kwargs):
        if exc is not None:
            raise exc
        return _JsonResponse(payload)

    module.requests.post = fake
    module.requests.get = fake


def execute_logged_request(module, api_path, api_params, access_token, log_level, payload, exc, http_method):
    patch_transport(module, payload=payload, exc=exc)
    client = module.LazopClient(AUTH_SERVER, APP_KEY, APP_SECRET)
    client.log_level = log_level
    request = module.LazopRequest(api_path, http_method)
    for key, value in api_params.items():
        request.add_api_param(key, value)
    if exc is not None:
        with pytest.raises(type(exc)):
            client.execute(request, access_token)
    else:
        client.execute(request, access_token)


def link_app_public_dir(sites_path):
    """Symlink this app's public directory the way Frappe v12.14.0 does.

    frappe/build.py make_asset_dirs (v12.14.0) links
    ``<app package>/public`` to ``sites/assets/<app name>`` unless ``--make-copy``
    is passed. ``bench build`` leaves that flag off
    (frappe/commands/utils.py build).
    """
    assets_path = sites_path / "assets"
    assets_path.mkdir(parents=True)
    source = (APP_PACKAGE / "public").resolve()
    target = assets_path / "lazada_erpnext_connector"
    os.symlink(str(source), str(target))
    return target


def wsgi_body(app_iter):
    try:
        return b"".join(app_iter)
    finally:
        close = getattr(app_iter, "close", None)
        if close is not None:
            close()


def iter_public_files():
    for path in PUBLIC_DIR.rglob("*"):
        if path.is_file():
            yield path


def test_public_tree_has_no_token_request_credentials():
    """The git tree under public/ is readable from the public repository."""
    assert PUBLIC_DIR.is_dir()
    for path in iter_public_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        assert_no_credential_disclosure(text, str(path.relative_to(REPO)))


def test_unauthenticated_asset_request_does_not_return_credentials(tmp_path):
    """Dev server path: SharedDataMiddleware serves /assets with no login.

    frappe/app.py serve (v12.14.0) wraps the app in Werkzeug 0.16.1
    SharedDataMiddleware mapping /assets to sites/assets. That middleware
    returns the file itself when the path exists and does not call the
    application, so Frappe's login check never runs. is_allowed allows the file.
    """
    sites_path = tmp_path / "sites"
    link_app_public_dir(sites_path)

    def application(environ, start_response):
        start_response("404 NOT FOUND", [("Content-Type", "text/plain")])
        return [b"not-a-static-asset"]

    wrapped = SharedDataMiddleware(
        application, {str("/assets"): str(sites_path / "assets")}
    )
    client = Client(wrapped, response_wrapper=None, use_cookies=False)

    for path in iter_public_files():
        relative = path.relative_to(PUBLIC_DIR).as_posix()
        uri = "/assets/lazada_erpnext_connector/" + relative
        app_iter, status, headers = client.get(uri)
        body = wsgi_body(app_iter).decode("utf-8", "replace")
        assert_no_credential_disclosure(body, uri + " (" + status + ")")
        # A static hit must not depend on an authenticated application.
        if status.startswith("200"):
            header_map = {key.lower(): value for key, value in headers}
            assert "set-cookie" not in header_map


def test_production_asset_root_does_not_expose_credentials(tmp_path):
    """Production path from bench v5.2.1 nginx.conf.

    The server block sets ``root`` to the sites path and ``location /assets``
    is ``try_files $uri =404`` with no auth directive. The file is
    sites_path + uri, which follows the public-directory symlink.
    """
    sites_path = tmp_path / "sites"
    link_app_public_dir(sites_path)

    for path in iter_public_files():
        relative = path.relative_to(PUBLIC_DIR).as_posix()
        uri = "/assets/lazada_erpnext_connector/" + relative
        candidate = sites_path / uri.lstrip("/")
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        assert_no_credential_disclosure(text, uri)


@pytest.mark.parametrize("module_key", sorted(SDK_MODULES))
def test_rejected_token_create_log_omits_credentials(module_key, tmp_path):
    """Product path: Authentication.get_access_token builds this request."""
    module = load_sdk(module_key, tmp_path)
    try:
        execute_logged_request(
            module,
            TOKEN_CREATE,
            {"code": AUTH_CODE},
            access_token=None,
            log_level=module.P_LOG_LEVEL_ERROR,
            payload={
                "code": "InvalidCode",
                "type": "ISV",
                "message": "Invalid authorization code",
                "request_id": "placeholder-request-id",
            },
            exc=None,
            http_method="POST",
        )
        assert_log_records_path_and_status_only(
            read_sdk_logs(tmp_path), TOKEN_CREATE, "InvalidCode"
        )
    finally:
        close_sdk(module)


@pytest.mark.parametrize("module_key", sorted(SDK_MODULES))
def test_rejected_token_refresh_log_omits_credentials(module_key, tmp_path):
    """Product path: Authentication.get_refresh_token builds this request."""
    module = load_sdk(module_key, tmp_path)
    try:
        execute_logged_request(
            module,
            TOKEN_REFRESH,
            {"refresh_token": REFRESH_TOKEN},
            access_token=None,
            log_level=module.P_LOG_LEVEL_ERROR,
            payload={
                "code": "InvalidToken",
                "type": "ISV",
                "message": "Invalid refresh token",
                "request_id": "placeholder-request-id",
            },
            exc=None,
            http_method="POST",
        )
        assert_log_records_path_and_status_only(
            read_sdk_logs(tmp_path), TOKEN_REFRESH, "InvalidToken"
        )
    finally:
        close_sdk(module)


@pytest.mark.parametrize("module_key", sorted(SDK_MODULES))
def test_http_error_log_omits_credentials(module_key, tmp_path):
    module = load_sdk(module_key, tmp_path)
    try:
        execute_logged_request(
            module,
            TOKEN_CREATE,
            {"code": AUTH_CODE},
            access_token=ACCESS_TOKEN,
            log_level=module.P_LOG_LEVEL_ERROR,
            payload=None,
            exc=ConnectionError("placeholder network failure"),
            http_method="GET",
        )
        assert_log_records_path_and_status_only(
            read_sdk_logs(tmp_path), TOKEN_CREATE, "HTTP_ERROR"
        )
    finally:
        close_sdk(module)


@pytest.mark.parametrize("module_key", sorted(SDK_MODULES))
def test_debug_success_log_omits_credentials(module_key, tmp_path):
    module = load_sdk(module_key, tmp_path)
    try:
        execute_logged_request(
            module,
            TOKEN_CREATE,
            {"code": AUTH_CODE},
            access_token=ACCESS_TOKEN,
            log_level=module.P_LOG_LEVEL_DEBUG,
            payload={
                "code": "0",
                "type": "null",
                "message": "",
                "request_id": "placeholder-request-id",
            },
            exc=None,
            http_method="POST",
        )
        # Success logging is optional. A line that is written may contain only
        # the API path, never the token-request query.
        assert_no_credential_disclosure(read_sdk_logs(tmp_path), "SDK debug log")
    finally:
        close_sdk(module)
