"""Turn marketing's two Email Marketing designs into the calculator's email templates.

    python build_templates.py        # reads the designs from production; writes files here only

Marketing designs the estimate emails in Odoo Email Marketing with sample
figures in them ("Hi Ana", "₱8,100/month", ...):

    qualified    mailing 419
    unqualified  mailing 421

This script reads the email-ready HTML Odoo keeps for each design and swaps
every sample figure for a placeholder that prints the lead's own figure. The
placeholders read ctx['calc'], which the lead-creation action fills (see
action_1199.py). Results: templates/qualified.html, templates/unqualified.html,
assets/logo.png and templates/source.json (which version of each design the
templates were built from). install.py puts them into Odoo.

It stops, writing nothing, when a sample it expects is no longer in a design,
or when a known sample is still in the result, so an edited design can never
ship with somebody else's number in it. When that happens, update SAMPLES below
to match the new design and run it again.

Besides the figures it:
  - drops the "Unsubscribe" link (it only works in a mass mailing) and points
    "Contact" at the website's contact page;
  - makes the "Reply to this email" button open a reply (it pointed nowhere);
  - removes styling that does nothing (zero-width borders and the like). The
    designs weigh about 114 KB as built and Gmail hides everything past 102 KB
    behind "View entire message"; without the dead weight they are about 60 KB.
"""
import base64
import io
import json
import os
import re
import sys

from _odoo import connect

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = {"qualified": 419, "unqualified": 421}
REPLY_TO = "info@solvivaenergy.com"       # where the "Reply to this email" button writes to
CONTACT_URL = "https://www.solvivaenergy.com/contact"
LOGO_SRC = "__CALC_LOGO_SRC__"            # install.py swaps in the logo's address on that Odoo


def T(expr):
    """A placeholder: prints the value, escaped."""
    return f'<t t-out="{expr}"></t>'


def C(key):
    return T(f"c.get('{key}')")


# (sample text in the design, what replaces it, how many times it must occur)
SAMPLES = [
    ("Hi Ana,", f"Hi {C('first_name')},", 1),
    ("₱8,100/month", f"{C('savings')}/month", 1),
    ("₱15,000", C("bill"), 2),                       # crossed-out bill, and "Monthly Electricity Bill"
    ("₱6,900", C("bill_after"), 1),
    (":&nbsp;5.04 kWp", f":&nbsp;{C('kwp')} kWp", 1),
    ("&nbsp;8&nbsp;unit/s", f"&nbsp;{C('panels')}&nbsp;unit/s", 1),
    ("&nbsp;1 unit/s of 5 kWh", f"&nbsp;{C('battery')}", 1),
    ("*&nbsp;3.6 years", f"*&nbsp;{C('payback')}", 1),
    ("&nbsp;₱4.3M", f"&nbsp;{C('savings_25')}", 1),
    (":&nbsp;36% a year", f":&nbsp;{C('irr')} a year", 1),
    ("₱3.46/kWh", f"{C('lcoe')}/kWh", 1),
    ("rise 5% a year", f"rise {C('inflation')} a year", 1),
    ("₱0 down payment", f"{C('rto_down')} down payment", 1),
    ("₱11,875/month*&nbsp;for 60 months", f"{C('rto_monthly')}/month*&nbsp;for {C('rto_term')} months", 1),
    ("₱381,385", C("cash_price"), 1),
    ("&nbsp; Bacoor, Cavite", f"&nbsp; {C('location')}", 1),
    ("&nbsp;I own the&nbsp;house/property", f"&nbsp;{C('ownership')}", 1),
    ("&nbsp; Equal daytime and nighttime usage", f"&nbsp; {C('usage')}", 1),
    ("&nbsp; The best ​value for my budget", f"&nbsp; {C('goal')}", 1),
]
SAMPLES_UNQUALIFIED = [
    ("We don't install in condos yet, but we'll let you know if anything changes.&nbsp;", C("dq_message"), 1),
]
# the appliance rows: the first becomes the row repeated per appliance, the rest go
APPLIANCE_FIRST = ("2 unit/s of 1.5 HP Aircon:&nbsp;", "&nbsp;8:00 PM - 10:00 PM, Daily&nbsp;")
APPLIANCE_LAST = "2 days a week"
# nothing of the sample household may survive
LEFTOVERS = ["Hi Ana", "8,100", "15,000", "6,900", "5.04", "4.3M", "3.46", "3.6 years", "36%", "11,875", "381,385",
             "Bacoor", "Aircon", "Washing machine", "water heater", "condos", "unsubscribe"]


class DesignChanged(Exception):
    pass


def swap(h, old, new, count, what=None):
    n = h.count(old)
    if n != count:
        raise DesignChanged(f"expected {count} x {what or old!r} in the design, found {n}")
    return h.replace(old, new)


def add_attr(h, tag_start, attr):
    """Insert an attribute into the tag that opens at tag_start."""
    m = re.compile(r"<[a-zA-Z0-9]+").match(h, tag_start)
    if not m:
        raise DesignChanged("could not find the tag to mark")
    return h[: m.end()] + " " + attr + h[m.end():]


def opening(h, tag, before, what):
    """Index of the last <tag that opens before index `before`, with nothing of that tag closed in between."""
    i = h.rfind("<" + tag, 0, before)
    if i < 0 or f"</{tag}>" in h[i:before]:
        raise DesignChanged(f"could not find the <{tag}> around {what}")
    return i


_SIDES = ("top", "right", "bottom", "left")
_DEAD_WHEN_NO_BORDER = {"border-color", "border-width"} | {f"border-{s}-{k}" for s in _SIDES for k in ("color", "width")}
_BORDER_GIVEN = {"border"} | {f"border-{s}" for s in _SIDES} | {f"border-{s}-style" for s in _SIDES}


def slim_style(m):
    decls = []
    for d in m.group(1).split(";"):
        if ":" in d:
            name, value = d.split(":", 1)
            decls.append((name.strip().lower(), value.strip(), d.strip()))
    names = {n for n, _, _ in decls}
    no_border = any(n == "border-style" and v == "none" for n, v, _ in decls) and not (names & _BORDER_GIVEN)
    keep = []
    for n, v, d in decls:
        if n == "transition":
            continue
        if n == "border-radius" and v in ("0", "0px"):
            continue
        if no_border and n in _DEAD_WHEN_NO_BORDER:
            continue
        keep.append(d)
    return 'style="' + "; ".join(keep) + '"'


def convert(kind, h):
    # ── figures ──
    for old, new, count in SAMPLES + (SAMPLES_UNQUALIFIED if kind == "unqualified" else []):
        h = swap(h, old, new, count)

    # ── appliances: one row per appliance; the whole block only when there are any ──
    label, when = APPLIANCE_FIRST
    r1 = h.find(label)
    last = h.find(APPLIANCE_LAST)
    if r1 < 0 or last < 0:
        raise DesignChanged("could not find the sample appliance rows")
    row_start = opening(h, "p", r1, "the first appliance row")
    row_end = h.index("</p>", r1) + 4
    rows_end = h.index("</p>", last) + 4
    dropped = h[row_end:rows_end]
    if dropped.count("<p") != 3 or dropped.count("</p>") != 3 or "<table" in dropped or "</div>" in dropped:
        raise DesignChanged("the sample appliance rows are not the four paragraphs they used to be")
    row = h[row_start:row_end]
    row = swap(row, label, T("a.get('label')") + ":&nbsp;", 1, "the first appliance's name")
    row = swap(row, when, "&nbsp;" + T("a.get('when')"), 1, "the first appliance's hours")
    row = add_attr(row, 0, '''t-foreach="c.get('appliances') or []" t-as="a"''')
    h = h[:row_start] + row + h[rows_end:]

    heading = h.index("Your appliances")
    h = add_attr(h, opening(h, "p", heading, "'Your appliances'"), '''t-if="c.get('appliances')"''')
    heading = h.index("Your appliances")
    sep = h.rfind('class="s_hr ', 0, heading)
    if sep < 0:
        raise DesignChanged("could not find the line above 'Your appliances'")
    h = add_attr(h, h.rfind("<table", 0, sep), '''t-if="c.get('appliances')"''')

    # ── batteries line: only for a system with a battery ──
    h = add_attr(h, opening(h, "li", h.index("Batteries:"), "'Batteries:'"), '''t-if="c.get('battery')"''')

    # ── links ──
    h, n = re.subn(r'<a [^>]*href="/unsubscribe_from_list"[^>]*>\s*Unsubscribe\s*</a>\s*\|\s*', "", h)
    if n != 1:
        raise DesignChanged(f"expected 1 Unsubscribe link, found {n}")
    h = swap(h, 'href="/contactus"', f'href="{CONTACT_URL}"', 1, "the Contact link")
    if kind == "qualified":
        mailto = f"mailto:{REPLY_TO}?subject=My%20Solviva%20solar%20estimate"
        h = swap(h, 'href="#"', f'href="{mailto}"', 3, "the 'Reply to this email' button")
    elif 'href="#"' in h:
        raise DesignChanged("the unqualified design has a button that points nowhere")

    # ── logo ──
    logos = set(re.findall(r'src="(/web/image/(\d+)\?access_token=[0-9a-f-]+)"', h))
    if len(logos) != 1:
        raise DesignChanged(f"expected 1 uploaded image (the logo), found {len(logos)}")
    (logo_src, logo_id), = logos
    h = h.replace(f'src="{logo_src}"', f'src="{LOGO_SRC}"')

    # ── dead weight ──
    h = re.sub(r'\s(?:data-[\w-]+|o-temp-width|loading)="[^"]*"', "", h)
    h = h.replace(' class=""', "")
    h = re.sub(r'style="([^"]*)"', slim_style, h)

    h = '''<t t-set="c" t-value="ctx.get('calc') or {}"></t>''' + h

    low = h.lower()
    left = [s for s in LEFTOVERS if s.lower() in low]
    if left:
        raise DesignChanged("sample text still in the result: " + ", ".join(left))
    if h.count("<t ") != h.count("</t>"):
        raise DesignChanged("unbalanced placeholders")
    return h, int(logo_id)


def main():
    call, info = connect("production")
    print(f"Reading the designs from {info['host']} (read-only)")
    rows = call("mailing.mailing", "read", list(SOURCES.values()), fields=["subject", "write_date", "body_html", "state"])
    by_id = {r["id"]: r for r in rows}
    out, source, logo_ids = {}, {}, set()
    for kind, mid in SOURCES.items():
        r = by_id.get(mid)
        if not r or not r["body_html"]:
            sys.exit(f"Mailing {mid} ({kind}) not found or empty.")
        try:
            html, logo_id = convert(kind, r["body_html"])
        except DesignChanged as e:
            sys.exit(f"\nSTOPPED, nothing written. Mailing {mid} ({kind}): {e}.\n"
                     "The design was edited; update SAMPLES in build_templates.py to match it.")
        sent = len(re.sub(r"<!--.*?-->", "", html, flags=re.S).encode("utf-8"))
        print(f"  {kind:<12} mailing {mid}, last edited {r['write_date']} UTC: "
              f"{len(r['body_html'].encode('utf-8')) // 1024} KB as designed -> about {sent // 1024} KB as sent")
        if sent > 95_000:
            sys.exit(f"{kind}: still too close to Gmail's 102 KB limit.")
        out[kind] = html
        logo_ids.add(logo_id)
        source[kind] = {"mailing_id": mid, "subject": r["subject"], "write_date": r["write_date"]}
    if len(logo_ids) != 1:
        sys.exit("The two designs use different logos; expected the same one.")
    logo = call("ir.attachment", "read", [logo_ids.pop()], fields=["datas", "mimetype", "name"])[0]
    if logo["mimetype"] != "image/png":
        sys.exit(f"The logo is {logo['mimetype']}, expected a PNG.")

    os.makedirs(os.path.join(HERE, "templates"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "assets"), exist_ok=True)
    for kind, html in out.items():
        with open(os.path.join(HERE, "templates", kind + ".html"), "w", encoding="utf-8", newline="\n") as f:
            f.write(html)
    with open(os.path.join(HERE, "assets", "logo.png"), "wb") as f:
        f.write(base64.b64decode(logo["datas"]))
    with open(os.path.join(HERE, "templates", "source.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(source, f, indent=2)
        f.write("\n")
    print("Wrote templates/qualified.html, templates/unqualified.html, templates/source.json, assets/logo.png")


if __name__ == "__main__":
    main()
