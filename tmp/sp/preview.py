"""前端预览：/web/* 取 worktree 的新前端，其余 GET 只读转发到线上后台 127.0.0.1:8765；写请求一律拒绝（不碰线上配置）。"""
import http.server
import os
import urllib.request

WEB = "/home/fox/projects/fate-wheel-rts/web"
UP = "http://127.0.0.1:8765"


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/web", "/web/"):
            self.send_response(302)
            self.send_header("Location", "/web/console.html")
            self.end_headers()
            return
        if path.startswith("/web/"):
            fp = os.path.normpath(os.path.join(WEB, path[5:]))
            if not fp.startswith(WEB) or not os.path.isfile(fp):
                return self._send(404, b"not found", "text/plain")
            ct = {".html": "text/html", ".js": "application/javascript", ".css": "text/css"}.get(os.path.splitext(fp)[1], "application/octet-stream")
            with open(fp, "rb") as f:
                return self._send(200, f.read(), ct + "; charset=utf-8")
        try:
            with urllib.request.urlopen(UP + self.path, timeout=60) as r:
                return self._send(r.status, r.read(), r.headers.get("Content-Type", "application/json"))
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read(), "application/json")

    def _deny(self):
        self._send(403, '{"error": "预览环境不保存（只读）"}'.encode(), "application/json; charset=utf-8")

    do_PUT = do_POST = do_DELETE = _deny


http.server.ThreadingHTTPServer(("127.0.0.1", 8790), H).serve_forever()
