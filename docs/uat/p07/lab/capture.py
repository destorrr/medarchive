"""Only localhost. No stored auth or request bodies in the evidence."""

import json
import math
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


class Browser:
    def __init__(self, pw, out, url, passwords):
        assert url in ["http://127.0.0.1:8088", "http://127.0.0.1:8086", "http://127.0.0.1:8087"]
        self.out, self.url, self.passwords = out, url, passwords
        self.profiles = []
        self.pages = {}
        self.extra = int(os.environ.get("P07_ZOOM", "0"))
        assert self.extra in (0, 100, 125, 150)
        self.geo = (Path(__file__).resolve().parent.parent / "geometry.js.txt").read_text()
        self.ctx = {}
        for z in [100, 125, 150]:
            tmp = tempfile.TemporaryDirectory()
            self.profiles.append(tmp)
            d = Path(tmp.name) / "Default"
            d.mkdir()
            (d / "Preferences").write_text(
                json.dumps({"partition": {"default_zoom_level": {"x": math.log(z / 100, 1.2)}}})
            )
            self.ctx[z] = pw.chromium.launch_persistent_context(
                tmp.name,
                headless=True,
                locale="ru-RU",
                viewport={"width": 1366, "height": 768},
                executable_path=shutil.which("chromium"),
            )
        self.pw = pw
        self.engine = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"))

    def log(self, name, **data):
        with (self.out / (name + ".jsonl")).open("a") as f:
            print(json.dumps(data, ensure_ascii=False), file=f)

    def login(self, role):
        if role in self.pages:
            self.pages[role].context.clear_cookies()
            p = self.pages[role]
        elif self.extra in (125, 150):
            tmp = tempfile.TemporaryDirectory()
            self.profiles.append(tmp)
            d = Path(tmp.name) / "Default"
            d.mkdir()
            (d / "Preferences").write_text(
                json.dumps({"partition": {"default_zoom_level": {"x": math.log(self.extra / 100, 1.2)}}})
            )
            ctx = self.pw.chromium.launch_persistent_context(
                tmp.name,
                headless=True,
                locale="ru-RU",
                viewport={"width": 1366, "height": 768},
                executable_path=shutil.which("chromium"),
            )
            p = ctx.pages[0]
        else:
            p = self.engine.new_page(locale="ru-RU", viewport={"width": 1366, "height": 768})
        p.set_default_timeout(4500)
        if role not in self.pages:
            p.on(
                "response",
                lambda r: (
                    self.log(
                        "http2",
                        role=role,
                        method=r.request.method,
                        path=urlsplit(r.url).path,
                        status=r.status,
                    )
                    if r.request.resource_type in ("document", "xhr", "fetch")
                    else None
                ),
            )

        def dialog(d):
            self.log("native", role=role, kind=d.type, message=d.message)
            d.accept()

        if role not in self.pages:
            p.on("dialog", dialog)
        p.goto(self.url + "/login")
        p.fill("#username", "uat-" + role)
        p.fill("#password", self.passwords[role])
        with p.expect_navigation():
            p.press("#password", "Enter")
        assert "/login" not in p.url and "/password/change" not in p.url, p.url
        self.pages[role] = p
        return self.use(role)

    def use(self, role):
        self.role = role
        self.p = self.pages[role]
        return self.p

    def snap(self, key, title, full=True, repeat=None):
        p = self.p
        p.wait_for_load_state()
        p.wait_for_timeout(120)
        assert (
            not p.locator("input[type=password]:visible").count()
            or not p.locator("input[type=password]:visible").first.input_value()
        )
        self.log(
            "states2",
            id=key,
            role=self.role,
            title=title,
            path=p.url[len(self.url) :],
            focus=p.evaluate(
                "document.activeElement.name||document.activeElement.id||document.activeElement.tagName"
            ),
        )
        if self.extra:
            if not full:
                for w, h in [(1920, 1080), (1536, 864), (1366, 768), (1280, 720), (1024, 600)]:
                    if self.extra == 100 and w in (1024, 1366):
                        continue
                    p.set_viewport_size(dict(width=w, height=h))
                    data = p.evaluate(self.geo)
                    assert abs(data["dpr"] - self.extra / 100) < 0.01
                    self.log("matrix2", id=key, w=w, h=h, z=self.extra, **data)
                if self.extra != 100:
                    p.screenshot(path=self.out / (key + "-z" + str(self.extra) + ".png"))
                p.set_viewport_size(dict(width=1366, height=768))
            return
        p.screenshot(path=self.out / (key + ".png"), full_page=True)
        for z in [100, 125, 150] if full else [100]:
            t = p
            if z != 100:
                ctx = self.ctx[z]
                ctx.clear_cookies()
                ctx.add_cookies(p.context.cookies())
                t = ctx.pages[0]
                t.goto(p.url)
                if repeat:
                    repeat(t)
                t.wait_for_timeout(90)
                assert t.url == p.url, (key, t.url)
            for w, h in (
                [(1920, 1080), (1536, 864), (1366, 768), (1280, 720), (1024, 600)]
                if full
                else [(1366, 768), (1024, 600)]
            ):
                t.set_viewport_size(dict(width=w, height=h))
                data = t.evaluate(self.geo)
                assert abs(data["dpr"] - z / 100) < 0.01
                self.log("matrix2", id=key, w=w, h=h, z=z, **data)
                if w == 1024 and (z == 150 or not full):
                    t.screenshot(path=self.out / (key + "-small.png"), full_page=False)
            t.set_viewport_size(dict(width=1366, height=768))

    def close(self):
        if self.extra:
            for page in self.pages.values():
                page.context.close()
        self.engine.close()
        for ctx in self.ctx.values():
            ctx.close()
        for tmp in self.profiles:
            tmp.cleanup()
