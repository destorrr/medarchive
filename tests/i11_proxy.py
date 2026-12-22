"""Loopback-only E2E through the shipped Nginx server blocks and Uvicorn."""
import asyncio
import os
import secrets
import ssl
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn

from medarchive.config import Config
from medarchive.main import create_app
from tests.i11_lab import port, run
from tests.migrations.p00_catalog import require


def configure(root, secure, listen, upstream):
    template = "nginx-medarchive.conf" if secure else "nginx-medarchive-http.conf"
    site = (Path("scripts") / template).read_text()
    # Only replace installation parameters. Use the canonical authority on
    # the wire, with ephemeral local ports instead of binding privileged ports.
    site = (site.replace("192.0.2.10:443" if secure else "192.0.2.10:80", f"127.0.0.1:{listen}")
            .replace("192.0.2.10", "127.0.0.1").replace("archive.example.invalid", "localhost")
            .replace("192.0.2.0/24", "127.0.0.2/32")
            .replace("127.0.0.1:8000", f"127.0.0.1:{upstream}")
            .replace("/etc/medarchive/tls/", str(root)+"/")
            .replace("/var/log/nginx/medarchive-error.log", str(root)+"/error.log"))
    (root/"nginx.conf").write_text("""
        daemon off;
        master_process off;
        pid nginx.pid;
        error_log stderr;
        events { worker_connections 128; }
        http {
            access_log off;
            client_body_temp_path body;
            proxy_temp_path proxy;
            fastcgi_temp_path fastcgi;
            uwsgi_temp_path uwsgi;
            scgi_temp_path scgi;
    """ + site + "\n}\n")
    args = ["nginx", "-e", "stderr", "-p", str(root)+"/", "-c", "nginx.conf"]
    run(*args, "-t")
    return args


async def requests(secure, listen, context, password, observed):
    scheme, host, user = (("https", "localhost", "lab-25") if secure
                          else ("http", "127.0.0.1", "lab-26"))
    origin = f"{scheme}://{host}"
    forged = {"Host": host, "Origin": origin, "X-Forwarded-For": "192.0.2.77",
              "X-Real-IP": "192.0.2.77", "X-Forwarded-Host": "forged.invalid",
              "X-Forwarded-Port": "5555", "X-Forwarded-Proto": "http" if secure else "https",
              "Forwarded": "for=192.0.2.77;proto=http;host=forged.invalid"}

    def client(ip):
        transport = httpx.AsyncHTTPTransport(verify=context, local_address=ip)
        return httpx.AsyncClient(base_url=f"{origin}:{listen}", transport=transport,
                                 headers=forged, trust_env=False)

    def cookie(response, deleted=False):
        require(response.status_code == 303, "authentication redirect")
        value = response.headers["set-cookie"].lower()
        require(("; secure" in value) == secure and "httponly" in value and "samesite=lax" in value
                and "path=/" in value and ("max-age=0" in value) == deleted, "cookie attributes")

    async with client("127.0.0.3") as denied:
        result = await denied.get("/login", headers={"X-Forwarded-For": "127.0.0.2"})
        require(result.status_code == 403 and not observed, "network ACL bypass")
    async with client("127.0.0.2") as browser:
        for wrong in ("forged.invalid", host + ":5555"):
            result = await browser.get("/login", headers={"Host": wrong})
            require(result.status_code == 421 and not observed, "unexpected Host reached Uvicorn")
        require((await browser.get("/login")).status_code == 200, "login page")
        require(observed == [(scheme, "127.0.0.2", host, "127.0.0.2", scheme,
                              "127.0.0.2", None, None, None)], "proxy header or peer mismatch")
        credentials = dict(username=user, password=password)
        for wrong in ("https://forged.invalid", forged["X-Forwarded-Proto"]+"://"+host):
            result = await browser.post("/login", data=credentials, headers={"Origin": wrong})
            require(result.status_code == 403 and "session" not in browser.cookies, "foreign Origin")
        cookie(await browser.post("/login", data=credentials))
        original = browser.cookies["session"]
        new = secrets.token_urlsafe(24)
        cookie(await browser.post("/password/change", data=dict(current_password=password,
                     new_password=new, command_id=str(uuid4()))))
        require(browser.cookies["session"] != original, "session not renewed")
        require((await browser.get("/central/custody")).status_code == 200, "authenticated page")
        cookie(await browser.post("/logout"), deleted=True)
        require("session" not in browser.cookies, "session retained")
        cookie(await browser.post("/login", data=dict(username=user, password=new)))
        cookie(await browser.post("/logout"), deleted=True)
    print(f"Nginx {scheme}: syntax, network deny, Host, Origin, peer, headers, login/change/logout OK")


async def proxy_check(root, runtime, password, secure):
    root = root / ("tls" if secure else "http")
    root.mkdir()
    context = ssl.create_default_context()
    if secure:
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-keyout", root/"privkey.pem", "-out", root/"fullchain.pem", stderr=subprocess.DEVNULL)
        context = ssl.create_default_context(cafile=str(root/"fullchain.pem"))
    app = create_app(Config(environment="production", database_url=runtime, secret_key=secrets.token_hex(32),
                            cookie_secure=secure, transport="https" if secure else "http"))
    observed = []

    async def probe(scope, receive, send):
        if scope["type"] == "http":
            headers = httpx.Headers(scope["headers"])
            observed.append((scope["scheme"], scope["client"][0], *(headers.get(k) for k in (
                "host", "x-forwarded-for", "x-forwarded-proto", "x-real-ip",
                "forwarded", "x-forwarded-host", "x-forwarded-port"))))
        await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(probe, host="127.0.0.1", port=0, access_log=False,
                                          proxy_headers=True, forwarded_allow_ips="127.0.0.1", log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            require(not task.done(), "Uvicorn failed to start")
            await asyncio.sleep(.02)
        listen = port()
        args = configure(root, secure, listen, server.servers[0].sockets[0].getsockname()[1])
        with subprocess.Popen(args, env={"PATH": os.environ["PATH"]}) as process:
            try:
                for _ in range(100):
                    require(process.poll() is None, "Nginx startup failed")
                    # nginx -t can create an empty PID file before the listener starts.
                    pid = root / "nginx.pid"
                    if pid.exists() and pid.read_text().strip() == str(process.pid):
                        break
                    await asyncio.sleep(.02)
                else:
                    raise RuntimeError("Nginx startup timeout")
                await requests(secure, listen, context, password, observed)
            finally:
                process.terminate()
    finally:
        server.should_exit = True
        await task
