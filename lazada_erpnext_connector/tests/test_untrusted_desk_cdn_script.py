# -*- coding: utf-8 -*-
"""Desk pages must not run a substituted third-party script in the signed-in origin.

These tests fail while lazada.js is included on every desk page and inserts
<script src="//laz-g-cdn.alicdn.com/sj/securesdk/0.0.3/securesdk_lzd_v1.js">
with no integrity attribute. They pass when that script is not loaded on the
desk, or when a substituted response is refused.

Run from the repository root:

    pip install 'Jinja2==2.10.3' 'MarkupSafe==1.1.1' playwright
    python3 -m unittest lazada_erpnext_connector.tests.test_untrusted_desk_cdn_script

The desk HTML is rendered from the Frappe v12.14.0 template
(commit 95bf881a288d9d4b23de2f7ca66ed64cc938f73b), which is the Frappe release
current when this app was last changed. Jinja2 2.10.3 is the version pinned in
that release's requirements.txt. jQuery 2.2.4 is the file that template loads
before app_include_js.
"""
from __future__ import unicode_literals

import importlib
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jinja2 import DebugUndefined, FileSystemLoader
from jinja2.sandbox import SandboxedEnvironment
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "frappe_v12_14_0"
LAZADA_JS = PACKAGE_ROOT / "public" / "js" / "lazada.js"
JQUERY_JS = FIXTURE_ROOT / "public" / "js" / "lib" / "jquery" / "jquery.min.js"

# Placeholders only. Frappe stores the real session id in the sid cookie and
# copies the real CSRF token into the desk page. These tests never use a live secret.
CSRF_PLACEHOLDER = "csrf-placeholder"
SID_PLACEHOLDER = "sid-placeholder"

# Frappe v12.14.0 frappe/hooks.py lines 32-39. append_hook extends this list
# with every installed app, and desk.py passes the result to the template.
FRAPPE_APP_INCLUDE_JS = [
	"assets/js/libs.min.js",
	"assets/js/desk.min.js",
	"assets/js/list.min.js",
	"assets/js/form.min.js",
	"assets/js/control.min.js",
	"assets/js/report.min.js",
]
FRAPPE_APP_INCLUDE_CSS = [
	"assets/css/desk.min.css",
	"assets/css/list.min.css",
	"assets/css/form.min.css",
	"assets/css/report.min.css",
	"assets/css/module.min.css",
]
# Frappe v12.14.0 frappe/hooks.py lines 232-245. The desk template emits these
# as <audio> tags after the scripts. They are not scripts.
FRAPPE_SOUNDS = [
	{"name": "email", "src": "/assets/frappe/sounds/email.mp3", "volume": 0.1},
	{"name": "submit", "src": "/assets/frappe/sounds/submit.mp3", "volume": 0.1},
	{"name": "cancel", "src": "/assets/frappe/sounds/cancel.mp3", "volume": 0.1},
	{"name": "delete", "src": "/assets/frappe/sounds/delete.mp3", "volume": 0.05},
	{"name": "click", "src": "/assets/frappe/sounds/click.mp3", "volume": 0.05},
	{"name": "error", "src": "/assets/frappe/sounds/error.mp3", "volume": 0.1},
	{"name": "alert", "src": "/assets/frappe/sounds/alert.mp3", "volume": 0.2},
	{"name": "chat-message", "src": "/assets/frappe/sounds/chat-message.mp3", "volume": 0.1},
	{"name": "chat-notification", "src": "/assets/frappe/sounds/chat-notification.mp3", "volume": 0.1},
]

# Body a network or CDN attacker would return for the third-party script.
# It uses the desk page's frappe.csrf_token and same-origin cookies, which is
# the same shape frappe/public/js/frappe/request.js sends.
ATTACK_JS = """
fetch("/api/method/frappe.client.get_list", {
  method: "POST",
  credentials: "same-origin",
  headers: {
    "X-Frappe-CSRF-Token": (window.frappe && window.frappe.csrf_token) || "",
    "Accept": "application/json",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"
  },
  body: "doctype=Customer&limit_page_length=20"
}).catch(function () {});
""".strip()


def append_hook(target, key, value):
	"""Frappe v12.14.0 frappe/__init__.py lines 975-993, unchanged."""
	if isinstance(value, dict):
		target.setdefault(key, {})
		for inkey in value:
			append_hook(target[key], inkey, value[inkey])
	else:
		target.setdefault(key, [])
		if not isinstance(value, list):
			value = [value]
		target[key].extend(value)


class _FrappeHooks(object):
	app_include_js = FRAPPE_APP_INCLUDE_JS
	app_include_css = FRAPPE_APP_INCLUDE_CSS
	sounds = FRAPPE_SOUNDS


def merged_hooks():
	"""Same merge as frappe.get_hooks: frappe first, then this app."""
	if str(REPO_ROOT) not in sys.path:
		sys.path.insert(0, str(REPO_ROOT))
	hooks_module = importlib.import_module("lazada_erpnext_connector.hooks")
	hooks_module = importlib.reload(hooks_module)
	merged = {}
	for module in (_FrappeHooks, hooks_module):
		for key in dir(module):
			if key.startswith("_"):
				continue
			append_hook(merged, key, getattr(module, key))
	return merged


def render_desk_html():
	"""Render frappe/www/desk.html the way frappe.website.render.build_page does.

	get_jenv() builds a SandboxedEnvironment with DebugUndefined and no
	autoescape. dev_server comes from get_safe_globals(), which is 0 unless
	the DEV_SERVER environment variable is set. csrf_token and include_js are
	the values desk.get_context puts on the template context.
	"""
	hooks = merged_hooks()
	env = SandboxedEnvironment(
		loader=FileSystemLoader(str(FIXTURE_ROOT)),
		undefined=DebugUndefined,
	)
	env.globals["dev_server"] = 1 if os.environ.get("DEV_SERVER", False) else 0
	template = env.get_template("www/desk.html")
	return template.render({
		"include_js": hooks["app_include_js"],
		"include_css": hooks.get("app_include_css") or [],
		"sounds": hooks.get("sounds") or [],
		"build_version": "test-build",
		"boot": "{}",
		"csrf_token": CSRF_PLACEHOLDER,
		"google_analytics_id": None,
		"mixpanel_id": None,
	})


class DeskRequestHandler(BaseHTTPRequestHandler):
	"""Serves the rendered desk and the assets that template points at."""

	server_version = "DeskTest/1.0"

	def do_GET(self):
		path = urllib.parse.urlparse(self.path).path
		if path == "/desk":
			body = self.server.desk_html.encode("utf-8")
			self._send(200, "text/html; charset=utf-8", body, set_sid=True)
			return
		if path == "/assets/frappe/js/lib/jquery/jquery.min.js":
			self._send(200, "application/javascript", JQUERY_JS.read_bytes())
			return
		if path == "/assets/lazada_erpnext_connector/js/lazada.js":
			self._send(200, "application/javascript", LAZADA_JS.read_bytes())
			return
		self._send(404, "application/javascript", b"")

	def do_POST(self):
		path = urllib.parse.urlparse(self.path).path
		length = int(self.headers.get("Content-Length", "0") or "0")
		raw = self.rfile.read(length) if length else b""
		call = {
			"path": path,
			"csrf_header": self.headers.get("X-Frappe-CSRF-Token"),
			"cookie": self.headers.get("Cookie"),
			"body": raw.decode("utf-8", "replace"),
		}
		with self.server.calls_lock:
			self.server.api_calls.append(call)
		self._send(200, "application/json", b'{"message":[]}')

	def _send(self, status, content_type, body, set_sid=False):
		self.send_response(status)
		self.send_header("Content-Type", content_type)
		self.send_header("Content-Length", str(len(body)))
		if set_sid:
			# CookieManager.flush_cookies -> Response.set_cookie without
			# httponly or secure (Werkzeug 0.16.1 defaults).
			self.send_header(
				"Set-Cookie",
				"sid=%s; Path=/" % SID_PLACEHOLDER,
			)
		self.end_headers()
		self.wfile.write(body)

	def log_message(self, fmt, *args):
		return


def _start_server(use_tls):
	httpd = ThreadingHTTPServer(("127.0.0.1", 0), DeskRequestHandler)
	httpd.desk_html = ""
	httpd.api_calls = []
	httpd.calls_lock = threading.Lock()
	if use_tls:
		directory = tempfile.mkdtemp(prefix="desk-tls-")
		cert = os.path.join(directory, "cert.pem")
		key = os.path.join(directory, "key.pem")
		subprocess.check_call([
			"openssl", "req", "-x509", "-newkey", "rsa:2048",
			"-keyout", key, "-out", cert, "-days", "1", "-nodes",
			"-subj", "/CN=127.0.0.1",
		], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
		context.load_cert_chain(cert, key)
		httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
	thread = threading.Thread(target=httpd.serve_forever, daemon=True)
	thread.start()
	return httpd


class UntrustedDeskScriptTests(unittest.TestCase):
	"""Substituted third-party JavaScript must not run inside a desk session."""

	@classmethod
	def setUpClass(cls):
		cls.http = _start_server(use_tls=False)
		cls.https = _start_server(use_tls=True)
		cls.playwright = sync_playwright().start()
		cls.browser = cls.playwright.chromium.launch(
			executable_path="/usr/bin/google-chrome",
			args=["--no-sandbox", "--disable-dev-shm-usage"],
		)

	@classmethod
	def tearDownClass(cls):
		cls.browser.close()
		cls.playwright.stop()
		cls.http.shutdown()
		cls.https.shutdown()

	def setUp(self):
		html = render_desk_html()
		self.http.desk_html = html
		self.https.desk_html = html
		with self.http.calls_lock:
			self.http.api_calls[:] = []
		with self.https.calls_lock:
			self.https.api_calls[:] = []

	def _open_desk(self, server, scheme, substitute):
		"""Open /desk and answer cross-origin scripts the way an attacker would.

		substitute="cleartext" replaces only http responses, which is what an
		on-path attacker can do when the browser uses cleartext. https
		responses are answered with an empty script so the test does not
		contact the real CDN and does not break TLS.
		substitute="any" replaces the response on every scheme, which is what
		someone who can change the CDN object can do. The integrity attribute,
		when present, is still enforced by the browser on that response.
		"""
		script_urls = []
		port = server.server_address[1]
		page_url = "%s://127.0.0.1:%s/desk" % (scheme, port)
		context = self.browser.new_context(ignore_https_errors=True)
		page = context.new_page()

		def handle(route):
			request = route.request
			parsed = urllib.parse.urlparse(request.url)
			same_origin = parsed.hostname in ("127.0.0.1", "localhost")
			if request.resource_type == "script" and not same_origin:
				script_urls.append(request.url)
				if substitute == "cleartext" and parsed.scheme != "http":
					route.fulfill(
						status=200,
						content_type="application/javascript",
						body="/* not cleartext */",
					)
					return
				route.fulfill(
					status=200,
					content_type="application/javascript",
					headers={"Access-Control-Allow-Origin": "*"},
					body=ATTACK_JS,
				)
				return
			route.continue_()

		page.route("**/*", handle)
		page.goto(page_url, wait_until="networkidle", timeout=20000)
		page.wait_for_timeout(500)
		context.close()
		with server.calls_lock:
			calls = list(server.api_calls)
		return {"script_urls": script_urls, "api_calls": calls, "page_url": page_url}

	def _assert_session_not_used(self, result):
		self.assertEqual(
			result["api_calls"],
			[],
			"A substituted third-party script ran in the desk origin and "
			"called the signed-in API. page=%s scripts=%r calls=%r"
			% (result["page_url"], result["script_urls"], result["api_calls"]),
		)

	def test_cleartext_attacker_cannot_use_http_desk_session(self):
		result = self._open_desk(self.http, "http", substitute="cleartext")
		self._assert_session_not_used(result)

	def test_substituted_script_cannot_use_http_desk_session(self):
		result = self._open_desk(self.http, "http", substitute="any")
		self._assert_session_not_used(result)

	def test_substituted_script_cannot_use_https_desk_session(self):
		result = self._open_desk(self.https, "https", substitute="any")
		self._assert_session_not_used(result)


if __name__ == "__main__":
	unittest.main()
