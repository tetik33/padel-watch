"""WhatsApp bridge client: signed requests, escaping, not-connected state."""
import datetime as dt, http.server, json, os, sys, threading, time
sys.path.insert(0, os.getcwd())   # tests run from the repo folder
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "x"); os.environ.setdefault("TELEGRAM_CHAT_ID", "1")
import hashlib, hmac
import telegram_bot as T

KEY = "k" * 32
STATE = {"v": "connected"}
DATA = {"1": {"sender": "<b>Eve</b>", "group": "A&B", "text": "<script>x</script>", "link": "https://chat.whatsapp.com/Abc1",
              "also": [{"name": "Other<1>", "link": "https://chat.whatsapp.com/Zz9"}]},
        "2": {"sender": "Bob", "group": "G", "text": "hi", "link": "javascript:alert(1)"}}

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        ts, sig = self.headers.get("x-ts", ""), self.headers.get("x-sig", "")
        want = hmac.new(KEY.encode(), f"{ts}\n{self.path}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, want) or abs(time.time() - int(ts or 0)) > 300:
            self.send_response(401); self.end_headers(); return
        body = json.dumps(DATA if self.path == "/summary" else {"status": "online", "activeGames": 2, "whatsapp": STATE["v"], "queued": 3}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)

srv = http.server.HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
T.WISPBYTE_URL = f"http://127.0.0.1:{srv.server_port}"

T.WISPBYTE_KEY = ""
assert not T.wa_configured()
T.WISPBYTE_KEY = KEY
assert T.wa_configured()
assert T.wa_get("/status")["activeGames"] == 2
txt = T.wa_summary(T.wa_get("/summary"))
assert "<script>" not in txt and "<b>Eve</b>" not in txt and "A&amp;B" in txt
assert '<a href="https://chat.whatsapp.com/Abc1">' in txt and "javascript:" not in txt
assert "Other&lt;1&gt;" in txt and "Zz9" in txt and "<1>" not in txt
real_get = T.wa_get
T.wa_get = lambda path, timeout=10: {"status": "online", "activeGames": 2, "whatsapp": STATE["v"], "queued": 3}
T.run_times = lambda wf: (None, False)
for state, want in (("connected", "📱 WhatsApp — live tracking · 2 open requests · 🌙 3 waiting for the morning"),
                    ("reconnecting", "📱 WhatsApp — ⚠️ reconnecting · 2 open requests"),
                    ("logged_out", "📱 WhatsApp — ⚠️ logged out · scan QR code")):
    STATE["v"] = state
    status = T.status_text(T.gather(dt.datetime.now(dt.timezone.utc)))
    assert want in status, (state, status)
T.wa_get = real_get
T.WISPBYTE_KEY = "w" * 32
try:
    T.wa_get("/status"); raise SystemExit("wrong key must fail")
except Exception as e:
    assert "401" in str(e)
assert not hasattr(T, "sync_deletions")
srv.shutdown()

# ---- the encrypted address: the certificate must match WISPBYTE_FINGERPRINT before the request is sent
import shutil, ssl, subprocess, tempfile
node = shutil.which("node")
if node:
    made = json.loads(subprocess.run([node, "-e", "const c=require('./backup/whatsapp_server/core');"
                                      "const t=c.makeSelfSignedCert();console.log(JSON.stringify({...t,fp:c.fingerprint(t.cert)}))"],
                                     capture_output=True, text=True, check=True).stdout)
    tmp = tempfile.mkdtemp()
    open(os.path.join(tmp, "k.pem"), "w").write(made["key"]); open(os.path.join(tmp, "c.pem"), "w").write(made["cert"])
    seen = []
    class HS(H):
        def do_GET(self):
            seen.append(self.path); H.do_GET(self)
    tls = http.server.HTTPServer(("127.0.0.1", 0), HS)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); sctx.load_cert_chain(os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem"))
    tls.socket = sctx.wrap_socket(tls.socket, server_side=True)
    tls.handle_error = lambda *a: None            # the client hangs up on purpose when the certificate is wrong
    threading.Thread(target=tls.serve_forever, daemon=True).start()
    T.WISPBYTE_URL = f"https://127.0.0.1:{tls.server_port}"
    T.WISPBYTE_KEY = KEY
    T.WISPBYTE_FINGERPRINT = made["fp"].replace(":", "").lower()
    assert T.wa_get("/status")["activeGames"] == 2, "HTTPS with the right fingerprint works"
    T.WISPBYTE_FINGERPRINT = "0" * 64
    seen.clear()
    try:
        T.wa_get("/summary"); raise SystemExit("wrong fingerprint must fail")
    except T.WaCertError:
        pass
    assert not seen, "with a wrong certificate nothing is sent to the server"
    T.WISPBYTE_FINGERPRINT = ""
    try:
        T.wa_get("/status"); raise SystemExit("missing fingerprint must fail")
    except T.WaCertError as e:
        assert "WISPBYTE_FINGERPRINT" in str(e)
    T.WISPBYTE_FINGERPRINT = "0" * 64
    T.run_times = lambda wf: (None, False)
    info = T.gather(dt.datetime.now(dt.timezone.utc))
    assert info["wa"]["state"] == "wrong_cert" and "certificate does not match" in T.status_text(info)
    assert "wa_cert" in T.find_problems(info, {})
    tls.shutdown()
    print("HTTPS checks OK")
print("test_whatsapp OK")
