/**
 * Solviva Calculator — Cloudflare Worker Auth Gate
 *
 * Intercepts all traffic to solvivaenergy.com/calculator* and enforces
 * password authentication before proxying to the GitHub Pages origin.
 *
 * ── Required Worker Secrets (set once via Wrangler CLI) ────────────────────
 *
 *   wrangler secret put PASSWORD_HASH
 *     → paste the SHA-256 hex of your chosen password (lowercase, 64 chars)
 *     → generate it: echo -n "yourpassword" | sha256sum
 *
 *   wrangler secret put HMAC_SECRET
 *     → paste any long random string (32+ chars) used to sign session tokens
 *     → generate it: openssl rand -hex 32
 *
 *   wrangler secret put ORIGIN_URL
 *     → your GitHub Pages base URL, e.g. https://yourusername.github.io/repo-name
 *
 *   wrangler secret put ODOO_LEAD_WEBHOOK_URL
 *     → the PRODUCTION Odoo webhook (…/web/hook/<uuid>) that creates the lead
 *
 *   wrangler secret put ODOO_LEAD_WEBHOOK_URL_STAGING
 *     → the same webhook on Odoo STAGING
 *
 *   wrangler secret put GOOGLE_PLACES_API_KEY
 *     → the Google Maps key with "Places API (New)" enabled, used by the city
 *       field (/calculator/api/places/*). It is restricted in Google Cloud to
 *       the solvivaenergy.com referrer, which the Worker sends (PLACES_REFERER).
 *
 *   wrangler secret put ESTIMATE_API_URL
 *     → base URL of the Internal Calculator backend (InternalCalcBackEnd on
 *       Render), no trailing slash. /calculator/api/estimate asks it for every
 *       number the page shows, so the page prices exactly as the Internal
 *       Calculator does.
 *
 *   wrangler secret put PUBLIC_ESTIMATE_KEY
 *     → the same value as PUBLIC_ESTIMATE_KEY on that backend (its
 *       POST /api/public/estimate routes refuse any other caller).
 *
 * ── Odoo target ────────────────────────────────────────────────────────────
 *   ODOO_TARGET (plain var in wrangler.toml, "staging" or "production") picks
 *   which of the two webhook secrets /calculator/api/send-estimate posts to.
 *   Flip it to "production" at launch and run `npx wrangler deploy`.
 *
 * ── Session ────────────────────────────────────────────────────────────────
 *   Sessions last 8 hours. Cookie is HttpOnly + Secure + SameSite=Strict.
 *   Token is HMAC-SHA256 signed — cannot be forged without HMAC_SECRET.
 */

const COOKIE_NAME = "sv_calc_auth";
const SESSION_HOURS = 8;
const LOGIN_PATH = "/calculator/_login";
const CALC_PREFIX = "/calculator";
const SEND_ESTIMATE_PATH = "/calculator/api/send-estimate";
const HEALTH_PATH = "/calculator/api/health";
const PLACES_PREFIX = "/calculator/api/places/";
const ESTIMATE_PATH = "/calculator/api/estimate";
const GOOGLE_PLACES = "https://places.googleapis.com/v1/places";
// The Google key only accepts requests from this referrer.
const PLACES_REFERER = "https://solvivaenergy.com/calculator";

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    // ── Login form submission ──────────────────────────────────────────────
    if (request.method === "POST" && url.pathname === LOGIN_PATH) {
      return handleLogin(request, env, url);
    }

    // ── Redirect authenticated users away from the login page ──────────────
    // Without this, an authenticated user hitting GET /_login gets proxied to
    // GitHub Pages which has no such file → 404.
    if (url.pathname === LOGIN_PATH) {
      if (await isAuthenticated(request, env)) {
        const raw = url.searchParams.get("next") ?? "";
        const safePath =
          raw.startsWith(CALC_PREFIX) && !/\/\/|@/.test(raw)
            ? raw
            : CALC_PREFIX + "/";
        // Response.redirect requires an absolute URL in the Workers runtime
        const absoluteUrl = `${url.protocol}//${url.host}${safePath}`;
        return Response.redirect(absoluteUrl, 302);
      }
    }

    // ── API: submit calculator lead to Odoo CRM (no auth required) ──────────
    if (request.method === "POST" && url.pathname === SEND_ESTIMATE_PATH) {
      return handleSendEstimate(request, env, ctx);
    }

    // ── Health: which Odoo receives leads right now (creates nothing) ──────
    if (request.method === "GET" && url.pathname === HEALTH_PATH) {
      return new Response(
        JSON.stringify({
          ok: true,
          target: odooTarget(env),
          configured: Boolean(odooWebhookUrl(env)),
          places: Boolean(env.GOOGLE_PLACES_API_KEY),
          estimate: Boolean(env.ESTIMATE_API_URL && env.PUBLIC_ESTIMATE_KEY),
        }),
        {
          headers: {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
          },
        },
      );
    }

    // ── API: Google Places for the city field (signed-in visitors only) ────
    if (url.pathname.startsWith(PLACES_PREFIX)) {
      if (!(await isAuthenticated(request, env))) {
        return json({ ok: false, error: "unauthorized" }, 401);
      }
      return handlePlaces(
        request,
        env,
        url.pathname.slice(PLACES_PREFIX.length),
      );
    }

    // ── API: the estimate's numbers, from the Internal Calculator's engine ──
    // (signed-in visitors only)
    if (url.pathname === ESTIMATE_PATH) {
      if (!(await isAuthenticated(request, env))) {
        return json({ ok: false, error: "unauthorized" }, 401);
      }
      return handleEstimate(request, env);
    }

    // ── Auth check ────────────────────────────────────────────────────────
    if (!(await isAuthenticated(request, env))) {
      return renderLoginPage(false, url);
    }

    // ── Authenticated — proxy to GitHub Pages origin ──────────────────────
    return proxy(request, env);
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Estimate numbers → the Internal Calculator backend
//   POST /calculator/api/estimate  { common, scenarios: [{ id, … }] }
//     → { ok, engineVersion, generatedAt, catalog, results: [{ id, estimate | error }] }
// The page sends what the visitor answered and the systems it wants priced; the
// backend runs @solviva/calc-engine on the Internal Calculator's live
// parameters and answers customer-facing figures only (no costs). The key
// stays here; the visitor's address goes along so the backend can rate-limit
// per visitor instead of per Worker.
// Secrets: ESTIMATE_API_URL, PUBLIC_ESTIMATE_KEY.
// ─────────────────────────────────────────────────────────────────────────────

async function handleEstimate(request, env) {
  if (request.method !== "POST") {
    return json({ ok: false, error: "method not allowed" }, 405);
  }
  const base = String(env.ESTIMATE_API_URL ?? "").replace(/\/+$/, "");
  if (!base || !env.PUBLIC_ESTIMATE_KEY) {
    return json({ ok: false, error: "not configured" }, 503);
  }
  const body = await request.text();
  if (body.length > 20000) {
    return json({ ok: false, error: "request too large" }, 413);
  }
  let res;
  try {
    res = await fetch(`${base}/api/public/estimate/batch`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "x-estimate-key": env.PUBLIC_ESTIMATE_KEY,
        "x-estimate-client-ip": request.headers.get("CF-Connecting-IP") ?? "",
      },
      body,
    });
  } catch {
    return json({ ok: false, error: "upstream_error" }, 502);
  }
  const data = await res.json().catch(() => null);
  if (!res.ok || !data) {
    // 400 = the page sent something the engine refused; 429 = too many requests
    const status = res.status === 400 || res.status === 429 ? res.status : 502;
    return json({ ok: false, error: data?.error ?? `backend_${res.status}` }, status);
  }
  return json({ ok: true, ...data });
}

// ─────────────────────────────────────────────────────────────────────────────
// Send estimate → Odoo CRM webhook
// Secrets: ODOO_LEAD_WEBHOOK_URL (production), ODOO_LEAD_WEBHOOK_URL_STAGING
// Var:     ODOO_TARGET in wrangler.toml selects which one is used.
// ─────────────────────────────────────────────────────────────────────────────

/**
 * The city as Odoo's lead qualification reads it.
 *
 * Odoo's "Installation City" is the customer's city, and the auto-qualify
 * action checks it the moment the lead is created, against a fixed list:
 * "Metro Manila ~ <City>" for Metro Manila, the province name alone for the
 * other provinces we install in ("Quezon Province" for Quezon). Anything else
 * is tagged "Area DQ" and the lead is parked. The page sends "City, Province",
 * so a covered lead used to arrive as "Makati, Metro Manila" and was parked.
 *
 * - Metro Manila            → "Metro Manila ~ Makati"
 * - another covered province → "Cavite" (the city is not kept: Odoo's list has
 *   no "Province ~ City" entries outside Metro Manila; its own forms send the
 *   province the same way)
 * - outside the service area (the page sets continuedFromArea) → unchanged,
 *   so Odoo files it as "Province ~ City" and tags it Area DQ, as it should.
 */
const ODOO_PROVINCES = {
  cavite: "Cavite",
  laguna: "Laguna",
  batangas: "Batangas",
  rizal: "Rizal",
  bulacan: "Bulacan",
  pampanga: "Pampanga",
  quezon: "Quezon Province",
};
function odooCity(body) {
  const raw = String(body.city ?? "").trim();
  if (!raw || body.continuedFromArea || body.waitlistReason === "area") return raw;
  const parts = raw.split(",").map((s) => s.trim()).filter(Boolean);
  if (parts.length < 2) return raw;
  const city = parts[0];
  const province = parts[parts.length - 1].toLowerCase();
  if (province === "metro manila") return `Metro Manila ~ ${city}`;
  return ODOO_PROVINCES[province] ?? raw;
}

/** "staging" or "production" — anything other than "staging" means production. */
function odooTarget(env) {
  return String(env.ODOO_TARGET ?? "production").toLowerCase() === "staging"
    ? "staging"
    : "production";
}

function odooWebhookUrl(env) {
  return odooTarget(env) === "staging"
    ? env.ODOO_LEAD_WEBHOOK_URL_STAGING
    : env.ODOO_LEAD_WEBHOOK_URL;
}

async function handleSendEstimate(request, env, ctx) {
  const target = odooTarget(env);
  const webhookUrl = odooWebhookUrl(env);
  const webhookHost = webhookUrl ? new URL(webhookUrl).host : "";
  if (!webhookUrl) {
    console.error(
      `[send-estimate] no webhook secret set for ODOO_TARGET=${target}`,
    );
    return new Response(
      JSON.stringify({ ok: false, error: "not configured", target }),
      {
        status: 503,
        headers: { "Content-Type": "application/json" },
      },
    );
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return new Response(JSON.stringify({ ok: false, error: "invalid JSON" }), {
      status: 400,
      headers: { "Content-Type": "application/json" },
    });
  }

  // Required fields check
  const { email, firstName, phone } = body;
  if (!email || !firstName || !phone) {
    return new Response(
      JSON.stringify({ ok: false, error: "missing required fields" }),
      {
        status: 400,
        headers: { "Content-Type": "application/json" },
      },
    );
  }

  // Build the payload matching the existing Meta-to-CRM field schema
  const debugFingerprint = {
    email: body.email ?? "",
    city: body.city ?? "",
    propertyType: body.propertyType ?? "",
    installTimeline: body.installTimeline ?? "",
    homeOwnership: body.homeOwnership ?? "",
    purchaseMode: body.purchaseMode ?? "",
    packageType: body.packageType ?? "",
    waitlistReason: body.waitlistReason ?? "",
    continuedFromArea: !!body.continuedFromArea,
    continuedWithDQReason: body.continuedWithDQReason ?? "",
    webhookHost,
    target,
  };

  // Figures go to Odoo as numbers and nothing else: Odoo prints them in the
  // lead's notes and in the estimate email, so a figure is never free text.
  const num = (v) => {
    const n = Number(v);
    return v === "" || v == null || !Number.isFinite(n) ? "" : String(n);
  };
  const text = (v, max) => String(v ?? "").trim().slice(0, max);
  const appliances = (Array.isArray(body.appliances) ? body.appliances : [])
    .slice(0, 12)
    .map((a) => ({
      name: text(a?.name, 60),
      device: text(a?.device, 60),
      quantity: Number(num(a?.quantity)) || 1,
      onTime: text(a?.onTime, 10),
      offTime: text(a?.offTime, 10),
      daysPerWeek: Number(num(a?.daysPerWeek)) || 7,
    }));

  const payload = JSON.stringify({
    first_name: body.firstName ?? "",
    last_name: body.lastName ?? "",
    phone: body.phone ?? "",
    email: body.email ?? "",
    monthly_bill: String(body.monthlyBill ?? ""),
    city: odooCity(body),
    // The place as the visitor chose it ("Bacoor, Cavite"), for the estimate email
    location_label: text(body.city, 80),
    type_of_home: body.propertyType ?? "",
    solar_timeline: body.installTimeline ?? "",
    own_home: body.homeOwnership ?? "",
    lead_next_step: "Consultation",
    utm_source: "Calculator",
    utm_medium: "organic",
    utm_channel: "website",
    utm_form_name: body.waitlistReason
      ? body.waitlistReason === "area"
        ? "Waitlist - DQ Area"
        : body.waitlistReason === "bill"
          ? "Waitlist - Low Bill"
          : body.waitlistReason === "condo"
            ? "Waitlist - Condo"
            : body.waitlistReason === "renter" ||
                body.waitlistReason === "renter-low-bill"
              ? "Waitlist - Renter"
              : "Waitlist"
      : body.continuedFromArea
        ? "External Calculator - DQ Area"
        : "External Calculator",
    kwp_system: num(body.kwpLabel),
    battery_kwh: num(body.batteryKwh) || "0",
    coverage_pct: num(body.coveragePct),
    purchase_mode: text(body.purchaseMode, 20),
    price_rto: num(body.priceRTO),
    price_dp: num(body.priceDP),
    monthly_payment_rto: num(body.monthlyPaymentRTO) || "0",
    monthly_savings: num(body.monthlySavings) || "0",
    day_time_pct: num(body.dayTimePct) || "0",
    appliances,
    package_type: body.packageType ?? "",
    // What the estimate email prints besides the above (Odoo action 1199 fills
    // marketing's qualified / unqualified design with these)
    panel_count: num(body.panelCount),
    battery_units: num(body.batteryUnits),
    battery_unit_kwh: num(body.batteryUnitKwh),
    bill_after: num(body.billAfter),
    rto_term_months: num(body.termMonths),
    rto_down_payment: num(body.downPayment),
    payback_years: num(body.paybackYears),
    savings_total: num(body.savingsTotal),
    irr_pct: num(body.irrPct),
    lcoe: num(body.lcoe),
    rate_inflation_pct: num(body.inflationPct),
    own: text(body.own, 10),            // house | rent | condo
    usage_pattern: text(body.usage, 10), // day | evening | even
    goal: text(body.goal, 10),           // value | bill | payback | backup
    dq_reason: body.continuedWithDQReason ?? "",
    // Alternative packages — only populated when user selects Energy Independence
    alt1_kwp: String(body.alt1Kwp ?? ""),
    alt1_savings: String(body.alt1Savings ?? 0),
    alt1_coverage: String(body.alt1Coverage ?? 0),
    alt1_rto: String(body.alt1RTO ?? 0),
    alt1_dp: String(body.alt1DP ?? 0),
    alt2_kwp: String(body.alt2Kwp ?? ""),
    alt2_battery: String(body.alt2Battery ?? 0),
    alt2_savings: String(body.alt2Savings ?? 0),
    alt2_coverage: String(body.alt2Coverage ?? 0),
    alt2_rto: String(body.alt2RTO ?? 0),
    alt2_dp: String(body.alt2DP ?? 0),
  });

  // Await the Odoo webhook so failures are surfaced to the client.
  let odooRes;
  try {
    odooRes = await fetch(webhookUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "User-Agent": "SolvivaCalculator/1.0",
      },
      body: payload,
    });
  } catch (err) {
    console.error(`[send-estimate] Odoo webhook fetch failed: ${err}`);
    return new Response(
      JSON.stringify({ ok: false, error: "upstream_error", target }),
      { status: 502, headers: { "Content-Type": "application/json" } },
    );
  }

  if (!odooRes.ok) {
    const odooBody = await odooRes.text().catch(() => "");
    console.error(
      `[send-estimate] Odoo (${target}) webhook returned ${odooRes.status}: ${odooBody.slice(0, 500)}`,
    );
    console.error(
      `[send-estimate] request fingerprint: ${JSON.stringify(debugFingerprint)}`,
    );
    return new Response(
      JSON.stringify({ ok: false, error: `odoo_${odooRes.status}`, target }),
      { status: 502, headers: { "Content-Type": "application/json" } },
    );
  }

  // `target` tells the page which Odoo received the lead (shown during UAT).
  return new Response(JSON.stringify({ ok: true, target }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

// ─────────────────────────────────────────────────────────────────────────────
// Google Places (New) for the city field
// Secret: GOOGLE_PLACES_API_KEY. The key stays here; the page never sees it.
//
//   POST /calculator/api/places/autocomplete  { input, session }
//     → { ok, suggestions: [{ placeId, text, main, secondary }] }
//   POST /calculator/api/places/details       { placeId, session }
//     → { ok, city, province, region }   (from the place's address components)
//
// `session` is the Places session token: the page sends the same one for every
// keystroke and for the details call that ends the search, so Google bills the
// whole search as one session.
// ─────────────────────────────────────────────────────────────────────────────

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

async function handlePlaces(request, env, action) {
  if (request.method !== "POST") {
    return json({ ok: false, error: "method not allowed" }, 405);
  }
  const key = env.GOOGLE_PLACES_API_KEY;
  if (!key) return json({ ok: false, error: "not configured" }, 503);

  let body;
  try {
    body = await request.json();
  } catch {
    return json({ ok: false, error: "invalid JSON" }, 400);
  }
  const session = /^[A-Za-z0-9_-]{8,64}$/.test(body.session ?? "")
    ? body.session
    : undefined;
  const headers = { "X-Goog-Api-Key": key, Referer: PLACES_REFERER };

  let res;
  try {
    if (action === "autocomplete") {
      const input = String(body.input ?? "").trim().slice(0, 120);
      if (input.length < 2) return json({ ok: true, suggestions: [] });
      res = await fetch(`${GOOGLE_PLACES}:autocomplete`, {
        method: "POST",
        headers: { ...headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          input,
          sessionToken: session,
          languageCode: "en",
          regionCode: "ph",
          includedRegionCodes: ["ph"],
          includedPrimaryTypes: ["geocode"],
          // Prefer the service area (Greater Manila, CALABARZON, Central Luzon)
          locationBias: {
            rectangle: {
              low: { latitude: 13.3, longitude: 120.3 },
              high: { latitude: 15.2, longitude: 122.5 },
            },
          },
        }),
      });
    } else if (action === "details") {
      const placeId = String(body.placeId ?? "");
      if (!/^[A-Za-z0-9_-]{10,300}$/.test(placeId)) {
        return json({ ok: false, error: "invalid placeId" }, 400);
      }
      const qs = new URLSearchParams({ languageCode: "en", regionCode: "ph" });
      if (session) qs.set("sessionToken", session);
      res = await fetch(`${GOOGLE_PLACES}/${placeId}?${qs}`, {
        headers: { ...headers, "X-Goog-FieldMask": "addressComponents" },
      });
    } else {
      return json({ ok: false, error: "not found" }, 404);
    }
  } catch (err) {
    console.error(`[places] ${action} fetch failed: ${err}`);
    return json({ ok: false, error: "upstream_error" }, 502);
  }

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    console.error(
      `[places] ${action} returned ${res.status}: ${data.error?.message ?? ""}`,
    );
    return json({ ok: false, error: `google_${res.status}` }, 502);
  }

  if (action === "autocomplete") {
    const suggestions = (data.suggestions ?? [])
      .filter((s) => s.placePrediction)
      .map(({ placePrediction: p }) => ({
        placeId: p.placeId,
        text: p.text?.text ?? "",
        main: p.structuredFormat?.mainText?.text ?? p.text?.text ?? "",
        secondary: p.structuredFormat?.secondaryText?.text ?? "",
      }));
    return json({ ok: true, suggestions });
  }

  // Details: city = locality; province = admin level 2 (Metro Manila has none,
  // it is the level-1 region); region = admin level 1.
  const part = (type) =>
    (data.addressComponents ?? []).find((c) => c.types?.includes(type))
      ?.longText ?? "";
  return json({
    ok: true,
    city: part("locality") || part("administrative_area_level_3"),
    province: part("administrative_area_level_2"),
    region: part("administrative_area_level_1"),
  });
}

// ─────────────────────────────────────────────────────────────────────────────
// Login handler
// ─────────────────────────────────────────────────────────────────────────────

async function handleLogin(request, env, url) {
  let formData;
  try {
    formData = await request.formData();
  } catch {
    return new Response("Bad request", { status: 400 });
  }

  const password = (formData.get("password") ?? "").toString();
  const inputHash = await sha256hex(password);

  // Constant-time comparison — prevents timing-based password enumeration
  if (!timingSafeEqual(inputHash, (env.PASSWORD_HASH ?? "").toLowerCase())) {
    return renderLoginPage(true, url);
  }

  const expires = Date.now() + SESSION_HOURS * 3_600_000;
  const token = await signToken(String(expires), env.HMAC_SECRET);
  const cookie = [
    `${COOKIE_NAME}=${token}`,
    `Path=${CALC_PREFIX}`,
    "HttpOnly",
    "Secure",
    "SameSite=Strict",
    `Max-Age=${SESSION_HOURS * 3600}`,
  ].join("; ");

  // Validate the `next` redirect — only allow paths within /calculator
  const raw = url.searchParams.get("next") ?? "";
  const safe =
    raw.startsWith(CALC_PREFIX) && !/\/\/|@/.test(raw) ? raw : CALC_PREFIX;

  return new Response(null, {
    status: 302,
    headers: { Location: safe, "Set-Cookie": cookie },
  });
}

// ─────────────────────────────────────────────────────────────────────────────
// Auth check
// ─────────────────────────────────────────────────────────────────────────────

async function isAuthenticated(request, env) {
  const token = getCookie(request, COOKIE_NAME);
  if (!token) return false;
  return verifyToken(token, env.HMAC_SECRET);
}

// ─────────────────────────────────────────────────────────────────────────────
// Proxy to GitHub Pages origin
// ─────────────────────────────────────────────────────────────────────────────

async function proxy(request, env) {
  const url = new URL(request.url);
  // Strip /calculator prefix when forwarding — GitHub Pages serves from its root
  const path = url.pathname.replace(/^\/calculator\/?/, "/") + url.search;
  const target = (env.ORIGIN_URL ?? "").replace(/\/$/, "") + path;

  const headers = new Headers(request.headers);
  // Never forward the auth cookie to the upstream origin
  headers.delete("cookie");

  const init = { method: request.method, headers };
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = request.body;
  }

  return fetch(target, init);
}

// ─────────────────────────────────────────────────────────────────────────────
// Token helpers — HMAC-SHA256 via Web Crypto (available in Workers runtime)
// Token format:  encodeURIComponent(`${expiresMs}.${hmacHex}`)
// ─────────────────────────────────────────────────────────────────────────────

async function importHmacKey(secret) {
  return crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

async function signToken(payload, secret) {
  const key = await importHmacKey(secret);
  const sigBuf = await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode(payload),
  );
  const sigHex = uint8ToHex(new Uint8Array(sigBuf));
  return encodeURIComponent(`${payload}.${sigHex}`);
}

async function verifyToken(rawToken, secret) {
  let token;
  try {
    token = decodeURIComponent(rawToken);
  } catch {
    return false;
  }

  const dot = token.lastIndexOf(".");
  if (dot === -1) return false;

  const payload = token.slice(0, dot);
  const sigHex = token.slice(dot + 1);

  // Reject expired sessions
  const expires = Number(payload);
  if (!Number.isFinite(expires) || Date.now() > expires) return false;

  // Verify HMAC signature
  const key = await importHmacKey(secret);
  const expectedBuf = await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode(payload),
  );
  const expectedHex = uint8ToHex(new Uint8Array(expectedBuf));

  return timingSafeEqual(sigHex, expectedHex);
}

// ─────────────────────────────────────────────────────────────────────────────
// Utility helpers
// ─────────────────────────────────────────────────────────────────────────────

async function sha256hex(text) {
  const buf = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(text),
  );
  return uint8ToHex(new Uint8Array(buf));
}

function uint8ToHex(arr) {
  return [...arr].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Constant-time string comparison — prevents timing attacks */
function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function getCookie(request, name) {
  const header = request.headers.get("cookie") ?? "";
  for (const part of header.split(";")) {
    const eq = part.indexOf("=");
    if (eq === -1) continue;
    const k = part.slice(0, eq).trim();
    if (k === name) return part.slice(eq + 1).trim();
  }
  return null;
}

// ─────────────────────────────────────────────────────────────────────────────
// Login page — Solviva brand colors (#d2ff1e / #1f522b)
// ─────────────────────────────────────────────────────────────────────────────

function renderLoginPage(wrongPassword, url) {
  const next = encodeURIComponent(url.pathname + url.search);

  const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Solviva Calculator — Access Required</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100dvh;
      display: flex;
      align-items: center;
      justify-content: center;
      background: #1f522b;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    }
    .card {
      background: #ffffff;
      border-radius: 16px;
      padding: 2.5rem 2rem;
      width: 100%;
      max-width: 380px;
      box-shadow: 0 8px 40px rgba(0, 0, 0, 0.3);
    }
    .logo { text-align: center; margin-bottom: 1.75rem; }
    .logo img { height: 40px; width: auto; }
    h1 {
      font-size: 1.125rem;
      font-weight: 600;
      color: #1f522b;
      text-align: center;
      margin-bottom: 1.5rem;
    }
    label {
      display: block;
      font-size: 0.8125rem;
      font-weight: 500;
      color: #374151;
      margin-bottom: 0.375rem;
    }
    input[type="password"] {
      width: 100%;
      padding: 0.625rem 0.875rem;
      border: 1.5px solid #d1d5db;
      border-radius: 8px;
      font-size: 1rem;
      outline: none;
      transition: border-color 0.15s;
    }
    input[type="password"]:focus { border-color: #1f522b; }
    .error {
      margin-top: 0.5rem;
      font-size: 0.8125rem;
      color: #dc2626;
    }
    button {
      margin-top: 1.25rem;
      width: 100%;
      padding: 0.75rem;
      background: #d2ff1e;
      color: #1f522b;
      font-weight: 700;
      font-size: 1rem;
      border: none;
      border-radius: 8px;
      cursor: pointer;
      transition: opacity 0.15s;
    }
    button:hover { opacity: 0.85; }
  </style>
</head>
<body>
  <div class="card">
    <div class="logo">
      <img src="data:image/webp;base64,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" alt="Solviva" />
    </div>
    <h1>Enter Access Password</h1>
    <form method="POST" action="${LOGIN_PATH}?next=${next}">
      <label for="pw">Password</label>
      <input id="pw" type="password" name="password" autofocus autocomplete="current-password" required />
      ${wrongPassword ? '<p class="error">Incorrect password. Please try again.</p>' : ""}
      <button type="submit">Continue</button>
    </form>
  </div>
</body>
</html>`;

  return new Response(html, {
    status: wrongPassword ? 401 : 200,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}
