/**
 * Desk-side OAuth behavior. Fails while any code query parameter on a desk
 * page is written into Lazada Settings, or while Authorize Lazada opens an
 * authorize URL whose state was not stored for the server to check later.
 */
import fs from "fs";
import vm from "vm";
import { fileURLToPath } from "url";
import path from "path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const deskScript = fs.readFileSync(
  path.join(root, "lazada_erpnext_connector/public/js/lazada.js"),
  "utf8"
);
const settingsScript = fs.readFileSync(
  path.join(
    root,
    "lazada_erpnext_connector/lazada_erpnext_connector/doctype/lazada_settings/lazada_settings.js"
  ),
  "utf8"
);

function assert(cond, message) {
  if (!cond) {
    throw new Error(message);
  }
}

function runDeskScript(search) {
  const writes = [];
  let ready = null;
  const context = {
    console,
    document: {
      createElement() {
        return { setAttribute() {} };
      },
      body: { appendChild() {} },
    },
    frappe: {
      db: {
        set_value(...args) {
          writes.push(args);
          return Promise.resolve({ message: { code: args[3] } });
        },
      },
      msgprint() {},
    },
    window: {
      location: {
        search,
        href: "https://erp.example.test/desk" + search,
        replace() {},
      },
    },
  };
  context.$ = function () {
    return {
      ready(fn) {
        ready = fn;
      },
    };
  };
  vm.runInNewContext(deskScript, context, { filename: "lazada.js" });
  assert(typeof ready === "function", "desk script did not register a document-ready handler");
  ready();
  return writes;
}

function runAuthorizeTwice() {
  const opened = [];
  const persisted = [];
  let ready = null;
  const handlers = {};
  const context = {
    console,
    location: { origin: "https://erp.example.test" },
    window: {
      open(url) {
        opened.push(url);
      },
    },
    frappe: {
      ui: {
        form: {
          on(doctype, map) {
            handlers[doctype] = map;
          },
        },
      },
      db: {
        set_value(doctype, name, field, value) {
          persisted.push({ doctype, name, field, value });
          return Promise.resolve({ message: {} });
        },
      },
      call(opts) {
        persisted.push({ call: opts });
        const minted = "server-state-" + Math.random().toString(16).slice(2).padEnd(24, "0");
        return Promise.resolve({
          message: { state: minted, oauth_state: minted },
        });
      },
      msgprint() {},
    },
  };
  vm.runInNewContext(settingsScript, context, { filename: "lazada_settings.js" });
  const handler = handlers["Lazada Settings"] && handlers["Lazada Settings"].authorize_lazada;
  assert(typeof handler === "function", "authorize_lazada handler is missing");
  const frm = {
    doc: {
      callback_url: "https://erp.example.test/desk",
      api_key: "placeholder-company-app-key",
    },
  };
  return { handler, frm, opened, persisted };
}

function valuesMentioned(record) {
  const found = [];
  const walk = (value) => {
    if (value == null) return;
    if (typeof value === "string" || typeof value === "number") {
      found.push(String(value));
      return;
    }
    if (typeof value === "object") {
      for (const inner of Object.values(value)) walk(inner);
    }
  };
  walk(record);
  return found;
}

const planted = "placeholder-attacker-authorization-code";
const writes = runDeskScript("?code=" + encodeURIComponent(planted));
assert(
  writes.length === 0,
  "desk script wrote a query-string code into Lazada Settings: " + JSON.stringify(writes)
);

const writesWithState = runDeskScript(
  "?code=" + encodeURIComponent(planted) + "&state=placeholder-untrusted-state"
);
assert(
  writesWithState.length === 0,
  "desk script still writes a code when a state query parameter is also present: " +
    JSON.stringify(writesWithState)
);

const session = runAuthorizeTwice();
const states = [];
for (let i = 0; i < 2; i++) {
  const result = session.handler(session.frm);
  if (result && typeof result.then === "function") {
    await result;
  }
  const url = session.opened[session.opened.length - 1];
  assert(url, "authorize_lazada did not open an authorize URL");
  const parsed = new URL(url);
  assert(
    parsed.origin + parsed.pathname === "https://auth.lazada.com/oauth/authorize",
    "authorize URL is not Lazada's authorize endpoint: " + url
  );
  assert(
    parsed.searchParams.get("client_id") === "placeholder-company-app-key",
    "authorize URL dropped the company app key"
  );
  assert(
    parsed.searchParams.get("redirect_uri") === "https://erp.example.test/desk",
    "authorize URL dropped the callback URL"
  );
  const state = parsed.searchParams.get("state");
  assert(state && state.length >= 16, "authorize URL is missing a random state: " + url);
  const remembered = session.persisted.some((record) => valuesMentioned(record).includes(state));
  assert(
    remembered,
    "state in the authorize URL was not stored through a server call before the browser opened it: " +
      state
  );
  states.push(state);
}
assert(states[0] !== states[1], "two authorization attempts reused the same state");

console.log("desk oauth behavior ok");
