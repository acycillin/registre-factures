"""Fake Ollama for testing without the Spark: answers from tests/fixtures.json (made by tests/sample.py).

    python tests/fake_ollama.py [port]      (default 11499)
"""
import base64
import hashlib
import json
import pathlib
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FIX = json.loads((pathlib.Path(__file__).parent / "fixtures.json").read_text(encoding="utf-8"))
MODELS = ["qwen3.8:27b", "glm-ocr:latest", "gpt-oss:20b"]


def with_pages(ans, first):
    ans = dict(ans)
    ans["field_pages"] = {k: first for k, v in ans.items() if v not in (None, [], "")}
    return ans


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/api/tags":
            return self.reply({"models": [{"name": m} for m in MODELS]})
        if self.path == "/api/version":
            return self.reply({"version": "fake"})
        self.reply({"error": "not found"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model, msg = body["model"], body["messages"][0]
        prompt, images = msg["content"], msg.get("images", [])
        hashes = [hashlib.sha256(base64.b64decode(i)).hexdigest() for i in images]
        if model.split(":")[0] not in [m.split(":")[0] for m in MODELS]:
            return self.reply({"error": f"model '{model}' not found"}, 404)
        if model.startswith("glm-ocr"):
            text = FIX["pages"][hashes[0]]["ocr"]
        elif prompt.startswith("You are looking at ONE scanned page"):
            text = json.dumps(FIX["pages"][hashes[0]]["classify"])
        elif prompt.startswith("This is the second scan"):
            text = json.dumps(FIX["approvals"].get(hashes[0], {"approved_amount": None, "approval_text": None}))
        elif images:
            d = FIX["docs"][hashes[0][:16]]
            text = json.dumps(with_pages(d["a"], d["first_page"]))
        else:
            ids = re.findall(r"PAGE-ID ([0-9a-f]{16})", prompt)
            if ids:
                d = FIX["docs"][ids[0]]
            else:   # the PDF had a text layer, so no OCR call was made: recognise the page by its text
                first = int(re.search(r"SAMPLE PAGE (\d+)", prompt).group(1))
                d = next(x for x in FIX["docs"].values() if x["first_page"] == first)
            text = "```json\n" + json.dumps(with_pages(d["b"], d["first_page"])) + "\n```"
        self.reply({"message": {"role": "assistant", "content": text}, "done": True})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 11499
    print(f"fake ollama on http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
