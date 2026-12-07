"""用随机本地端口验证实际导航、真实点击、Fetch 响应及 Trace 关闭。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading

import XiaoMan as xm

root = Path(__file__).resolve().parent.parent
payload = json.dumps({"message": "XiaoMan 本地响应", "number": 7}, ensure_ascii=False).encode("utf-8")
html = """<!doctype html><meta charset="utf-8"><title>XiaoMan 本地测试</title>
<button id="search" style="width:120px;height:40px">搜索</button>
<script>window.clicked=[];document.getElementById('search').onclick=e=>{
clicked.push(e.isTrusted);fetch('/api').then(r=>r.json()).then(v=>window.received=v)};</script>""".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = payload if self.path == "/api" else html
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8" if self.path == "/api" else "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
worker = threading.Thread(target=server.serve_forever, name="xm-local-http")
worker.start()
try:
    with xm.launch(config_dir=root / "config") as browser:
        with browser.new_context() as context:
            page = context.new_page()
            response = page.goto(f"http://127.0.0.1:{server.server_port}/", timeout=15000)
            assert response.status == 200
            assert page.title() == "XiaoMan 本地测试"
            with page.expect_response("**/api", timeout=15000) as packet:
                page.locator("#search").click()
            assert packet.value.body() == payload
            page.wait_for_function("window.received && received.number===7", timeout=15000)
            assert page.evaluate("clicked") == [True]
            print("窗口尺寸：", page.evaluate("[innerWidth,innerHeight,outerWidth,outerHeight]"))
        assert context.close_report["trace"]["complete"]
        assert context.close_report["trace"]["write_failed"] == 0
        assert context.close_report["resources"]["valid"]
        print("通过：导航 200、真实点击、Fetch 正文和完整 Trace")
        print("运行材料目录：", browser.output_directory)
finally:
    server.shutdown()
    server.server_close()
    worker.join()
