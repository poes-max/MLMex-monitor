import email.message
import html
import json
import os
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent
API_ROOT = "https://api.mercadolibre.com"
HOST = "127.0.0.1"
PORT = 8765
DB_PATH = ROOT / "monitor.db"
TOKENS_PATH = ROOT / "tokens.json"
AUTH_HOSTS = {
    "MLA": "https://auth.mercadolibre.com.ar",
    "MLB": "https://auth.mercadolivre.com.br",
    "MBO": "https://auth.mercadolibre.com.bo",
    "MCO": "https://auth.mercadolibre.com.co",
    "MCR": "https://auth.mercadolibre.co.cr",
    "MEC": "https://auth.mercadolibre.com.ec",
    "MGT": "https://auth.mercadolibre.com.gt",
    "MHN": "https://auth.mercadolibre.com.hn",
    "MLC": "https://auth.mercadolibre.cl",
    "MLM": "https://auth.mercadolibre.com.mx",
    "MNI": "https://auth.mercadolibre.com.ni",
    "MPA": "https://auth.mercadolibre.com.pa",
    "MPE": "https://auth.mercadolibre.com.pe",
    "MPY": "https://auth.mercadolibre.com.py",
    "MSV": "https://auth.mercadolibre.com.sv",
    "MLU": "https://auth.mercadolibre.com.uy",
    "MLV": "https://auth.mercadolibre.com.ve",
}


def load_dotenv():
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_dotenv()
SITE_ID = os.environ.get("ML_SITE_ID", "MLM").upper()
CLIENT_ID = os.environ.get("ML_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("ML_CLIENT_SECRET", "")
REDIRECT_URI = os.environ.get("ML_REDIRECT_URI", "").strip()
SALES_URL = os.environ.get("ML_SALES_URL", "https://www.mercadolibre.com.mx/ventas")
NOTIFY_CHANNEL = os.environ.get("NOTIFY_CHANNEL", "sms").strip().lower()
SMS_RECIPIENTS = [
    number.strip()
    for number in os.environ.get("SMS_RECIPIENTS", "").split(",")
    if number.strip()
]
POLL_SECONDS = int(os.environ.get("POLL_INTERVAL_SECONDS", str(4 * 60 * 60)))
REMIND_HOURS = int(os.environ.get("REMIND_HOURS", "24"))
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_APP_PASSWORD = os.environ.get("SMTP_APP_PASSWORD", "").replace(" ", "")
EMAIL_TO = os.environ.get("EMAIL_TO", "")
EMAIL_FROM = os.environ.get("EMAIL_FROM", SMTP_USER)
PENDING_SHIPMENT_STATUSES = {"pending", "handling", "ready_to_ship"}

auth_state = None
auth_state_created = 0
credentials = None
credentials_lock = threading.Lock()
monitor_lock = threading.Lock()
monitor_thread = None
monitor_stop = threading.Event()
monitor_state = {
    "status": "stopped",
    "last_checked": None,
    "error": None,
}


class APIError(Exception):
    pass


def email_configured():
    return bool(SMTP_HOST and SMTP_USER and SMTP_APP_PASSWORD and EMAIL_TO)


def sms_available():
    return shutil.which("termux-sms-send") is not None


def notify_configured():
    if NOTIFY_CHANNEL == "sms":
        return bool(SMS_RECIPIENTS) and sms_available()
    if NOTIFY_CHANNEL == "email":
        return email_configured()
    return NOTIFY_CHANNEL == "console"


def save_credentials(data):
    TOKENS_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(TOKENS_PATH, 0o600)
    except OSError:
        pass


def load_credentials():
    if not TOKENS_PATH.exists():
        return None
    try:
        data = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("refresh_token"):
        return None
    return data


def request_json(url, method="GET", body=None, access_token=None):
    headers = {"Accept": "application/json"}
    encoded_body = None
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        encoded_body = urllib.parse.urlencode(body).encode("utf-8")
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"

    request = urllib.request.Request(url, data=encoded_body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            details = json.loads(error.read().decode("utf-8"))
            message = details.get("message") or details.get("error") or str(error)
        except (ValueError, UnicodeDecodeError):
            message = str(error)
        raise APIError(f"Mercado Libre respondió HTTP {error.code}: {message}") from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise APIError(f"No se pudo conectar con Mercado Libre: {error}") from error


def exchange_code(code):
    return request_json(
        f"{API_ROOT}/oauth/token",
        method="POST",
        body={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "code": code,
            "redirect_uri": REDIRECT_URI,
        },
    )


def access_token():
    global credentials
    with credentials_lock:
        if not credentials:
            raise APIError("Primero conecta tu cuenta de Mercado Libre.")
        if credentials["expires_at"] > time.time() + 60:
            return credentials["access_token"]
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            credentials = None
            raise APIError("La sesión venció. Conecta de nuevo tu cuenta.")
        refreshed = request_json(
            f"{API_ROOT}/oauth/token",
            method="POST",
            body={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "refresh_token": refresh_token,
            },
        )
        credentials = {
            **refreshed,
            "expires_at": time.time() + int(refreshed.get("expires_in", 0)),
        }
        save_credentials(credentials)
        return credentials["access_token"]


def api_get(path):
    return request_json(f"{API_ROOT}{path}", access_token=access_token())


def open_database():
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sales (
            seller_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            status TEXT NOT NULL,
            notified INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (seller_id, order_id)
        )
        """
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(sales)")}
    if "last_alert_at" not in columns:
        connection.execute("ALTER TABLE sales ADD COLUMN last_alert_at TEXT")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS initialized_sellers (
            seller_id TEXT PRIMARY KEY
        )
        """
    )
    return connection


def send_email(subject, body):
    if not email_configured():
        raise RuntimeError("Configura el envío de correo en el archivo .env.")
    message = email.message.EmailMessage()
    message["Subject"] = subject
    message["From"] = EMAIL_FROM
    message["To"] = EMAIL_TO
    message.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=25) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(SMTP_USER, SMTP_APP_PASSWORD)
        server.send_message(message)


def send_sms(text):
    binary = shutil.which("termux-sms-send")
    if not binary:
        raise RuntimeError(
            "No se encontró termux-sms-send. Instala Termux:API y el paquete termux-api en el celular."
        )
    if not SMS_RECIPIENTS:
        raise RuntimeError("Configura SMS_RECIPIENTS en el archivo .env.")
    failed = []
    for number in SMS_RECIPIENTS:
        result = subprocess.run(
            [binary, "-n", number, text],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if result.returncode != 0:
            failed.append(number)
    if failed:
        raise RuntimeError(f"No se pudo enviar el SMS a: {', '.join(failed)}")


def notify_local(title, text):
    binary = shutil.which("termux-notification")
    if not binary:
        return
    try:
        subprocess.run(
            [binary, "--title", title, "--content", text],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def send_alert(subject, text):
    if NOTIFY_CHANNEL == "sms":
        send_sms(text)
    elif NOTIFY_CHANNEL == "email":
        send_email(subject, text)
    elif NOTIFY_CHANNEL == "console":
        print(f"[aviso] {subject}\n{text}")
    else:
        raise RuntimeError(f"NOTIFY_CHANNEL={NOTIFY_CHANNEL} no es válido.")
    notify_local(subject, text)


def order_summary(order):
    order_id = str(order["id"])
    items = []
    for order_item in order.get("order_items", []) or []:
        item = order_item.get("item") or {}
        title = item.get("title") or "Producto"
        quantity = order_item.get("quantity", 1)
        items.append(f"{title} x{quantity}")
    total = order.get("total_amount")
    amount = f" · {order.get('currency_id', '')} {total}" if total is not None else ""
    detail = ", ".join(items) or "revisa el detalle"
    return f"- {order_id}: {detail}{amount}"


def alert_message(orders):
    lines = [f"{len(orders)} venta(s) por atender en Mercado Libre:"]
    for order in orders[:5]:
        lines.append(order_summary(order))
    if len(orders) > 5:
        lines.append(f"... y {len(orders) - 5} más")
    lines.append(f"Revisa: {SALES_URL}")
    return "\n".join(lines)


def recent_orders(seller_id):
    query = urllib.parse.urlencode({
        "seller": seller_id,
        "sort": "date_desc",
        "limit": 50,
        "offset": 0,
    })
    return api_get(f"/orders/search?{query}").get("results", [])


def shipment_pending(order):
    shipping = order.get("shipping") or {}
    shipment_id = shipping.get("id")
    if not shipment_id:
        return True
    try:
        shipment = api_get(f"/shipments/{shipment_id}")
    except APIError:
        return True
    return str(shipment.get("status", "")) in PENDING_SHIPMENT_STATUSES


def order_is_pending(order):
    return str(order.get("status", "")) == "paid" and shipment_pending(order)


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def reminder_due(last_alert_at):
    if REMIND_HOURS <= 0 or not last_alert_at:
        return False
    try:
        last_alert = datetime.fromisoformat(last_alert_at)
    except ValueError:
        return True
    if last_alert.tzinfo is None:
        last_alert = last_alert.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - last_alert >= timedelta(hours=REMIND_HOURS)


def check_pending_orders():
    seller_id = str(api_get("/users/me")["id"])
    orders = recent_orders(seller_id)
    pending_orders = [order for order in orders if order_is_pending(order)]

    connection = open_database()
    try:
        initialized = connection.execute(
            "SELECT 1 FROM initialized_sellers WHERE seller_id = ?",
            (seller_id,),
        ).fetchone()
        if not initialized:
            for order in orders:
                connection.execute(
                    "INSERT OR IGNORE INTO sales (seller_id, order_id, status, notified) VALUES (?, ?, ?, 0)",
                    (seller_id, str(order["id"]), str(order.get("status", ""))),
                )
            connection.execute(
                "INSERT INTO initialized_sellers (seller_id) VALUES (?)",
                (seller_id,),
            )
            connection.commit()
            return {"baseline": True, "alerts": 0, "pending": len(pending_orders)}

        to_alert = []
        for order in pending_orders:
            order_id = str(order["id"])
            status = str(order.get("status", ""))
            stored = connection.execute(
                "SELECT notified, last_alert_at FROM sales WHERE seller_id = ? AND order_id = ?",
                (seller_id, order_id),
            ).fetchone()
            if stored is None:
                connection.execute(
                    "INSERT INTO sales (seller_id, order_id, status) VALUES (?, ?, ?)",
                    (seller_id, order_id, status),
                )
                notified, last_alert_at = 0, None
            else:
                notified, last_alert_at = int(stored[0]), stored[1]
                connection.execute(
                    "UPDATE sales SET status = ? WHERE seller_id = ? AND order_id = ?",
                    (status, seller_id, order_id),
                )
            if not notified or reminder_due(last_alert_at):
                to_alert.append(order)

        if not to_alert:
            connection.commit()
            return {"baseline": False, "alerts": 0, "pending": len(pending_orders)}

        send_alert(
            f"{len(to_alert)} venta(s) por atender en Mercado Libre",
            alert_message(to_alert),
        )
        now = utc_now_iso()
        for order in to_alert:
            connection.execute(
                "UPDATE sales SET notified = 1, last_alert_at = ? WHERE seller_id = ? AND order_id = ?",
                (now, seller_id, str(order["id"])),
            )
        connection.commit()
        return {"baseline": False, "alerts": len(to_alert), "pending": len(pending_orders)}
    finally:
        connection.close()


def monitor_loop():
    global monitor_state
    while not monitor_stop.is_set():
        try:
            result = check_pending_orders()
            with monitor_lock:
                if result["baseline"]:
                    message = f"Revisión inicial lista; {result['pending']} venta(s) pendientes de atender."
                elif result["alerts"]:
                    message = f"Revisión lista; {result['alerts']} aviso(s) enviado(s)."
                else:
                    message = f"Revisión lista; sin pendientes nuevos ({result['pending']} por atender)."
                monitor_state = {
                    "status": "watching",
                    "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "error": None,
                    "message": message,
                }
        except (
            APIError,
            KeyError,
            RuntimeError,
            smtplib.SMTPException,
            OSError,
            sqlite3.Error,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            with monitor_lock:
                monitor_state = {
                    "status": "error",
                    "last_checked": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "error": str(error),
                    "message": "No se pudo completar la revisión. Se intentará de nuevo.",
                }
        monitor_stop.wait(POLL_SECONDS)


def start_monitor():
    global monitor_thread, monitor_state
    with monitor_lock:
        if monitor_thread and monitor_thread.is_alive():
            return
        monitor_stop.clear()
        monitor_state = {
            "status": "starting",
            "last_checked": None,
            "error": None,
            "message": "Iniciando revisión de ventas.",
        }
        monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        monitor_thread.start()


def store_credentials(tokens):
    global credentials
    credentials = {
        **tokens,
        "expires_at": time.time() + int(tokens.get("expires_in", 0)),
    }
    save_credentials(credentials)
    start_monitor()


class AppHandler(BaseHTTPRequestHandler):
    server_version = "LocalMercadoLibreMonitor/2.0"

    def log_message(self, format_string, *args):
        safe_path = urllib.parse.urlparse(self.path).path
        print(f"{self.address_string()} - {self.command} {safe_path}")

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status, content):
        body = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global auth_state, auth_state_created, credentials
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/":
            self.send_html(200, (ROOT / "index.html").read_text(encoding="utf-8"))
            return

        if parsed.path == "/api/status":
            with credentials_lock:
                connected = bool(credentials)
            with monitor_lock:
                state = dict(monitor_state)
            self.send_json(200, {
                "connected": connected,
                "site_id": SITE_ID,
                "configured": bool(CLIENT_ID and CLIENT_SECRET and REDIRECT_URI),
                "redirect_uri": REDIRECT_URI,
                "notify_channel": NOTIFY_CHANNEL,
                "notify_configured": notify_configured(),
                "sms_recipients": len(SMS_RECIPIENTS),
                "poll_minutes": POLL_SECONDS // 60,
                "monitor": state,
            })
            return

        if parsed.path == "/login":
            if not CLIENT_ID or not CLIENT_SECRET:
                self.send_html(500, "Configura ML_CLIENT_ID y ML_CLIENT_SECRET en el archivo .env.")
                return
            if not REDIRECT_URI:
                self.send_html(500, "Configura ML_REDIRECT_URI en el archivo .env con la misma URL registrada en Mercado Libre.")
                return
            auth_host = AUTH_HOSTS.get(SITE_ID)
            if not auth_host:
                self.send_html(500, f"El sitio {html.escape(SITE_ID)} no está configurado.")
                return
            auth_state = secrets.token_urlsafe(24)
            auth_state_created = time.time()
            query = urllib.parse.urlencode({
                "response_type": "code",
                "client_id": CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "state": auth_state,
            })
            self.send_response(302)
            self.send_header("Location", f"{auth_host}/authorization?{query}")
            self.end_headers()
            return

        if parsed.path == "/oauth/callback":
            if params.get("error"):
                message = params.get("error_description", params["error"])[0]
                self.send_html(400, f"Mercado Libre no autorizó el acceso: {html.escape(message)}")
                return
            state = params.get("state", [""])[0]
            code = params.get("code", [""])[0]
            if (
                not auth_state
                or not secrets.compare_digest(auth_state, state)
                or time.time() - auth_state_created > 600
                or not code
            ):
                self.send_html(400, "La autorización no es válida o venció. Regresa a la aplicación e inténtalo otra vez.")
                return
            auth_state = None
            try:
                tokens = exchange_code(code)
                store_credentials(tokens)
            except APIError as error:
                self.send_html(502, f"No se pudo completar el inicio de sesión: {html.escape(str(error))}")
                return
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return

        self.send_json(404, {"error": "No encontrado."})

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            payload = json.loads(raw)
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def do_POST(self):
        if self.path == "/api/auth-code":
            code = str(self.read_json_body().get("code", "")).strip()
            if not code:
                self.send_json(400, {"error": "Pega el código que aparece en la URL de Mercado Libre."})
                return
            try:
                store_credentials(exchange_code(code))
            except APIError as error:
                self.send_json(502, {"error": str(error)})
                return
            self.send_json(200, {"message": "Cuenta conectada. La revisión automática ya está activa."})
            return

        if self.path == "/api/test-notify":
            if not notify_configured():
                self.send_json(400, {"error": "Revisa el canal de aviso en el archivo .env."})
                return
            try:
                send_alert(
                    "Prueba de avisos de Mercado Libre",
                    "La configuración de avisos funciona. Aquí llegarán tus ventas por atender.",
                )
                self.send_json(200, {"message": "Aviso de prueba enviado."})
            except (RuntimeError, smtplib.SMTPException, OSError, subprocess.SubprocessError) as error:
                self.send_json(502, {"error": f"No se pudo enviar el aviso: {error}"})
            return

        if self.path == "/api/check-now":
            try:
                result = check_pending_orders()
            except (
                APIError,
                KeyError,
                RuntimeError,
                smtplib.SMTPException,
                OSError,
                sqlite3.Error,
                ValueError,
                subprocess.SubprocessError,
            ) as error:
                self.send_json(502, {"error": str(error)})
                return
            self.send_json(200, {
                "baseline": result["baseline"],
                "alerts": result["alerts"],
                "pending": result["pending"],
            })
            return

        self.send_json(404, {"error": "No encontrado."})


if __name__ == "__main__":
    if SITE_ID not in AUTH_HOSTS:
        raise SystemExit(f"ML_SITE_ID={SITE_ID} no está soportado; revisa el .env.example.")
    if NOTIFY_CHANNEL not in {"sms", "email", "console"}:
        raise SystemExit("NOTIFY_CHANNEL debe ser sms, email o console.")
    if POLL_SECONDS < 60:
        raise SystemExit("POLL_INTERVAL_SECONDS debe ser de al menos 60 segundos.")
    credentials = load_credentials()
    if credentials:
        start_monitor()
    print(f"Monitor local disponible en http://{HOST}:{PORT} (sitio {SITE_ID}).")
    print(f"Canal de aviso: {NOTIFY_CHANNEL} · revisión cada {POLL_SECONDS // 60} minutos.")
    print("Deja esta ventana abierta para recibir avisos. Usa Ctrl+C para detenerlo.")
    ThreadingHTTPServer((HOST, PORT), AppHandler).serve_forever()
