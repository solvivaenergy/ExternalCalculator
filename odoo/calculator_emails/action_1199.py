# Available variables:
#  - env: environment on which the action is triggered
#  - model: model of the record on which the action is triggered; is a void recordset
#  - record: record on which the action is triggered; may be void
#  - records: recordset of all records on which the action is triggered in multi-mode; may be void
#  - time, datetime, dateutil, timezone: useful Python libraries
#  - float_compare: utility function to compare floats based on specific precision
#  - b64encode, b64decode: functions to encode/decode binary data
#  - log: log(message, level='info'): logging function to record debug information in ir.logging table
#  - _logger: _logger.info(message): logger to emit messages in server logs
#  - UserError: exception class for raising user-facing warning messages
#  - Command: x2many commands namespace
# To return an action, assign: action = {...}

# Customer details
first_name = payload.get('first_name', '')
last_name = payload.get('last_name', '')
email = payload.get('email', '')
phone = payload.get('phone', '')

# Address details
city = payload.get('city', '')
address = payload.get('street', '')
#own_home = payload.get('own_home', '')
raw_own_home = payload.get('own_home')

if isinstance(raw_own_home, bool):
    own_home = raw_own_home
else:
    own_home = str(raw_own_home).strip().lower() in ['yes', 'true', '1']
    
type_of_home = payload.get('type_of_home', '')
solar_timeline = payload.get('solar_timeline', '')
lead_next_step = payload.get('lead_next_step', '')
monthly_bill = payload.get('monthly_bill', '')

# Extra details
alumni_id = payload.get('alumni_id', '')
referral_code = payload.get('referral_code', '')
preferred_contact_date = payload.get('preferred_contact_date', '')
preferred_contact_method = payload.get('preferred_contact_method', '').lower()
immediate_site_visit = payload.get('immediate_site_visit', 'No')

# General UTM's
utm_channel = payload.get('utm_channel', '')
utm_source = payload.get('utm_source', '')
utm_medium = payload.get('utm_medium', '')
utm_campaign = payload.get('utm_campaign', '')
utm_content = payload.get('utm_content', '')
utm_form_name = payload.get('utm_form_name', '')

# Meta UTM's
utm_meta_campaign = payload.get('utm_meta_campaign', '')
utm_meta_ad_set = payload.get('utm_meta_ad_set', '')
utm_meta_ad_name = payload.get('utm_meta_ad_name', '')

meta_lead_id = payload.get('meta_lead_id', '')

# --- Extract customer data ---

# Validate preferred contact method
valid_contact_methods = ["sms/call", "test message", "viber", "email", "call"]
if preferred_contact_method not in valid_contact_methods:
    preferred_contact_method = "other"

customer_data = {
    'email': email,
    'first_name': first_name,
    'last_name': last_name,
    'name': f"{first_name} {last_name}" if first_name and last_name else first_name,
    'phone': phone,
    'city': city,
    'address': address,
    'own_home': own_home,
    'monthly_bill': monthly_bill,
    'preferred_contact_method': preferred_contact_method,
    'preferred_contact_date': preferred_contact_date,
    'alumni_id': alumni_id,
    'type_of_home': type_of_home,
    'solar_timeline': solar_timeline,
    'lead_next_step': lead_next_step
}

# --- Extract UTM data ---
utm_data = {
    'utm_channel': utm_channel,
    'utm_source': utm_source,
    'utm_medium': utm_medium,
    'utm_campaign': utm_campaign,
    'utm_content': utm_content,
    'utm_meta_campaign': utm_meta_campaign,
    'utm_ad_set_name': utm_meta_ad_set,
    'utm_ad_name': utm_meta_ad_name,
    'form_name': utm_form_name,
    'referral_code': referral_code
}

# --- Get or create customer ---
if not email or not customer_data['name']:
    raise UserError("Payload_data must include 'email' and 'name' fields.")

partner_obj = env['res.partner'].sudo()
existing_customer = partner_obj.search([('email', '=', email)], limit=1)

# Prepare partner data
partner_vals = {
    'name': customer_data['name'],
    'email': email,
    'customer_rank': 1,
}

# Add optional fields if they exist
optional_fields = ['phone', 'city', 'first_name', 'last_name']
for field in optional_fields:
    if customer_data.get(field):
        partner_vals[field] = customer_data[field]

# Map address to street field
if customer_data.get('address'):
    partner_vals['street'] = customer_data['address']

# Create or update customer
if not existing_customer:
    customer = partner_obj.create(partner_vals)
else:
    existing_customer.write(partner_vals)
    customer = existing_customer

# --- Assign Salesperson ---
sales_team_id = 7
sales_team = env['crm.team'].sudo().browse(sales_team_id)
teammembers = sales_team.member_ids

if not teammembers:
    raise UserError("No salespersons found in the specified sales team.")

# Get last assigned salesperson and determine next one
# last_assigned = sales_team['x_studio_last_assigned_salesperson']

# if last_assigned:
#     try:
#         last_index = teammembers.ids.index(last_assigned.id)
#         next_index = (last_index + 1) % len(teammembers)
#     except ValueError:
#         # If the last assigned is no longer in the team
#         next_index = 0
# else:
#     next_index = 0
    
# Get last assigned salesperson and determine next one
last_assigned = sales_team['x_studio_last_assigned_salesperson']

# Safely check if there is a last assigned user AND if they are still actually in the team
if last_assigned and last_assigned.id in teammembers.ids:
    last_index = teammembers.ids.index(last_assigned.id)
    next_index = (last_index + 1) % len(teammembers)
else:
    # If blank, or the user was removed from the team, start over at 0
    next_index = 0

next_salesperson = teammembers[next_index]

# Update the sales team with the new last assigned salesperson
sales_team.sudo().write({'x_studio_last_assigned_salesperson': next_salesperson.id})

salesperson = next_salesperson


# --- Create lead ---
lead_data = {
    'name': customer.name,
    'partner_id': customer.id,
    'type': 'lead',
    'team_id': sales_team_id,
    'user_id': salesperson.id,
    'x_studio_immediate_site_visit': immediate_site_visit,
    'x_studio_meta_lead_id': meta_lead_id
}

# Map standard fields
if customer_data.get('phone'):
    lead_data['phone'] = customer_data['phone']
if customer_data.get('address'):
    lead_data['street'] = customer_data['address']

# Map custom fields
custom_field_mapping = {
    'monthly_bill': 'x_studio_average_monthly_electricity_bill_php',
    'preferred_contact_method': 'x_studio_preferred_contact_method',
    'preferred_contact_date': 'x_studio_best_contact_day_and_time',
    'own_home': 'x_studio_own_your_home',
    'alumni_id': 'x_studio_alumni_id',
    'type_of_home': 'x_studio_type_of_home'
}

for source, target in custom_field_mapping.items():
    if customer_data.get(source):
        lead_data[target] = customer_data[source]

# Map UTM fields.  Create value if it doesn't exist
def get_or_create_utm(model_name, value, use_x_name=False):
    """Gets an existing UTM value or creates a new one."""
    if not value:
        return False  # Or handle as you see fit, like returning None

    model = env[model_name].sudo()
    field_name = 'x_name' if use_x_name else 'name'
    existing_record = model.search([(field_name, '=', value)], limit=1)
    if existing_record:
        return existing_record.id
    else:
        try:
            new_record = model.create({field_name: value})
            return new_record.id
        except Exception as e:
            _logger.error(f"Error creating new UTM value in {model_name}: {e}")
            return False #Return False to avoid script failing.  Handle at script level

# UTM field mapping and retrieval/creation
lead_data['x_studio_channel'] = get_or_create_utm('x_utm_channel', utm_data.get('utm_channel'), use_x_name=True) if utm_data.get('utm_channel') else False
lead_data['source_id'] = get_or_create_utm('utm.source', utm_data.get('utm_source')) if utm_data.get('utm_source') else False
lead_data['medium_id'] = get_or_create_utm('utm.medium', utm_data.get('utm_medium')) if utm_data.get('utm_medium') else False
lead_data['x_studio_content'] = get_or_create_utm('x_utm_content', utm_data.get('utm_content'), use_x_name=True) if utm_data.get('utm_content') else False
lead_data['x_studio_meta_campaign'] = get_or_create_utm('x_utm_meta_campaign', utm_data.get('utm_meta_campaign'), use_x_name=True) if utm_data.get('utm_meta_campaign') else False
lead_data['x_studio_solar_timeline'] = get_or_create_utm('x_solar_timeline', solar_timeline, use_x_name=True) if solar_timeline else False
lead_data['x_studio_lead_next_step'] = get_or_create_utm('x_lead_next_step', lead_next_step, use_x_name=True) if lead_next_step else False

# Handle the many2one field for utm_campaign differently, since it likely points to a specific model, not just a name
utm_campaign_id = get_or_create_utm('utm.campaign', utm_data.get('utm_campaign')) if utm_data.get('utm_campaign') else False
lead_data['campaign_id'] = utm_campaign_id

lead_data['x_studio_ad_set_name'] = get_or_create_utm('x_utm.ad.set.name', utm_data.get('utm_ad_set_name'), use_x_name=True) if utm_data.get('utm_ad_set_name') else False
lead_data['x_studio_ad_name'] = get_or_create_utm('x_utm.ad.name', utm_data.get('utm_ad_name'), use_x_name=True) if utm_data.get('utm_ad_name') else False
lead_data['referred'] = utm_data.get('referral_code') if utm_data.get('referral_code') else False
lead_data['x_studio_form_name'] = utm_data.get('form_name') if utm_data.get('form_name') else False

env['crm.lead'].sudo().create(lead_data)

# ── Calculator leads (utm_source = 'Calculator') ───────────────────────────
# Maintained in the ExternalCalculator repo (odoo/calculator_emails); change it
# there and run install.py rather than editing it here.
#
# A lead that got an estimate is emailed that estimate in marketing's design:
# the "qualified" email when auto-qualification marked the lead Qualified, the
# "unqualified" one, with the reason, otherwise. Both are mail templates filled
# from ctx['calc'], built below from the figures the calculator page sent.
if utm_source == 'Calculator':
    try:
        new_lead = env['crm.lead'].sudo().search(
            [('partner_id', '=', customer.id)], limit=1, order='id desc'
        )
        # Format city: "Makati, Metro Manila, Philippines" -> "Metro Manila ~ Makati"
        raw_city = payload.get('city', '')
        if raw_city and ',' in raw_city:
            parts = [p.strip() for p in raw_city.split(',')]
            formatted_city = f'{parts[1]} ~ {parts[0]}' if len(parts) >= 2 else raw_city
        else:
            formatted_city = raw_city

        if utm_form_name and utm_form_name.startswith('Waitlist'):
            # Waitlist lead -- write city only, no estimate
            if new_lead:
                write_vals = {}
                if formatted_city:
                    write_vals['x_studio_installation_city'] = formatted_city
                    write_vals['city'] = formatted_city
                if utm_form_name == 'Waitlist - DQ Area':
                    area_dq_tag = env['crm.tag'].sudo().search([('name', '=', 'Area DQ')], limit=1)
                    if area_dq_tag:
                        write_vals['tag_ids'] = [(4, area_dq_tag.id)]
                if write_vals:
                    new_lead.write(write_vals)
                if formatted_city:
                    customer.write({'city': formatted_city})
        else:
            # Every figure is read as a number and every text is cut to length, so
            # nothing a visitor types can put markup into the lead or the email.
            def calc_num(key):
                try:
                    v = float(str(payload.get(key, '')).replace(',', ''))
                except Exception:
                    return None
                if v != v or abs(v) > 1e12:
                    return None
                return v

            def calc_text(key, limit):
                return str(payload.get(key) or '').strip()[:limit]

            def calc_int(value, default):
                try:
                    return int(float(value))
                except Exception:
                    return default

            PESO = '₱'

            def calc_peso(v):
                return f'{PESO}{int(round(v)):,}'

            n_kwp = calc_num('kwp_system')
            n_panels = calc_num('panel_count')
            n_bat = calc_num('battery_kwh') or 0
            n_bat_units = calc_num('battery_units') or 0
            n_bat_unit = calc_num('battery_unit_kwh') or 0
            n_cov = calc_num('coverage_pct')
            n_bill = calc_num('monthly_bill')
            n_sav = calc_num('monthly_savings')
            n_after = calc_num('bill_after')
            n_rto = calc_num('monthly_payment_rto')
            n_term = calc_num('rto_term_months')
            n_down = calc_num('rto_down_payment') or 0
            n_cash = calc_num('price_dp')
            n_payback = calc_num('payback_years')
            n_total = calc_num('savings_total')
            n_irr = calc_num('irr_pct')
            n_lcoe = calc_num('lcoe')
            n_infl = calc_num('rate_inflation_pct')

            # ── Internal note for sales ──
            lines = []
            if n_kwp:
                panels_txt = f' ({int(n_panels)} panels)' if n_panels else ''
                lines.append(f'<li><b>System Size:</b> {n_kwp:.2f} kWp Solar System{panels_txt}</li>')
            if n_bat:
                lines.append(f'<li><b>Included Battery:</b> {n_bat:g} kWh</li>')
            if n_cov is not None:
                lines.append(f'<li><b>Energy Coverage:</b> ~{n_cov:g}% of monthly consumption</li>')
            if n_sav is not None:
                lines.append(f'<li><b>Estimated Monthly Savings:</b> &#8369;{int(round(n_sav)):,}</li>')
            if n_rto:
                term_txt = f' for {int(n_term)} months' if n_term else ''
                lines.append(
                    f'<li><b>Rent-to-Own:</b> &#8369;{int(round(n_rto)):,}/month{term_txt}, '
                    f'&#8369;{int(round(n_down)):,} down payment</li>'
                )
            if n_cash:
                lines.append(f'<li><b>Cash Purchase Price:</b> &#8369;{int(round(n_cash)):,}</li>')
            calc_html = '<p><b>YOUR SOLAR ESTIMATE</b></p><ul>' + ''.join(lines) + '</ul>'

            if new_lead:
                write_vals = {'description': calc_html}
                if formatted_city:
                    write_vals['x_studio_installation_city'] = formatted_city
                    write_vals['city'] = formatted_city
                if utm_form_name == 'External Calculator - DQ Area':
                    area_dq_tag = env['crm.tag'].sudo().search([('name', '=', 'Area DQ')], limit=1)
                    if area_dq_tag:
                        write_vals['tag_ids'] = [(4, area_dq_tag.id)]
                new_lead.write(write_vals)
                if formatted_city:
                    customer.write({'city': formatted_city})

            # ── Estimate email ──
            needed = [n_kwp, n_panels, n_bill, n_sav, n_rto, n_term, n_cash, n_total, n_irr, n_lcoe, n_infl]
            have_estimate = (None not in needed) and n_kwp > 0 and n_panels > 0 and n_term > 0

            if new_lead and not new_lead.email_from:
                new_lead.message_post(
                    body="Calculator estimate email not sent: no email address.",
                    subtype_xmlid='mail.mt_note'
                )
            elif new_lead and not have_estimate:
                new_lead.message_post(
                    body="Calculator estimate email not sent: the calculator did not send the full estimate.",
                    subtype_xmlid='mail.mt_note'
                )
            elif new_lead:
                is_qualified = new_lead.x_studio_lead_status == 'Qualified'
                place = calc_text('location_label', 80) or formatted_city or 'your area'

                # Why the lead is not qualified, in the customer's words. Only the condo line is
                # marketing's own (from the design); every other reason gets the general line for now.
                dq_message = ''
                if not is_qualified:
                    if 'Condo' in new_lead.tag_ids.mapped('name'):
                        dq_message = "We don't install in condos yet, but we'll let you know if anything changes."
                    else:
                        dq_message = "We can't install at your home just yet, but we'll let you know if anything changes."

                # The visitor's answers, as the page worded them
                own_key = calc_text('own', 10).lower()
                if own_key not in ('house', 'rent', 'condo'):
                    own_key = 'condo' if str(type_of_home).strip().lower() == 'condo' else ('house' if own_home else 'rent')
                ownership = {'house': 'I own the house', 'rent': 'I rent it', 'condo': "It's a condo unit"}[own_key]
                usage = {
                    'day': 'Mostly daytime', 'evening': 'Mostly evening', 'even': 'About the same',
                }.get(calc_text('usage_pattern', 10).lower(), '-')
                goal = {
                    'value': 'Best value', 'bill': 'Lowest bill', 'payback': 'Quick payback', 'backup': 'Brownout backup',
                }.get(calc_text('goal', 10).lower(), '-')

                appliance_rows = []
                raw_appliances = payload.get('appliances')
                if isinstance(raw_appliances, list):
                    for item in raw_appliances[:12]:
                        if not isinstance(item, dict):
                            continue
                        item_name = str(item.get('name') or '').strip()[:60]
                        if not item_name:
                            continue
                        qty = max(1, calc_int(item.get('quantity'), 1))
                        days = calc_int(item.get('daysPerWeek'), 7)
                        on_time = str(item.get('onTime') or '').strip()[:10]
                        off_time = str(item.get('offTime') or '').strip()[:10]
                        if days >= 7:
                            days_txt = 'Daily'
                        elif days == 1:
                            days_txt = '1 day a week'
                        else:
                            days_txt = f'{days} days a week'
                        hours_txt = f'{on_time} - {off_time}, ' if on_time and off_time else ''
                        appliance_rows.append({
                            'label': f'{qty} unit/s of {item_name}',
                            'when': hours_txt + days_txt,
                        })

                if not n_bat:
                    battery_txt = ''
                elif n_bat_units >= 1 and n_bat_unit > 0:
                    battery_txt = f'{int(n_bat_units)} unit/s of {n_bat_unit:g} kWh'
                else:
                    battery_txt = f'{n_bat:g} kWh'

                if n_payback and n_payback > 0:
                    payback_num = f'{n_payback:.1f}'
                    if payback_num.endswith('.0'):
                        payback_num = payback_num[:-2]
                    payback_txt = payback_num + (' year' if payback_num == '1' else ' years')
                else:
                    payback_txt = '-'

                if n_after is None:
                    n_after = max(n_bill - n_sav, 0)

                calc = {
                    'first_name': str(first_name or '').strip()[:60],
                    'savings': calc_peso(n_sav),
                    'bill': calc_peso(n_bill),
                    'bill_after': calc_peso(n_after),
                    'kwp': f'{n_kwp:.2f}',
                    'panels': str(int(n_panels)),
                    'battery': battery_txt,
                    'payback': payback_txt,
                    'savings_25': f'{PESO}{n_total / 1000000:.1f}M' if n_total >= 1000000 else calc_peso(n_total),
                    'irr': f'{int(round(n_irr))}%',
                    'lcoe': f'{PESO}{n_lcoe:.2f}',
                    'inflation': f'{n_infl:g}%',
                    'rto_down': calc_peso(n_down),
                    'rto_monthly': calc_peso(n_rto),
                    'rto_term': str(int(n_term)),
                    'cash_price': calc_peso(n_cash),
                    'location': place,
                    'ownership': ownership,
                    'usage': usage,
                    'goal': goal,
                    'appliances': appliance_rows,
                    'dq_message': dq_message,
                }

                email_kind = 'qualified' if is_qualified else 'unqualified'
                template = env.ref('solviva_calculator.estimate_email_' + email_kind, raise_if_not_found=False)
                if not template:
                    new_lead.message_post(
                        body=f"Calculator estimate email not sent: the {email_kind} template is not installed.",
                        subtype_xmlid='mail.mt_note'
                    )
                else:
                    try:
                        template.sudo().with_context(calc=calc).send_mail(new_lead.id, force_send=True)
                        new_lead.message_post(
                            body=f"\U0001F4E9 Calculator estimate email ({email_kind}) sent to {new_lead.email_from}.",
                            subtype_xmlid='mail.mt_note'
                        )
                    except Exception as e:
                        new_lead.message_post(
                            body=f"Failed to send the calculator estimate email ({email_kind}): {str(e)}",
                            subtype_xmlid='mail.mt_note'
                        )
    except Exception as e:
        _logger.warning(f'Calculator field update failed: {e}')
