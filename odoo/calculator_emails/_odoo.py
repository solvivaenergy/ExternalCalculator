"""Odoo XML-RPC access for the calculator-email scripts.

Credentials come from the solviva-inquiry repo's .env (ODOO_PROD_* /
ODOO_STAGING_*), looked for beside this repo; set SOLVIVA_ENV to point
somewhere else. No value is ever printed.

Staging is rebuilt by Odoo.sh about once a month and its database name changes
with every build, so the staging database name is read from the build itself
instead of trusting the one in .env.
"""
import json
import os
import sys
import urllib.request
import xmlrpc.client

# <folder holding both repos>/solviva-inquiry/.env
_REPOS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ENV_FILE = os.environ.get("SOLVIVA_ENV", os.path.join(_REPOS, "solviva-inquiry", ".env"))


def _load_env(path):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    return out


def _live_db(url):
    req = urllib.request.Request(
        url + "/web/database/list",
        data=json.dumps({"jsonrpc": "2.0", "method": "call", "params": {}}).encode(),
        headers={"Content-Type": "application/json"},
    )
    dbs = json.load(urllib.request.urlopen(req, timeout=30)).get("result") or []
    if len(dbs) != 1:
        sys.exit(f"{url} lists {len(dbs)} databases; cannot pick one.")
    return dbs[0]


def connect(target):
    """target: 'staging' or 'production'. Returns (call, info)."""
    if target not in ("staging", "production"):
        sys.exit("target must be 'staging' or 'production'")
    env = _load_env(ENV_FILE)
    p = "ODOO_PROD_" if target == "production" else "ODOO_STAGING_"
    missing = [p + k for k in ("URL", "DB", "USER", "API_KEY") if not env.get(p + k)]
    if missing:
        sys.exit("Missing in " + ENV_FILE + ": " + ", ".join(missing))
    url, db, user, key = (env[p + k] for k in ("URL", "DB", "USER", "API_KEY"))
    url = url.rstrip("/")
    if target == "staging":
        db = _live_db(url)
        if "prod" in db or "main" in db:
            sys.exit("The staging URL answers with a database that looks like production; refusing.")
    uid = xmlrpc.client.ServerProxy(url + "/xmlrpc/2/common").authenticate(db, user, key, {})
    if not uid:
        sys.exit(f"{target}: Odoo rejected the API key in {p}API_KEY.")
    models = xmlrpc.client.ServerProxy(url + "/xmlrpc/2/object", allow_none=True)

    def call(model, method, *args, **kw):
        return models.execute_kw(db, uid, key, model, method, list(args), kw)

    return call, {"target": target, "host": url.split("//", 1)[-1]}
