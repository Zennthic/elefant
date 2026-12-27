"""The client half of test-published-search.sh. Standard library only.

    embed   serve /v1/embeddings, so the slim embedder has something to call
    seed    first-run setup, an API token, two wiki pages and a memory
    check   search for them as an agent does, through nginx and /mcp

`seed` and `check` are separate so that a stack can be seeded on one release
and checked on another, which is what an upgrade does.
"""
import base64
import hashlib
import hmac
import http.server
import json
import math
import os
import re
import secrets
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("BASE_URL", "http://nginx:8080")
STATE = "/tmp/elefant-search-state.json"  # inside the client container
MODEL = "ci-bag-of-words"
SIZE = 768
ORG = "ci-farm"

PAGES = {
    "AI/ci/ostrich-farm.md": "# Ostrich farm\n\nThe ostrich paddock gate opens at sunrise.\n",
    "AI/ci/tide-tables.md": "# Tide tables\n\nThe harbour floods at spring tide.\n",
}
MEMORY = "The lighthouse lamp uses a halogen bulb"


# ── embed ────────────────────────────────────────────────────────────────────

def vector(text):
    """Words hashed into a fixed-size unit vector: texts that share words are
    close, which is all a ranking check needs."""
    v = [0.0] * SIZE
    v[0] = 0.01
    for word in re.findall(r"[a-z]{3,}", text.lower()):
        v[int(hashlib.sha256(word.encode()).hexdigest(), 16) % SIZE] += 1.0
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v]


class Embeddings(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
        out = json.dumps({"object": "list", "model": MODEL, "data": [
            {"object": "embedding", "index": i, "embedding": vector(t)}
            for i, t in enumerate(texts)]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_):
        pass


# ── HTTP ─────────────────────────────────────────────────────────────────────

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def http_call(method, path, body=None, headers=None, form=False, timeout=60):
    data = None
    headers = dict(headers or {})
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
        headers.setdefault("Content-Type",
                           "application/x-www-form-urlencoded" if form else "application/json")
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def cookies(headers):
    pairs = (c.split(";")[0] for c in headers.get_all("Set-Cookie") or [])
    return "; ".join(p for p in pairs if not p.endswith(("=", '=""')))


def totp(secret):
    """RFC 6238 with the usual settings: SHA-1, 30 s steps, six digits."""
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", int(time.time()) // 30), "sha1").digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def must(ok, what, detail=""):
    if not ok:
        sys.exit(f"FAIL  {what}  {str(detail)[:600]}")
    print(f"ok    {what}", flush=True)


def wait_for(what, probe, seconds):
    """Poll until `probe` returns something true, and return that."""
    deadline, last = time.time() + seconds, None
    while time.time() < deadline:
        try:
            last = probe()
            if last:
                must(True, what)
                return last
        except OSError as e:
            last = e
        time.sleep(2)
    must(False, f"{what} (gave up after {seconds} s)", last)


class Mcp:
    """Just enough of the Streamable HTTP transport to call a tool."""

    def __init__(self, token):
        self.headers = {"Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream"}
        # nginx and the editor can answer a second before the MCP server
        # listens, and until then nginx says 502.
        wait_for("an agent can connect through /mcp", self.connect, 60)

    def connect(self):
        status, h, body = http_call("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "elefant-ci", "version": "1"}}}, self.headers)
        if status != 200:
            raise ConnectionError(f"{status} {body}")
        if h.get("mcp-session-id"):
            self.headers["Mcp-Session-Id"] = h["mcp-session-id"]
        self.headers["MCP-Protocol-Version"] = "2025-06-18"
        http_call("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  self.headers)
        return True

    def call(self, tool, **arguments):
        status, _h, body = http_call("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}}, self.headers)
        if status != 200:
            return False, f"HTTP {status}: {body}"
        frames = [ln[5:].strip() for ln in body.splitlines() if ln.startswith("data:")] or [body]
        for msg in map(json.loads, filter(None, frames)):
            if msg.get("id") == 2:
                if "error" in msg:
                    return False, msg["error"]
                text = "".join(c.get("text", "") for c in msg["result"].get("content", []))
                return not msg["result"].get("isError"), text
        return False, body


# ── seed ─────────────────────────────────────────────────────────────────────

def sign_in(user, password):
    """Log in and return the headers of a signed-in browser.

    A fresh install enforces two-factor sign-in, so enrol the way a person
    does: read the secret off the set-up page and answer with a code.
    """
    status, h, _body = http_call("POST", "/login", {"username": user, "password": password}, form=True)
    pending = {"Cookie": cookies(h)}
    must("elefant_mfa_pending=" in pending["Cookie"], f"{user}: the password is accepted", status)
    _s, _h, page = http_call("GET", "/setup-mfa", headers=pending)
    found = re.search(r"\b[A-Z2-7]{32}\b", page)
    # The page itself stays out of the log: it holds the secret.
    must(found, f"{user}: the two-factor set-up page shows a secret")
    status, h, _body = http_call("POST", "/setup-mfa", {"code": totp(found.group(0))}, pending, form=True)
    cookie = cookies(h)
    must(status in (302, 303) and "elefant_session=" in cookie, f"{user}: signed in", status)
    # nginx forwards the host without its port, and the editor's cross-origin
    # check compares against that.
    return {"Cookie": cookie, "Origin": BASE.rsplit(":", 1)[0]}


def seed():
    """Set up a multi-org install, because named orgs are where wiki paths, the
    space filter and the per-org collections all come into play."""
    wait_for("the front door answers", lambda: http_call("GET", "/setup")[0] == 200, 240)
    platform_pw, org_pw = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    status, _h, body = http_call("POST", "/setup", {"username": "ciplatform", "password": platform_pw}, form=True)
    must(status in (302, 303), "first-run setup creates the platform admin", f"{status} {body}")
    platform = sign_in("ciplatform", platform_pw)

    status, _h, body = http_call("POST", "/api/admin/config", {"embedding_config": {
        "provider": "custom", "base_url": "http://ci-embeddings:9000/v1",
        "model": MODEL, "api_key": "unused"}}, platform)
    must(status == 200, "a custom embedding API can be configured", f"{status} {body}")

    status, _h, body = http_call("POST", "/api/platform/orgs", {
        "name": "CI Farm", "slug": ORG, "domain": f"{ORG}.example"}, platform)
    must(status == 201, "an org can be created", status)
    invite = json.loads(body)["invite"]
    status, _h, _body = http_call("POST", invite["url_path"], {
        "code": invite["code"], "username": "ciadmin", "password": org_pw}, form=True)
    must(status in (302, 303), "the org's admin can accept the invite", status)
    admin = sign_in(f"ciadmin@{ORG}.example", org_pw)

    status, _h, body = http_call("POST", "/api/me/tokens", {
        "name": "ci agent", "memory_read": True, "memory_write": True,
        "wiki_read": True, "wiki_write": True, "board_read": True}, admin)
    must(status == 201, "an API token can be created", status)
    token = json.loads(body)["token"]

    agent = Mcp(token)
    ok, out = agent.call("wiki_reindex")
    must(ok, "the embedder takes the new embedding config", out)
    wait_for("the embedder reports the new model",
             lambda: MODEL in str(agent.call("reindex_status")[1]), 90)
    for path, content in PAGES.items():
        ok, out = agent.call("wiki_write", path=path, content=content)
        must(ok, f"an agent can write {path}", out)
    ok, out = agent.call("memory_add", content=MEMORY)
    must(ok, "an agent can add a memory", out)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"token": token}, f)


# ── check ────────────────────────────────────────────────────────────────────

def check():
    with open(STATE, encoding="utf-8") as f:
        token = json.load(f)["token"]
    wait_for("the front door answers", lambda: http_call("GET", "/login")[0] in (200, 302), 240)
    agent = Mcp(token)

    def finds(tool, query, expected):
        def probe():
            ok, out = agent.call(tool, query=query)
            # The query itself is echoed in "no results" text, so `expected`
            # is always something the query does not contain.
            return ok and expected in str(out)
        try:
            wait_for(f"{tool} finds {expected!r} for {query!r}", probe, 60)
        except SystemExit:
            print(f"      last answer: {agent.call(tool, query=query)}", flush=True)
            raise

    finds("wiki_search_only", "ostrich paddock", "AI/ci/ostrich-farm.md")
    finds("wiki_search_only", "spring tide harbour", "AI/ci/tide-tables.md")
    finds("memory_search", "lighthouse lamp", "halogen bulb")
    finds("search", "ostrich paddock", "AI/ci/ostrich-farm.md")
    finds("search", "lighthouse lamp", "halogen bulb")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) == 2 else ""
    if mode == "embed":
        http.server.ThreadingHTTPServer(("0.0.0.0", 9000), Embeddings).serve_forever()
    elif mode in ("seed", "check"):
        {"seed": seed, "check": check}[mode]()
    else:
        sys.exit("usage: published_search_client.py <embed|seed|check>")
