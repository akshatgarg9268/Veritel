# app.py
from flask import (
    Flask, request, jsonify, render_template,
    redirect, url_for, send_from_directory, session, Response
)
from flask_cors import CORS
from jinja2 import TemplateNotFound
import logging, threading, webbrowser, os, uuid
from datetime import datetime, timedelta
import pymysql  # <-- ADDED
import chatbot


# Optional: server-side verification of Firebase ID tokens for session cookies
_FB_ADMIN_READY = False
try:
    from firebase_admin import auth as fb_auth, initialize_app as fb_init
    fb_init()  # reads GOOGLE_APPLICATION_CREDENTIALS if set
    _FB_ADMIN_READY = True
except Exception:
    # It's fine if you don't need server sessions; front-end OTP still works
    pass

# Optional: proxy to an existing backend (e.g., your Java/Spring service)
SPRING_API_BASE = os.environ.get("SPRING_API_BASE")  # e.g. http://localhost:8080
TIMEOUT = 10

# -----------------------------------------------------------------------------
# Flask app setup
# -----------------------------------------------------------------------------
app = Flask(
    __name__,
    template_folder="templates",
    static_folder="static"
)

# Secret key for session cookies (set a strong secret in production)
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", "admin")

# CORS for local dev; allows cookies for session endpoints
CORS(
    app,
    supports_credentials=True,
    resources={r"/api/*": {"origins": [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5000",
        "http://127.0.0.1:5000"
    ]}}
)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger("veritel")

# -----------------------------------------------------------------------------
# MySQL helper (DB-backed dashboard)
# -----------------------------------------------------------------------------
def _db():
    return pymysql.connect(
        host=os.getenv("VERITEL_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("VERITEL_DB_PORT", "3306")),
        user=os.getenv("VERITEL_DB_USER", "root"),
        password=os.getenv("VERITEL_DB_PASS", ""),
        database=os.getenv("VERITEL_DB_NAME", "Veritel"),
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )

# -----------------------------------------------------------------------------
# Light proxy helpers (used only if SPRING_API_BASE is defined)
# -----------------------------------------------------------------------------
def _proxy_available():
    return bool(SPRING_API_BASE)

def _proxy_url(path: str) -> str:
    base = SPRING_API_BASE.rstrip("/")
    return f"{base}{path}"

def _proxy_response(method: str, path: str, **kw) -> Response:
    """
    Forward to external API and return a Flask Response preserving status & body.
    Use this in proxied branches so 4xx/5xx from backend are not masked.
    """
    import requests
    url = _proxy_url(path)
    resp = requests.request(method, url, timeout=TIMEOUT, **kw)
    content_type = resp.headers.get("Content-Type", "application/json; charset=utf-8")
    return Response(response=resp.content, status=resp.status_code, content_type=content_type)

# -----------------------------------------------------------------------------
# In-memory mock stores (used when not proxying)
# -----------------------------------------------------------------------------
_MOCK = {
    "plans": [
        {"planId": "P199", "planName": "₹199 - 1.5GB/day (28d)", "price": 199, "validity_days": 28},
        {"planId": "P399", "planName": "₹399 - 2.5GB/day (56d)", "price": 399, "validity_days": 56},
        {"planId": "P699", "planName": "₹699 - 2GB/day (84d)",   "price": 699, "validity_days": 84},
        {"planId": "P999", "planName": "₹999 - 3GB/day (84d)",   "price": 999, "validity_days": 84},
    ],
    "roaming_coverage": [
        # region: americas, europe, apac, mea
        {"country":"United States", "region":"americas", "flag":"🇺🇸",
         "partners":["AT&T","T-Mobile"], "bands":"n41/n71", "tech":"4G / 5G NSA",
         "notes":"Great 5G in cities; rural varies"},
        {"country":"United Kingdom", "region":"europe", "flag":"🇬🇧",
         "partners":["EE","O2","Vodafone"], "bands":"n78", "tech":"4G / 5G NSA",
         "notes":"Strong national coverage"},
        {"country":"United Arab Emirates", "region":"mea", "flag":"🇦🇪",
         "partners":["Etisalat","Du"], "bands":"n78", "tech":"4G / 5G SA/NSA",
         "notes":"Excellent 5G in Dubai/Abu Dhabi"},
        {"country":"Germany", "region":"europe", "flag":"🇩🇪",
         "partners":["Deutsche Telekom","Vodafone","O2"], "bands":"n78", "tech":"4G / 5G NSA",
         "notes":"Reliable; 5G strongest in major cities"},
        {"country":"Japan", "region":"apac", "flag":"🇯🇵",
         "partners":["NTT Docomo","KDDI","SoftBank"], "bands":"n77/n78", "tech":"4G / 5G SA/NSA",
         "notes":"Dense urban 5G"},
        {"country":"Australia", "region":"apac", "flag":"🇦🇺",
         "partners":["Telstra","Optus","Vodafone"], "bands":"n78", "tech":"4G / 5G NSA",
         "notes":"Great metro 5G; remote 4G-only"},
        {"country":"Singapore", "region":"apac", "flag":"🇸🇬",
         "partners":["Singtel","M1","StarHub"], "bands":"n78", "tech":"4G / 5G SA/NSA",
         "notes":"City-wide 5G"},
        {"country":"Canada", "region":"americas", "flag":"🇨🇦",
         "partners":["Rogers","Bell","Telus"], "bands":"n66/n78", "tech":"4G / 5G NSA",
         "notes":"Strong urban; mountains vary"},
        {"country":"France", "region":"europe", "flag":"🇫🇷",
         "partners":["Orange","SFR","Bouygues","Free"], "bands":"n78", "tech":"4G / 5G NSA",
         "notes":"Good footprint; some rural 4G"},
        {"country":"South Africa", "region":"mea", "flag":"🇿🇦",
         "partners":["Vodacom","MTN"], "bands":"n78", "tech":"4G / 5G NSA",
         "notes":"Stable 4G nationwide; 5G in cores"}
    ],

    "tickets": [],        # {id, ticket_number, mobile_number, category, priority, subject, description, status, created_at}
    "sim_orders": [],     # {sim_id, msisdn?, full_name, plan_id, sim_type, address_line1, status, created_at}
    "mnp": [],            # {mnp_id, msisdn, current_operator, upc_code, selected_plan_id, address_line1, status, created_at}
    "recharges": [],      # {recharge_id, msisdn, plan_id, amount, payment_method, payment_ref, status, created_at}
    "bills": {},          # keyed by msisdn -> {bill_id, plan_charges, additional_usage, gst, total, due_date}
    "sales_leads": []     # {lead_id, ref_number, name, email, need, message, ...}
}

def _now_iso():
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"

def _mk_id(prefix):
    import secrets
    return f"{prefix}_{secrets.token_hex(5)}"

# Seed a sample bill so the UI has something to show
def _seed_bill(msisdn="+911234567890"):
    if msisdn not in _MOCK["bills"]:
        plan = 699
        usage = 89
        gst = round((plan + usage) * 0.18)
        total = plan + usage + gst
        due = (datetime.utcnow() + timedelta(days=5)).strftime("%b %d, %Y")
        _MOCK["bills"][msisdn] = {
            "bill_id": _mk_id("BILL"),
            "plan_charges": plan,
            "additional_usage": usage,
            "gst": gst,
            "total": total,
            "due_date": due
        }
_seed_bill()

# -----------------------------------------------------------------------------
# Pages
# -----------------------------------------------------------------------------
@app.route("/")
def root():
    # Land on Support by default
    return redirect(url_for("support"))

@app.route("/home")
def home():
    return redirect(url_for("landing"))

@app.route("/index")
def index():
    return redirect(url_for("landing"))

@app.route("/support")
def support():
    return render_template("support.html")

@app.route("/landing")
def landing():
    return render_template("landing_page.html")

@app.route("/plans")
def plans():
    return render_template("plans.html")

@app.route("/services")
def services():
    return render_template("services.html")

@app.route("/business")
def business():
    return render_template("business.html")

@app.route("/recharge")
def recharge():
    return render_template("recharge.html")

@app.route("/account")
def account():
    return render_template("account.html")

@app.route("/login")
def login():
    return render_template("login.html")

@app.route("/notifications")
def notifications():
    return render_template("notifications.html")

def _render_if_exists(template_name, fallback_endpoint="support"):
    try:
        return render_template(template_name)
    except TemplateNotFound:
        log.warning("Template %s not found; redirecting to /%s",
                    template_name, fallback_endpoint)
        return redirect(url_for(fallback_endpoint))

@app.route("/bill")
def bill():
    return _render_if_exists("bill.html")

@app.route("/mnp-port")
def mnp_port():
    return _render_if_exists("mnp_port.html")

@app.route("/sim")
def sim():
    return _render_if_exists("sim.html")

@app.route("/track")
def track():
    return _render_if_exists("track.html")

@app.route("/roaming-coverage")
def roaming_coverage():
    return _render_if_exists("roaming-coverage.html")

# -----------------------------------------------------------------------------
# Chatbot
# -----------------------------------------------------------------------------

@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    message = data.get("message", "").strip()
    if not message:
        return jsonify(error="message is required"), 400
    response = chatbot.handle_message(message)
    return jsonify({"response": response})

# -----------------------------------------------------------------------------
# Health & assets
# -----------------------------------------------------------------------------
@app.route("/favicon.ico")
def favicon():
    return send_from_directory(app.static_folder, "favicon.ico", mimetype="image/x-icon")

@app.route("/healthz")
@app.route("/api/health")
def healthz():
    return jsonify(status="ok", time=_now_iso(), proxy=bool(SPRING_API_BASE))

# -----------------------------------------------------------------------------
# (Optional) Firebase session endpoints for OTP flow
# -----------------------------------------------------------------------------
@app.route("/api/session/login", methods=["POST"])
def api_session_login():
    """
    Accepts a Firebase ID token from the front-end and creates a Flask session.
    Body: { "id_token": "<Firebase ID token>" }
    """
    data = request.get_json(silent=True) or {}
    id_token = data.get("id_token")
    if not id_token:
        return jsonify(error="id_token required"), 400
    if not _FB_ADMIN_READY:
        return jsonify(error="server_auth_not_configured"), 501
    try:
        decoded = fb_auth.verify_id_token(id_token)
        session["uid"] = decoded.get("uid")
        session["phone_number"] = decoded.get("phone_number")
        session["email"] = decoded.get("email")
        session["auth_provider"] = "firebase_phone"
        return jsonify(ok=True, uid=session["uid"])
    except Exception as e:
        log.exception("ID token verification failed")
        return jsonify(error="invalid_id_token", detail=str(e)), 401

@app.route("/api/session/logout", methods=["POST"])
def api_session_logout():
    session.clear()
    return jsonify(ok=True)

# -----------------------------------------------------------------------------
# API: Plans
# -----------------------------------------------------------------------------
@app.route("/api/plans", methods=["GET"])
def api_get_plans():
    if _proxy_available():
        try:
            return _proxy_response("GET", "/api/plans")
        except Exception as e:
            log.error("Proxy /api/plans failed: %s", e)
            return jsonify(error=str(e)), 502
    return jsonify(_MOCK["plans"])

# -----------------------------------------------------------------------------
# API: Support Tickets
# -----------------------------------------------------------------------------
@app.route("/api/support-tickets", methods=["POST"])
def api_create_ticket():
    data = request.get_json(silent=True) or {}

    # --- alias mobile_number -> msisdn for compatibility with Spring ---
    if "msisdn" not in data and "mobile_number" in data:
        data["msisdn"] = data["mobile_number"]

    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/support-tickets", json=data)
        except Exception as e:
            log.error("Proxy /api/support-tickets failed: %s", e)
            return jsonify(error=str(e)), 502

    # mock mode: accept either key
    msisdn = data.get("msisdn") or data.get("mobile_number")
    subject = data.get("subject")
    desc = data.get("description")
    if not msisdn or not subject or not desc:
        return jsonify(error="msisdn (or mobile_number), subject, description required"), 400

    ticket = {
        "id": _mk_id("TCKT"),
        "ticket_number": str(100000 + len(_MOCK["tickets"])),
        "mobile_number": msisdn,
        "category": data.get("category") or "other",
        "priority": data.get("priority") or "medium",
        "subject": subject,
        "description": desc,
        "status": "open",
        "created_at": _now_iso()
    }
    _MOCK["tickets"].append(ticket)
    # Return the minimal shape your UI reads
    return jsonify({
        "ticket_number": ticket["ticket_number"],
        "status": ticket["status"],
        "created_at": ticket["created_at"]
    }), 201

# -----------------------------------------------------------------------------
# API: SIM Orders
# -----------------------------------------------------------------------------
@app.route("/api/sim-orders", methods=["POST"])
def api_sim_orders():
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/sim-orders", json=data)
        except Exception as e:
            log.error("Proxy /api/sim-orders failed: %s", e)
            return jsonify(error=str(e)), 502

    if not data.get("full_name") or not data.get("address_line1") or not data.get("sim_type"):
        return jsonify(error="full_name, address_line1, sim_type required"), 400

    sim = {
        "sim_id": _mk_id("SIM"),
        "iccid": f"8991{uuid.uuid4().hex[:14]}",
        "full_name": data.get("full_name"),
        "plan_id": data.get("plan_id"),
        "sim_type": data.get("sim_type"),
        "address_line1": data.get("address_line1"),
        "status": "processing",
        "created_at": _now_iso()
    }
    _MOCK["sim_orders"].append(sim)
    return jsonify(sim), 201

# -----------------------------------------------------------------------------
# API: MNP (Port-in) Requests
# -----------------------------------------------------------------------------
@app.route("/api/mnp-requests", methods=["POST"])
def api_mnp_requests():
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/mnp-requests", json=data)
        except Exception as e:
            log.error("Proxy /api/mnp-requests failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = data.get("msisdn")
    upc = data.get("upc_code")
    plan_id = data.get("selected_plan_id")
    addr = data.get("address_line1")
    if not msisdn or not upc or len(upc) != 8 or not plan_id or not addr:
        return jsonify(error="msisdn, 8-digit upc_code, selected_plan_id, address_line1 required"), 400

    req = {
        "mnp_id": _mk_id("MNP"),
        "request_number": str(200000 + len(_MOCK["mnp"])),
        "msisdn": msisdn,
        "current_operator": data.get("current_operator"),
        "upc_code": upc,
        "selected_plan_id": plan_id,
        "address_line1": addr,
        "status": "submitted",
        "created_at": _now_iso()
    }
    _MOCK["mnp"].append(req)
    return jsonify(req), 201

# -----------------------------------------------------------------------------
# API: Recharges (mock create)
# -----------------------------------------------------------------------------
@app.route("/api/recharges", methods=["POST"])
def api_recharges():
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/recharges", json=data)
        except Exception as e:
            log.error("Proxy /api/recharges failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = data.get("msisdn")
    plan_id = data.get("plan_id")
    if not msisdn or not plan_id:
        return jsonify(error="msisdn and plan_id required"), 400

    # amount derive from plan if not provided
    amount = data.get("amount")
    if amount is None:
        plan = next((p for p in _MOCK["plans"] if p["planId"] == plan_id), None)
        amount = (plan or {}).get("price", 0)

    rec = {
        "recharge_id": _mk_id("RCG"),
        "msisdn": msisdn,
        "plan_id": plan_id,
        "amount": amount,
        "payment_method": data.get("payment_method") or "upi",
        "payment_ref": _mk_id("PAY"),
        "status": "initiated",
        "created_at": _now_iso()
    }
    _MOCK["recharges"].append(rec)
    return jsonify(rec), 201

# -----------------------------------------------------------------------------
# API: Bill summary & payments (mock/optional proxy)
# -----------------------------------------------------------------------------
@app.route("/api/bill/summary", methods=["GET"])
def api_bill_summary():
    if _proxy_available():
        try:
            q = {}
            if request.args.get("msisdn"):
                q["msisdn"] = request.args["msisdn"]
            return _proxy_response("GET", "/api/bill/summary", params=q)
        except Exception as e:
            log.error("Proxy /api/bill/summary failed: %s", e)
            return jsonify(error=str(e)), 502

    # mock — get by msisdn if provided, else default sample
    msisdn = request.args.get("msisdn", "+911234567890")
    bill = _MOCK["bills"].get(msisdn)
    if not bill:
        _seed_bill(msisdn)
        bill = _MOCK["bills"][msisdn]
    return jsonify(bill)

@app.route("/api/bill-payments", methods=["POST"])
def api_bill_payments():
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/bill-payments", json=data)
        except Exception as e:
            log.error("Proxy /api/bill-payments failed: %s", e)
            return jsonify(error=str(e)), 502

    amount = data.get("amount")
    try:
        if amount is None or float(amount) <= 0:
            return jsonify(error="positive amount required"), 400
    except Exception:
        return jsonify(error="amount must be numeric"), 400

    payment = {
        "id": _mk_id("BILLPAY"),
        "status": "success",
        "payment_ref": _mk_id("PAY"),
        "processed_at": _now_iso()
    }
    return jsonify(payment), 201

# -----------------------------------------------------------------------------
# API: Combined tracking (tickets + sim + mnp + recharges)
# -----------------------------------------------------------------------------
@app.route("/api/requests", methods=["GET"])
def api_requests():
    """
    Returns a combined list of user requests.
    Supports ?msisdn= filter (when using mock data).
    """
    if _proxy_available():
        try:
            params = {}
            if "msisdn" in request.args:
                params["msisdn"] = request.args["msisdn"]
            return _proxy_response("GET", "/api/requests", params=params)
        except Exception as e:
            log.error("Proxy /api/requests failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = (request.args.get("msisdn") or "").strip()
    items = []

    # Tickets
    for t in _MOCK["tickets"]:
        if msisdn and t.get("mobile_number") != msisdn:
            continue
        items.append({
            "type": "ticket",
            "ref": t.get("ticket_number"),
            "status": t.get("status"),
            "created_at": t.get("created_at")
        })

    # SIM orders
    for s in _MOCK["sim_orders"]:
        items.append({
            "type": "sim-order",
            "ref": s.get("sim_id"),
            "status": s.get("status"),
            "created_at": s.get("created_at")
        })

    # MNP
    for m in _MOCK["mnp"]:
        if msisdn and m.get("msisdn") != msisdn:
            continue
        items.append({
            "type": "mnp",
            "ref": m.get("request_number") or m.get("mnp_id"),
            "status": m.get("status"),
            "created_at": m.get("created_at")
        })

    # Recharges
    for r in _MOCK["recharges"]:
        if msisdn and r.get("msisdn") != msisdn:
            continue
        items.append({
            "type": "recharge",
            "ref": r.get("payment_ref") or r.get("recharge_id"),
            "status": r.get("status"),
            "created_at": r.get("created_at")
        })

    # Sort newest first
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return jsonify(items)

# -----------------------------------------------------------------------------
# API: Leads / Service Requests (Services page)
# -----------------------------------------------------------------------------
@app.route("/api/leads", methods=["POST", "GET"])
def api_leads():
    if request.method == "GET":
        if _proxy_available():
            try:
                params = {}
                if "msisdn" in request.args:
                    params["msisdn"] = request.args["msisdn"]
                return _proxy_response("GET", "/api/leads", params=params)
            except Exception as e:
                log.error("Proxy GET /api/leads failed: %s", e)
                return jsonify(error=str(e)), 502
        # mock list
        return jsonify(_MOCK.get("leads", []))

    # POST
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/leads", json=data)
        except Exception as e:
            log.error("Proxy POST /api/leads failed: %s", e)
            return jsonify(error=str(e)), 502

    # mock create
    _MOCK.setdefault("leads", [])
    if not data.get("request_type") or not data.get("full_name"):
        return jsonify(error="request_type and full_name required"), 400
    import secrets, datetime as _dt
    ref = "SRQ" + str(100000 + len(_MOCK["leads"]))
    rec = {**data,
           "request_id": secrets.token_hex(4),
           "ref_number": ref,
           "status": "new",
           "created_at": _dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"}
    _MOCK["leads"].append(rec)
    return jsonify({"request_id": rec["request_id"], "ref_number": ref, "status": "new", "created_at": rec["created_at"]}), 201

# -----------------------------------------------------------------------------
# API: Availability (proxy to Spring, mock fallback)
# -----------------------------------------------------------------------------
@app.route("/api/availability", methods=["POST","GET"])
def api_availability():
    if request.method == "GET":
        # forward query params if proxying
        if _proxy_available():
            try:
                params = {}
                if "pincode" in request.args: params["pincode"] = request.args["pincode"]
                if "service" in request.args: params["service"] = request.args["service"]
                return _proxy_response("GET", "/api/availability", params=params)
            except Exception as e:
                log.error("Proxy GET /api/availability failed: %s", e)
                return jsonify(error=str(e)), 502
        # mock GET
        pin = request.args.get("pincode","")
        available = pin.endswith(("0","2","4","6","8"))
        return jsonify({
            "available": available, "service": request.args.get("service","broadband"),
            "pincode": pin, "status": "available" if available else "planned",
            "eta_weeks": None if available else 6,
            "message": "demo mock"
        })

    # POST
    data = request.get_json(silent=True) or {}
    if _proxy_available():
        try:
            return _proxy_response("POST", "/api/availability", json=data)
        except Exception as e:
            log.error("Proxy POST /api/availability failed: %s", e)
            return jsonify(error=str(e)), 502

    # mock POST
    pin = (data.get("pincode") or "")
    available = pin.endswith(("0","2","4","6","8"))
    return jsonify({
        "available": available, "service": data.get("service","broadband"),
        "pincode": pin, "status": "available" if available else "planned",
        "eta_weeks": None if available else 6,
        "message": "demo mock",
        "ref_number": "AVB000001"
    })

@app.route("/api/roaming/coverage", methods=["GET"])
def api_roaming_coverage():
    """
    Returns roaming coverage list from mock or proxied backend.
    Optional filters: ?region=apac|europe|americas|mea  and  ?q=<search>
    """
    if _proxy_available():
        try:
            params = {}
            if "region" in request.args: params["region"] = request.args["region"]
            if "q" in request.args: params["q"] = request.args["q"]
            return _proxy_response("GET", "/api/roaming/coverage", params=params)
        except Exception as e:
            log.error("Proxy /api/roaming/coverage failed: %s", e)
            return jsonify(error=str(e)), 502

    region = (request.args.get("region") or "").strip().lower()
    q = (request.args.get("q") or "").strip().lower()
    items = list(_MOCK["roaming_coverage"])
    if region and region != "all":
        items = [c for c in items if c.get("region") == region]
    if q:
        def hit(c):
            hay = " ".join([
                c.get("country",""),
                " ".join(c.get("partners",[])),
                c.get("bands",""),
                c.get("tech",""),
                c.get("notes","")
            ]).lower()
            return q in hay
        items = [c for c in items if hit(c)]
    return jsonify(items)

# -----------------------------------------------------------------------------
# API: Business page — Sales Leads (single, de-duped)
# -----------------------------------------------------------------------------
@app.route("/api/sales-leads", methods=["POST", "GET"])
def api_sales_leads():
    """
    Accepts leads from business.html (modal + lead form).

    POST body (typical):
      {
        "source": "support-cta" | "lead-form",
        "name": "...",            # required
        "email": "...",           # required
        "company": "...",         # optional
        "phone": "...",           # optional
        "need": "...",            # optional (solution interest)
        "message": "...",         # optional (requirements/details)
        "from_page": "/business"  # optional
      }

    Returns on POST (mock): { lead_id, ref_number, status, created_at }
    GET supports simple filters (?email, ?company, ?source) in mock mode.
    """
    # If proxying to your Spring backend, forward
    if _proxy_available():
        try:
            if request.method == "GET":
                params = {}
                for k in ("email", "company", "source", "lead_id"):
                    if k in request.args:
                        params[k] = request.args[k]
                return _proxy_response("GET", "/api/sales-leads", params=params)
            payload = request.get_json(silent=True) or {}
            return _proxy_response("POST", "/api/sales-leads", json=payload)
        except Exception as e:
            log.error("Proxy /api/sales-leads failed: %s", e)
            return jsonify(error=str(e)), 502

    # ---- Mock mode
    if request.method == "GET":
        items = list(_MOCK["sales_leads"])
        email = (request.args.get("email") or "").strip().lower()
        company = (request.args.get("company") or "").strip().lower()
        source = (request.args.get("source") or "").strip().lower()
        lead_id = (request.args.get("lead_id") or "").strip()

        if lead_id:
            row = next((x for x in items if x.get("lead_id") == lead_id), None)
            if not row:
                return jsonify(error="not found"), 404
            return jsonify(row)

        def keep(x):
            ok = True
            if email:
                ok = ok and (x.get("email","").lower() == email)
            if company:
                ok = ok and (company in x.get("company","").lower())
            if source:
                ok = ok and (x.get("source","").lower() == source)
            return ok

        items = [x for x in items if keep(x)]
        items.sort(key=lambda r: r.get("created_at",""), reverse=True)
        return jsonify(items)

    # POST (create)
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    if not name or not email:
        return jsonify(error="name and email are required"), 400

    import secrets
    created = {
        "lead_id": f"LEAD_{secrets.token_hex(5)}",
        "ref_number": f"SL-{100000 + len(_MOCK['sales_leads'])}",
        "status": "new",
        "created_at": _now_iso(),
        # echo fields
        "source": data.get("source") or "unknown",
        "name": name,
        "email": email,
        "company": data.get("company"),
        "phone": data.get("phone"),
        "need": data.get("need"),
        "message": data.get("message"),
        "from_page": data.get("from_page") or "/business",
    }
    _MOCK["sales_leads"].append(created)
    return jsonify({
        "lead_id": created["lead_id"],
        "ref_number": created["ref_number"],
        "status": created["status"],
        "created_at": created["created_at"]
    }), 201

# -----------------------------------------------------------------------------
# **NEW**: Account Dashboard APIs (DB-backed)
# -----------------------------------------------------------------------------
from flask import abort

def _require_msisdn():
    msisdn = (request.args.get("msisdn") or "").strip()
    if not msisdn:
        abort(400, description="msisdn is required")
    return msisdn

@app.route("/api/account/summary")
def api_account_summary():
    """Single-row view joining user + SIM + plan + usage + dues."""
    if _proxy_available():
        try:
            return _proxy_response("GET", "/api/account/summary", params={"msisdn": _require_msisdn()})
        except Exception as e:
            log.error("Proxy /api/account/summary failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = _require_msisdn()
    sql = """
      SELECT
        msisdn, sim_status, account_id, account_number, full_name, email,
        plan_name, plan_price, plan_activated_at, plan_expires_at, days_remaining,
        data_used_mb, data_quota_mb, data_usage_percent, voice_seconds_used, sms_sent,
        outstanding_amount, user_id
      FROM customer_dashboard
      WHERE msisdn=%s
      LIMIT 1
    """
    with _db().cursor() as c:
        c.execute(sql, (msisdn,))
        row = c.fetchone() or {}
    return jsonify(row)

@app.route("/api/account/usage")
def api_account_usage():
    """Time series usage for charts."""
    if _proxy_available():
        try:
            params = {"msisdn": _require_msisdn(), "days": request.args.get("days","30")}
            return _proxy_response("GET", "/api/account/usage", params=params)
        except Exception as e:
            log.error("Proxy /api/account/usage failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = _require_msisdn()
    days = int(request.args.get("days", "30"))
    sql = """
      SELECT usage_date, data_used_mb, data_quota_mb, voice_seconds_used, sms_sent
      FROM usage_summary
      WHERE msisdn=%s AND usage_date >= (CURDATE() - INTERVAL %s DAY)
      ORDER BY usage_date
    """
    with _db().cursor() as c:
        c.execute(sql, (msisdn, days))
        rows = c.fetchall()
    return jsonify(rows)

@app.route("/api/account/recharges")
def api_account_recharges_list():
    """Recent recharges for this MSISDN."""
    if _proxy_available():
        try:
            params = {"msisdn": _require_msisdn(), "limit": request.args.get("limit","10")}
            return _proxy_response("GET", "/api/account/recharges", params=params)
        except Exception as e:
            log.error("Proxy /api/account/recharges failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = _require_msisdn()
    limit = int(request.args.get("limit","10"))
    sql = """
      SELECT transaction_id, plan_id, amount, final_amount, status, processed_at,
             validity_start_date, validity_end_date
      FROM recharges
      WHERE msisdn=%s
      ORDER BY processed_at DESC
      LIMIT %s
    """
    with _db().cursor() as c:
        c.execute(sql, (msisdn, limit))
        rows = c.fetchall()
    return jsonify(rows)

@app.route("/api/account/bills")
def api_account_bills_list():
    """Recent bills for the account owning this MSISDN (postpaid)."""
    if _proxy_available():
        try:
            params = {"msisdn": _require_msisdn(), "limit": request.args.get("limit","6")}
            return _proxy_response("GET", "/api/account/bills", params=params)
        except Exception as e:
            log.error("Proxy /api/account/bills failed: %s", e)
            return jsonify(error=str(e)), 502

    msisdn = _require_msisdn()
    limit = int(request.args.get("limit","6"))
    sql = """
      SELECT b.*
      FROM bills b
      JOIN sims s ON s.account_id = b.account_id
      WHERE s.msisdn=%s
      ORDER BY b.billing_period_end DESC
      LIMIT %s
    """
    with _db().cursor() as c:
        c.execute(sql, (msisdn, limit))
        rows = c.fetchall()
    return jsonify(rows)

@app.route("/api/account/notifications")
def api_account_notifications():
    """Notifications by user_id (exposed from summary)."""
    user_id = (request.args.get("user_id") or "").strip()
    if not user_id:
        return jsonify(error="user_id is required"), 400

    if _proxy_available():
        try:
            params = {"user_id": user_id, "limit": request.args.get("limit","10")}
            return _proxy_response("GET", "/api/account/notifications", params=params)
        except Exception as e:
            log.error("Proxy /api/account/notifications failed: %s", e)
            return jsonify(error=str(e)), 502

    limit = int(request.args.get("limit","10"))
    sql = """
      SELECT notification_id, title, message, notification_type, category, is_read,
             created_at, action_text, action_url
      FROM notifications
      WHERE user_id=%s
      ORDER BY created_at DESC
      LIMIT %s
    """
    with _db().cursor() as c:
        c.execute(sql, (user_id, limit))
        rows = c.fetchall()
    return jsonify(rows)

# ----------------------------------------------------------------------
# API: Business Inquiries (DB-backed) - for business.html lead form
# ----------------------------------------------------------------------
def _map_solution_interest(label: str) -> str:
    """
    Map UI labels to enum values accepted by the DB:
      ENUM('SD-WAN/MPLS','Dedicated Internet','Cloud Telephony & SIP',
           'IoT/M2M','SASE & Security','Custom SLAs','Other')
    """
    if not label:
        return "Other"
    x = label.strip().lower()

    # Common UI labels -> enum mapping
    if "sd-wan" in x or "mpls" in x:
        return "SD-WAN/MPLS"
    if "dedicated internet" in x or "dia" in x:
        return "Dedicated Internet"
    if "cloud telephony" in x or "sip" in x:
        return "Cloud Telephony & SIP"
    if "iot" in x or "m2m" in x:
        return "IoT/M2M"
    if "sase" in x or "security" in x:
        return "SASE & Security"
    if "custom" in x or "sla" in x:
        return "Custom SLAs"
    return "Other"

def _new_inquiry_number():
    # e.g., BIQ20250901-0001 (keeps it readable; no race worry for demo)
    today = datetime.utcnow().strftime("%Y%m%d")
    return f"BIQ{today}-{uuid.uuid4().hex[:4].upper()}"

@app.route("/api/business/inquiries", methods=["POST", "GET"])
def api_business_inquiries():
    """
    POST body (JSON):
      {
        "contact_name": "...",          # required
        "company_name": "...",          # required
        "contact_email": "...",         # required
        "contact_phone": "...",         # optional
        "solution_interest": "...",     # UI label; mapped to enum
        "requirement_details": "..."    # optional
      }

    Response (POST): { inquiry_id, inquiry_number, status }
    GET: list (with basic filters) from DB or proxy.
    """
    # ---- If Spring Boot is running, forward (recommended) ----
    if _proxy_available():
        try:
            if request.method == "GET":
                params = {}
                for k in ("email", "company", "status", "inquiry_number"):
                    if k in request.args:
                        params[k] = request.args[k]
                return _proxy_response("GET", "/api/business/inquiries", params=params)
            payload = request.get_json(silent=True) or {}
            return _proxy_response("POST", "/api/business/inquiries", json=payload)
        except Exception as e:
            log.error("Proxy /api/business/inquiries failed: %s", e)
            return jsonify(error=str(e)), 502

    # ---- Fallback: direct MySQL (when no proxy) ----
    if request.method == "GET":
        # Basic list with filters ?email=&company=&status=
        email = (request.args.get("email") or "").strip()
        company = (request.args.get("company") or "").strip()
        status_ = (request.args.get("status") or "").strip()

        sql = """
          SELECT inquiry_id, inquiry_number, company_name, contact_name, contact_email,
                 contact_phone, solution_interest, requirement_details, inquiry_status,
                 created_at, updated_at
          FROM business_inquiries
          WHERE (%s = '' OR contact_email = %s)
            AND (%s = '' OR company_name LIKE CONCAT('%', %s, '%'))
            AND (%s = '' OR inquiry_status = %s)
          ORDER BY created_at DESC
          LIMIT 200
        """
        with _db().cursor() as c:
            c.execute(sql, (email, email, company, company, status_, status_))
            rows = c.fetchall()
        return jsonify(rows)

    # POST (create)
    data = request.get_json(silent=True) or {}

    contact_name = (data.get("contact_name") or "").strip()
    company_name = (data.get("company_name") or "").strip()
    contact_email = (data.get("contact_email") or "").strip()
    contact_phone = (data.get("contact_phone") or "").strip()
    solution_interest = _map_solution_interest(data.get("solution_interest") or "")
    requirement_details = (data.get("requirement_details") or "").strip()

    if not contact_name or not company_name or not contact_email:
        return jsonify(error="contact_name, company_name, contact_email are required"), 400

    inquiry_number = _new_inquiry_number()

    # INSERT (only essential columns; others remain NULL/defaults per schema)
    sql = """
      INSERT INTO business_inquiries (
        inquiry_number, company_name, contact_name, contact_email, contact_phone,
        solution_interest, requirement_details, inquiry_status, created_at
      )
      VALUES (%s, %s, %s, %s, %s, %s, %s, 'new', NOW())
    """
    with _db().cursor() as c:
        c.execute(sql, (
            inquiry_number, company_name, contact_name, contact_email, contact_phone,
            solution_interest, requirement_details
        ))
        inquiry_id = c.lastrowid

    return jsonify({
        "inquiry_id": inquiry_id,
        "inquiry_number": inquiry_number,
        "status": "new"
    }), 201


# -----------------------------------------------------------------------------
# Custom 404
# -----------------------------------------------------------------------------
@app.errorhandler(404)
def page_not_found(_e):
    try:
        return render_template("404.html"), 404
    except TemplateNotFound:
        return "404 - Page not found", 404

# -----------------------------------------------------------------------------
# Optional: auto-open browser
# -----------------------------------------------------------------------------
def open_browser():
    try:
        webbrowser.open_new("http://127.0.0.1:5000/support")
    except Exception:
        pass

if __name__ == "__main__":
    if SPRING_API_BASE:
        log.info("Proxying to backend: %s", SPRING_API_BASE)
    threading.Timer(1, open_browser).start()
    app.run(debug=True, host="0.0.0.0", port=5000)
