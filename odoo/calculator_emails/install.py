"""Put the calculator's estimate emails into Odoo.

    python install.py                                   dry run on staging: lists what would change, changes nothing
    python install.py --apply                           do it on staging
    python install.py --test-lead you@example.com       staging only: post one qualified and one unqualified sample
                                                        lead through the webhook and save the emails Odoo built
    python install.py --rollback [--apply]              put the previous behaviour back
    python install.py --target production --apply --confirm-production <production host>

What it installs (see build_templates.py for where the designs come from):

  1. the logo, as a public attachment;
  2. two mail templates on crm.lead, "Calculator - Solar Estimate (Qualified)"
     and "(Unqualified)", with external ids solviva_calculator.estimate_email_*;
  3. the lead-creation action 1199 "API - Create lead - V5": its calculator
     section now sends one of those two templates (action_1199.py). The rest of
     the action is untouched. It is only replaced when the code in Odoo is
     exactly the code this was written against (action_1199_before.py); if
     somebody changed the action in Odoo since, nothing is written;
  4. automation rules 152 and 154, which sent the old estimate emails
     (templates 183 and 185) when the lead's notes were filled, are archived so
     a lead does not get both. The old templates and rules are kept.

Every step compares first and writes only what differs, so it can be run again.
Rollback restores the action's previous code and switches rules 152 and 154 back
on; the two new templates stay but nothing uses them.

  5. the auto-qualify action 1362 gets one small marked block: a lead whose
     source is Calculator no longer gets auto-qualify's own "Qualified" /
     "Unqualified" email (templates 143 / 118), so it gets one email only, its
     estimate. The block is inserted into whatever code the action holds (it is
     edited by others and differs between staging and production); nothing
     else in it changes, and rollback takes the block out again.

Not touched: the waitlist emails.
"""
import argparse
import base64
import datetime
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import urllib.request

from _odoo import connect

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))

MODULE = "solviva_calculator"                 # namespace of the external ids
ACTION_ID, ACTION_NAME = 1199, "API - Create lead - V5"
WEBHOOK_RULE_ID = 101
OLD_RULES = {152: (1593, 183), 154: (1595, 185)}   # rule: (its action, the old template it sends)
# Earlier versions of action_1199.py that this script installed; safe to replace.
PREVIOUS_1199 = {
    "1d53f0b958e834083a6900808e659c2d4d6d8799f539fc54d99d9202ad9ff908",   # staging, 3 Dec 2026 (per-reason lines)
}
# Auto-qualify: calculator leads skip its Qualified / Unqualified email.
QUALIFY_ID, QUALIFY_RULE_ID = 1362, 122
QUALIFY_ANCHOR = (
    "    elif not added_tags:\n"
    "        record.message_post(\n"
    "            body=\"Email sending skipped: No new tags.\","
)
BLOCK_START = "    # >>> calculator-emails: managed from the ExternalCalculator repo (odoo/calculator_emails), do not edit\n"
BLOCK_END = "    # <<< calculator-emails\n\n"
QUALIFY_BLOCK = BLOCK_START + (
    "    elif record.source_id.name == 'Calculator':\n"
    "        # A calculator lead gets one email only: its estimate, sent by \"API - Create lead - V5\"\n"
    "        if autoQ_tag in added_tags or autoP_tag in added_tags:\n"
    "            record.message_post(\n"
    "                body=\"Qualified/Unqualified email skipped: calculator leads get the estimate email only.\",\n"
    "                subtype_xmlid='mail.mt_note'\n"
    "            )\n"
) + BLOCK_END
LOGO_SRC = "__CALC_LOGO_SRC__"
TEMPLATES = {
    "qualified": "Calculator - Solar Estimate (Qualified)",
    "unqualified": "Calculator - Solar Estimate (Unqualified)",
}
EMAIL_FROM = "info@solvivaenergy.com"         # as the estimate email is sent today (template 183)


def read(*parts, binary=False):
    if binary:
        with open(os.path.join(HERE, *parts), "rb") as f:
            return f.read()
    # Odoo keeps the action's code with plain line feeds; a Windows checkout may not
    with open(os.path.join(HERE, *parts), encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Run:
    def __init__(self, call, apply):
        self.call, self.apply, self.changes = call, apply, 0

    def say(self, verb, what):
        print(f"  {verb:<10} {what}")

    def change(self, what, fn):
        """A write: done with --apply, only announced without."""
        self.changes += 1
        if self.apply:
            result = fn()
            self.say("DONE", what)
            return result
        self.say("WOULD", what)
        return None

    def xmlid(self, name, model):
        rows = self.call("ir.model.data", "search_read", [["module", "=", MODULE], ["name", "=", name]], fields=["res_id", "model"])
        if not rows:
            return None
        if rows[0]["model"] != model:
            sys.exit(f"External id {MODULE}.{name} points at a {rows[0]['model']}, expected {model}.")
        return rows[0]["res_id"] if self.call(model, "search", [["id", "=", rows[0]["res_id"]]]) else None

    def set_xmlid(self, name, model, res_id):
        old = self.call("ir.model.data", "search", [["module", "=", MODULE], ["name", "=", name]])
        if old:
            self.call("ir.model.data", "write", old, {"model": model, "res_id": res_id})
        else:
            self.call("ir.model.data", "create", {"module": MODULE, "name": name, "model": model, "res_id": res_id, "noupdate": True})


def check_designs_unchanged():
    """Say so when marketing edited a design after the templates were built."""
    try:
        source = json.loads(read("templates", "source.json"))
        call, _ = connect("production")
        ids = [s["mailing_id"] for s in source.values()]
        live = {r["id"]: r["write_date"] for r in call("mailing.mailing", "read", ids, fields=["write_date"])}
    except SystemExit:
        raise
    except Exception as e:
        print(f"  (could not compare with the designs on production: {e})")
        return
    for kind, s in source.items():
        if live.get(s["mailing_id"]) != s["write_date"]:
            print(f"  NOTE       the {kind} design (mailing {s['mailing_id']}) was edited on {live.get(s['mailing_id'])} UTC, "
                  f"after these templates were built. Run build_templates.py first to pick the edit up.")
        else:
            print(f"  ok         {kind} template is built from the current design (mailing {s['mailing_id']})")


def install(run):
    call = run.call

    # ── what is there now ──
    action = call("ir.actions.server", "read", [ACTION_ID], fields=["name", "state", "code"])
    if not action or action[0]["name"] != ACTION_NAME or action[0]["state"] != "code":
        sys.exit(f"Server action {ACTION_ID} is not '{ACTION_NAME}' on this Odoo; stopping.")
    hook = call("base.automation", "read", [WEBHOOK_RULE_ID], fields=["active", "trigger", "action_server_ids"])
    if not hook or hook[0]["trigger"] != "on_webhook" or ACTION_ID not in hook[0]["action_server_ids"]:
        sys.exit(f"Rule {WEBHOOK_RULE_ID} is not the webhook that runs action {ACTION_ID}; stopping.")
    live_code = action[0]["code"]
    new_code, before_code = read("action_1199.py"), read("action_1199_before.py")
    if live_code not in (new_code, before_code) and sha(live_code) not in PREVIOUS_1199:
        sys.exit(f"STOPPED, nothing written. Action {ACTION_ID} was changed in Odoo since this was written against it.\n"
                 "Bring that change into action_1199.py and action_1199_before.py first.")
    qualify_code, qualify_new = qualify_patch(call)

    # ── 1. logo ──
    logo = read("assets", "logo.png", binary=True)
    logo_id = run.xmlid("estimate_email_logo", "ir.attachment")
    logo_vals = {"name": "solviva-calculator-email-logo.png", "type": "binary", "public": True,
                 "mimetype": "image/png", "datas": base64.b64encode(logo).decode()}
    if not logo_id:
        def make_logo():
            new_id = call("ir.attachment", "create", logo_vals)
            run.set_xmlid("estimate_email_logo", "ir.attachment", new_id)
            return new_id
        logo_id = run.change("create the logo attachment (public)", make_logo)
    else:
        cur = call("ir.attachment", "read", [logo_id], fields=["checksum", "public"])[0]
        if cur["checksum"] != hashlib.sha1(logo).hexdigest() or not cur["public"]:
            run.change(f"update the logo attachment {logo_id}", lambda: call("ir.attachment", "write", [logo_id], logo_vals))
        else:
            run.say("ok", f"logo attachment {logo_id}")

    # ── 2. templates ──
    model_id = call("ir.model", "search", [["model", "=", "crm.lead"]])[0]
    source = json.loads(read("templates", "source.json"))
    for kind, name in TEMPLATES.items():
        body = read("templates", kind + ".html")
        if body.count(LOGO_SRC) != 1:
            sys.exit(f"templates/{kind}.html: expected one logo placeholder. Run build_templates.py.")
        placeholders = body.count("t-out=")
        vals = {
            "name": name, "model_id": model_id, "subject": source[kind]["subject"],
            "email_from": EMAIL_FROM, "email_to": "{{ object.email_from }}", "partner_to": False,
            "reply_to": False, "use_default_to": False, "auto_delete": True,
        }
        tid = run.xmlid("estimate_email_" + kind, "mail.template")
        if not tid:
            def make_template(kind=kind, vals=vals, body=body):
                new_id = call("mail.template", "create", {**vals, "body_html": body.replace(LOGO_SRC, f"/web/image/{logo_id}")})
                run.set_xmlid("estimate_email_" + kind, "mail.template", new_id)
                return new_id
            tid = run.change(f"create mail template '{name}'", make_template)
        else:
            cur = call("mail.template", "read", [tid], fields=list(vals) + ["body_html"])[0]
            want_body = body.replace(LOGO_SRC, f"/web/image/{logo_id}")
            diff = {k: v for k, v in vals.items() if (cur[k][0] if isinstance(cur[k], list) else cur[k]) != v}
            # Odoo re-serialises the HTML it stores, so compare what matters: the text and the placeholders
            norm = lambda h: re.sub(r"\s+", "", html.unescape(
                re.sub(r"<(?!t\b|/t\b)[^>]*>", "", (h or "").replace("></t>", "/>")))).replace("​", "")
            if norm(cur["body_html"]) != norm(want_body) or f"/web/image/{logo_id}" not in (cur["body_html"] or ""):
                diff["body_html"] = want_body
            if diff:
                run.change(f"update mail template {tid} '{name}' ({', '.join(diff)})",
                           lambda tid=tid, diff=diff: call("mail.template", "write", [tid], diff))
            else:
                run.say("ok", f"mail template {tid} '{name}'")
        if tid and run.apply:
            stored = call("mail.template", "read", [tid], fields=["body_html"])[0]["body_html"] or ""
            kept = stored.count("t-out=")
            if kept != placeholders or "t-foreach=" not in stored or stored.count("t-if=") != body.count("t-if="):
                sys.exit(f"Template {tid}: Odoo stored {kept} of {placeholders} placeholders. Stopping before the action is switched over.")

    # ── 3. old estimate emails off ──
    for rule_id, (act_id, tpl_id) in OLD_RULES.items():
        rule = call("base.automation", "read", [rule_id], fields=["name", "active", "action_server_ids"])
        act = call("ir.actions.server", "read", [act_id], fields=["template_id"]) if rule else None
        if not rule or act_id not in rule[0]["action_server_ids"] or not act or (act[0]["template_id"] or [0])[0] != tpl_id:
            sys.exit(f"Rule {rule_id} is not the old estimate-email rule (action {act_id}, template {tpl_id}); stopping.")
        if rule[0]["active"]:
            run.change(f"archive rule {rule_id} '{rule[0]['name']}' (old template {tpl_id})",
                       lambda rule_id=rule_id: call("base.automation", "write", [rule_id], {"active": False}))
        else:
            run.say("ok", f"rule {rule_id} already archived")

    # ── 4. auto-qualify: no second email for calculator leads ──
    if qualify_new == qualify_code:
        run.say("ok", f"action {QUALIFY_ID} already skips its own email for calculator leads")
    else:
        run.change(f"add the calculator block to auto-qualify action {QUALIFY_ID} "
                   f"({len(qualify_code.splitlines())} -> {len(qualify_new.splitlines())} lines; nothing else in it changes)",
                   lambda: write_code(call, QUALIFY_ID, qualify_code, qualify_new))

    # ── 5. the lead-creation action ──
    if live_code == new_code:
        run.say("ok", f"action {ACTION_ID} already sends the new emails")
    else:
        run.change(f"replace the calculator section of action {ACTION_ID} '{ACTION_NAME}' "
                   f"({len(live_code.splitlines())} -> {len(new_code.splitlines())} lines; the part before it is identical)",
                   lambda: write_code(call, ACTION_ID, live_code, new_code))


def write_code(call, action_id, old, new):
    """Replace a server action's code, keeping a local copy of what was there."""
    os.makedirs(os.path.join(HERE, "backup"), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(HERE, "backup", f"action_{action_id}_{stamp}.py"), "w", encoding="utf-8", newline="") as f:
        f.write(old)
    call("ir.actions.server", "write", [action_id], {"code": new})
    if call("ir.actions.server", "read", [action_id], fields=["code"])[0]["code"] != new:
        sys.exit(f"Odoo did not store the code of action {action_id} as sent. Run --rollback --apply.")


def without_block(code):
    """The auto-qualify code with the calculator block taken out (unchanged when it has none)."""
    a = code.find(BLOCK_START)
    if a < 0:
        return code
    b = code.find(BLOCK_END, a)
    if b < 0 or code.count(BLOCK_START) != 1:
        sys.exit(f"STOPPED. The calculator block in action {QUALIFY_ID} is damaged; repair it by hand.")
    return code[:a] + code[b + len(BLOCK_END):]


def qualify_patch(call):
    """(the auto-qualify code as it is, the same code with the current calculator block in it)"""
    rule = call("base.automation", "read", [QUALIFY_RULE_ID], fields=["action_server_ids"])
    act = call("ir.actions.server", "read", [QUALIFY_ID], fields=["state", "code"])
    if not rule or QUALIFY_ID not in rule[0]["action_server_ids"] or not act or act[0]["state"] != "code":
        sys.exit(f"Action {QUALIFY_ID} is not the auto-qualify code run by rule {QUALIFY_RULE_ID}; stopping.")
    code = act[0]["code"]
    clean = without_block(code)
    if clean.count(QUALIFY_ANCHOR) != 1 or "autoQ_tag" not in clean or "autoP_tag" not in clean or "added_tags" not in clean:
        sys.exit(f"STOPPED, nothing written. The email section of auto-qualify action {QUALIFY_ID} no longer looks "
                 "the way the calculator block expects; update QUALIFY_ANCHOR in install.py.")
    at = clean.index(QUALIFY_ANCHOR)
    return code, clean[:at] + QUALIFY_BLOCK + clean[at:]


def rollback(run):
    call = run.call
    live_code = call("ir.actions.server", "read", [ACTION_ID], fields=["code"])[0]["code"]
    new_code, before_code = read("action_1199.py"), read("action_1199_before.py")
    if live_code == before_code:
        run.say("ok", f"action {ACTION_ID} already has its previous code")
    elif live_code == new_code or sha(live_code) in PREVIOUS_1199:
        run.change(f"restore the previous code of action {ACTION_ID}",
                   lambda: write_code(call, ACTION_ID, live_code, before_code))
    else:
        sys.exit(f"STOPPED. Action {ACTION_ID} holds neither the new nor the previous code; restore it by hand.")
    qualify_code = call("ir.actions.server", "read", [QUALIFY_ID], fields=["code"])[0]["code"]
    if without_block(qualify_code) == qualify_code:
        run.say("ok", f"auto-qualify action {QUALIFY_ID} has no calculator block")
    else:
        run.change(f"take the calculator block out of auto-qualify action {QUALIFY_ID}",
                   lambda: write_code(call, QUALIFY_ID, qualify_code, without_block(qualify_code)))
    for rule_id in OLD_RULES:
        rule = call("base.automation", "search_read", [["id", "=", rule_id], ["active", "in", [True, False]]], fields=["name", "active"])
        if rule and not rule[0]["active"]:
            run.change(f"switch rule {rule_id} '{rule[0]['name']}' back on",
                       lambda rule_id=rule_id: call("base.automation", "write", [rule_id], {"active": True}))
        else:
            run.say("ok", f"rule {rule_id} is on")


def test_lead(call, info, email):
    """Staging only: post sample leads through the webhook, then read back what Odoo did."""
    from preview import payload
    rule = call("base.automation", "read", [WEBHOOK_RULE_ID], fields=["url", "webhook_uuid"])[0]
    hook = rule["url"] or f"https://{info['host']}/web/hook/{rule['webhook_uuid']}"      # a secret; never printed
    samples = {
        "qualified": payload(email=email, city="Metro Manila ~ Makati", location_label="Makati, Metro Manila"),
        "unqualified": payload(email=email, city="Metro Manila ~ Makati", location_label="Makati, Metro Manila",
                               type_of_home="Condo", own="condo", dq_reason="condo", battery_kwh="0",
                               battery_units="0", battery_unit_kwh="0", appliances=[]),
    }
    os.makedirs(os.path.join(HERE, "preview"), exist_ok=True)
    for kind, body in samples.items():
        before = call("crm.lead", "search", [["email_from", "=", email]], order="id desc", limit=1)
        req = urllib.request.Request(hook, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as res:
            print(f"\n{kind}: webhook answered {res.status}")
        time.sleep(2)
        lead = call("crm.lead", "search_read", [["email_from", "=", email]], order="id desc", limit=1,
                    fields=["id", "type", "x_studio_lead_status", "tag_ids", "description"])
        if not lead or (before and lead[0]["id"] == before[0]):
            print("  no new lead found for that address")
            continue
        lead = lead[0]
        tags = [t["name"] for t in call("crm.tag", "read", lead["tag_ids"], fields=["name"])]
        print(f"  lead {lead['id']}: {lead['type']}, status {lead['x_studio_lead_status']}, tags {tags}")
        for m in call("mail.message", "search_read", [["model", "=", "crm.lead"], ["res_id", "=", lead["id"]], ["subtype_id.name", "=", "Note"]],
                      fields=["body"], order="id asc"):
            note = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<address>", re.sub(r"<[^>]+>", "", m["body"] or ""))
            if "email" in note.lower():
                print("  chatter:", note[:160])
        # A sent estimate email is not listed below: Odoo deletes it once it is handed over, and on staging
        # it then sits in Odoo.sh's mail catcher (the "Mails" tab of the staging branch). A failed one stays.
        mails = call("mail.mail", "search_read", [["model", "=", "crm.lead"], ["res_id", "=", lead["id"]]],
                     fields=["subject", "state", "failure_reason", "body_html", "email_from"], order="id asc")
        for m in mails:
            size = len((m["body_html"] or "").encode("utf-8"))
            print(f"  mail: '{m['subject']}' from {m['email_from']}, state {m['state']}, {size // 1024} KB"
                  + (f", {m['failure_reason']}" if m["failure_reason"] else ""))
            if "estimate is ready" in (m["subject"] or ""):
                page = (m["body_html"] or "").replace('src="/', f'src="https://{info["host"]}/')
                path = os.path.join(HERE, "preview", f"staging_{kind}.html")
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="margin:0">' + page + "</body></html>")
                left = [w for w in ("t-out", "t-if", "t-foreach", "c.get(") if w in page]
                print(f"    saved as built by Odoo: {path}" + (f"  !! unfilled: {left}" if left else "  (every placeholder filled)"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", choices=["staging", "production"], default="staging")
    ap.add_argument("--apply", action="store_true", help="write the changes (without it: dry run)")
    ap.add_argument("--rollback", action="store_true", help="put the previous behaviour back")
    ap.add_argument("--test-lead", metavar="EMAIL", help="staging only: post two sample leads addressed to EMAIL")
    ap.add_argument("--confirm-production", metavar="HOST", help="the production host name, required with --target production --apply")
    args = ap.parse_args()

    call, info = connect(args.target)
    if args.target == "production" and args.apply and args.confirm_production != info["host"]:
        sys.exit("Writing to production needs --confirm-production <the production host name>.")

    if args.test_lead:
        if args.target != "staging":
            sys.exit("--test-lead creates leads; it only runs on staging.")
        return test_lead(call, info, args.test_lead)

    print(f"{'ROLLBACK' if args.rollback else 'INSTALL'} on {args.target} ({info['host']})"
          + ("" if args.apply else "   [dry run: nothing is written]"))
    run = Run(call, args.apply)
    if args.rollback:
        rollback(run)
    else:
        check_designs_unchanged()
        install(run)
    if not run.changes:
        print("Nothing to do.")
    elif not args.apply:
        print(f"{run.changes} change(s) would be made. Run again with --apply to make them.")
    else:
        print(f"{run.changes} change(s) made.")


if __name__ == "__main__":
    main()
