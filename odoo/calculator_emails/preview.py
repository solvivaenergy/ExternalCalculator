"""See the estimate emails without touching Odoo.

    python preview.py        # writes preview/*.html; open them in a browser

Runs the lead-creation action (action_1199.py) against a stand-in for Odoo with
a few sample leads, takes the figures it would hand to the email template, and
fills templates/qualified.html or templates/unqualified.html with them.

It checks the action's logic and what each email says. It is not Odoo: the
placeholders are filled by a small stand-in for Odoo's template engine, and
nothing is sent. The real test is a lead on staging after install.py.
"""
import html
import io
import os
import re
import sys
from unittest.mock import MagicMock

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ICON_HOST = "https://solvivaenergy-sh.odoo.com"   # Odoo draws the footer icons; any Odoo host serves them


def read(*parts):
    with open(os.path.join(HERE, *parts), encoding="utf-8") as f:
        return f.read()


# ── a lead as the Worker posts it to the Odoo webhook ────────────────────────
def payload(**over):
    p = {
        "first_name": "Ana", "last_name": "Reyes", "phone": "+639171234567", "email": "ana@example.com",
        "monthly_bill": "15000", "city": "Cavite", "location_label": "Bacoor, Cavite",
        "type_of_home": "Detached house", "solar_timeline": "Within the month", "own_home": "Yes",
        "lead_next_step": "Consultation", "utm_source": "Calculator", "utm_medium": "organic",
        "utm_channel": "website", "utm_form_name": "External Calculator",
        "kwp_system": "5.04", "battery_kwh": "5", "coverage_pct": "54", "purchase_mode": "rto",
        "price_rto": "712500", "price_dp": "381385", "monthly_payment_rto": "11875", "monthly_savings": "8100",
        "day_time_pct": "50", "package_type": "Solar + battery", "dq_reason": "",
        "appliances": [
            {"name": "Aircon (1.5 HP)", "device": "1.5hp AC", "quantity": 2, "onTime": "8:00 PM", "offTime": "10:00 PM", "daysPerWeek": 7},
            {"name": "Electric water heater", "device": "5kW Heating Element", "quantity": 1, "onTime": "8:00 AM", "offTime": "9:00 AM", "daysPerWeek": 7},
            {"name": "Washing machine", "device": "Washer", "quantity": 1, "onTime": "8:00 AM", "offTime": "9:00 AM", "daysPerWeek": 2},
        ],
        "panel_count": "8", "battery_units": "1", "battery_unit_kwh": "5", "bill_after": "6900",
        "rto_term_months": "60", "rto_down_payment": "0", "payback_years": "3.6", "savings_total": "4300000",
        "irr_pct": "36", "lcoe": "3.46", "rate_inflation_pct": "5",
        "own": "house", "usage_pattern": "even", "goal": "value",
    }
    p.update(over)
    return p


SCENARIOS = [
    # name, payload, what auto-qualification decided, tags it set
    ("qualified", payload(), "Qualified", ["AutoQ"]),
    ("unqualified_condo_solar_only", payload(
        type_of_home="Condo", own="condo", battery_kwh="0", battery_units="0", battery_unit_kwh="0",
        appliances=[], package_type="Solar only", goal="payback", usage_pattern="day", dq_reason="condo"),
     "Parked", ["AutoP", "Condo"]),
    ("unqualified_area", payload(
        city="Iloilo City, Iloilo", location_label="Iloilo City, Iloilo",
        utm_form_name="External Calculator - DQ Area", dq_reason="area"),
     "Parked", ["AutoP", "Area DQ"]),
    ("unqualified_renter_with_down_payment", payload(
        own_home="No", own="rent", dq_reason="renter", rto_down_payment="76277", monthly_payment_rto="9500",
        rto_term_months="48", goal="backup", usage_pattern="evening"),
     "Parked", ["AutoP", "Not Owned"]),
    ("unqualified_low_bill", payload(
        monthly_bill="6000", monthly_savings="3200", bill_after="2800", kwp_system="2.52", panel_count="4",
        battery_kwh="0", savings_total="950000", payback_years="0"),
     "Parked", ["AutoP", "Below Min Bill"]),
    ("markup_typed_into_fields", payload(
        first_name="<b>Ana</b>", location_label="<a href='https://example.com'>Click</a>",
        appliances=[{"name": "<img src=x>", "quantity": "2", "onTime": "8:00 PM", "offTime": "<i>", "daysPerWeek": "7"}]),
     "Qualified", ["AutoQ"]),
    ("page_without_the_new_figures", {k: v for k, v in payload().items() if k not in (
        "panel_count", "rto_term_months", "savings_total", "irr_pct", "lcoe", "rate_inflation_pct")},
     "Qualified", ["AutoQ"]),
]


# ── a stand-in for Odoo, enough to run the action ────────────────────────────
def run_action(code, body, status, tags):
    models = {}
    env = MagicMock(name="env")
    env.__getitem__.side_effect = lambda name: models.setdefault(name, MagicMock(name=name))
    lead = MagicMock(name="lead")
    lead.id, lead.email_from, lead.x_studio_lead_status = 1, body.get("email"), status
    lead.tag_ids.mapped.return_value = tags
    models["crm.lead"] = MagicMock(name="crm.lead")
    models["crm.lead"].sudo.return_value.search.return_value = lead
    template = MagicMock(name="template")
    env.ref.return_value = template
    exec(compile(code, "action_1199.py", "exec"), {
        "env": env, "payload": body, "_logger": MagicMock(), "UserError": Exception,
    })
    sent = template.sudo.return_value.with_context.call_args
    wrote = lead.write.call_args
    return {
        "template": env.ref.call_args[0][0] if env.ref.call_args else None,
        "calc": sent.kwargs["calc"] if sent else None,
        "description": wrote[0][0].get("description") if wrote else None,
        "notes": [c.kwargs.get("body") for c in lead.message_post.call_args_list],
    }


# ── a stand-in for the three template instructions the emails use ────────────
def _element_end(h, start, tag):
    depth = 0
    for m in re.compile(rf"<(/?){tag}\b[^>]*>").finditer(h, start):
        depth += -1 if m.group(1) else 1
        if depth == 0:
            return m.end()
    raise ValueError(f"<{tag}> never closes")


def _fill(h, scope):
    return re.sub(r'<t t-out="([^"]*)"></t>',
                  lambda m: html.escape(str(eval(m.group(1), {}, scope) or "")), h)


def render(template, calc):
    h = re.sub(r"<!--.*?-->", "", template, flags=re.S)          # Odoo drops comments when it renders
    h = re.sub(r'<t t-set="c"[^>]*></t>', "", h, count=1)
    scope = {"c": calc}
    while True:                                                  # t-if
        m = re.search(r'<(\w+) t-if="([^"]*)"', h)
        if not m:
            break
        end = _element_end(h, m.start(), m.group(1))
        h = (h[:m.start()] + "<" + m.group(1) + h[m.end():]) if eval(m.group(2), {}, scope) else (h[:m.start()] + h[end:])
    m = re.search(r'<(\w+) t-foreach="([^"]*)" t-as="(\w+)"', h)  # t-foreach
    if m:
        end = _element_end(h, m.start(), m.group(1))
        row = "<" + m.group(1) + h[m.end():end]
        rows = "".join(_fill(row, {**scope, m.group(3): item}) for item in eval(m.group(2), {}, scope))
        h = h[:m.start()] + rows + h[end:]
    h = _fill(h, scope)
    if " t-" in h:
        raise ValueError("a template instruction was left unfilled")
    return h


def main():
    code = read("action_1199.py")
    templates = {k: read("templates", k + ".html") for k in ("qualified", "unqualified")}
    out_dir = os.path.join(HERE, "preview")
    os.makedirs(out_dir, exist_ok=True)
    for name, body, status, tags in SCENARIOS:
        r = run_action(code, body, status, tags)
        print(f"\n== {name}  (Odoo status: {status}; tags: {', '.join(tags)})")
        print("   lead notes:", re.sub(r"<[^>]+>", " | ", r["description"] or "(none)").replace("&#8369;", "₱"))
        for n in r["notes"]:
            print("   chatter:", n)
        if not r["calc"]:
            print("   no email")
            continue
        kind = r["template"].rsplit("_", 1)[-1]
        body_html = render(templates[kind], r["calc"])
        size = len(body_html.encode("utf-8"))
        text = [t.strip() for t in re.findall(r">([^<>]+)<", body_html) if t.strip() and t.strip() not in ("&nbsp;", "​", "|")]
        print(f"   email: {kind} template, {size // 1024} KB")
        print("   says:", " / ".join(text).replace("&nbsp;", " ")[:1500])
        page = (body_html.replace("__CALC_LOGO_SRC__", "../assets/logo.png")
                .replace('src="/web_editor/', f'src="{ICON_HOST}/web_editor/'))
        with open(os.path.join(out_dir, name + ".html"), "w", encoding="utf-8", newline="\n") as f:
            f.write('<!DOCTYPE html><html><head><meta charset="utf-8"><title>' + name + "</title></head>"
                    '<body style="margin:0">' + page + "</body></html>")
    print(f"\nPreviews written to {out_dir}")


if __name__ == "__main__":
    main()
