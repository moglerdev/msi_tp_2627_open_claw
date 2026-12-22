#!/usr/bin/env python3
"""GLiNER / GLiNER2 implementation of the detector's /extract API for benchmarks.

Same model (fastino/gliner2-privacy-filter-PII-multi), same windows
(2000 characters, 300 overlap). The 19 default labels of the real service are
estimated here; results are therefore an approximation, a run against the real
proxy is authoritative (bench.py --proxy http://<proxy-host>:9112).

  uv run --project benchmarks/pseudonymization \
    benchmarks/pseudonymization/pii-local.py --backend gliner2
"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LABELS = [
    "person",
    "date_of_birth",
    "email",
    "phone_number",
    "address",
    "city",
    "postal_code",
    "government_id",
    "passport_number",
    "tax_id",
    "iban",
    "account_number",
    "payment_card",
    "username",
    "ip_address",
    "password",
    "secret",
    "api_key",
    "access_token",
]
WIN, OVL = 2000, 300
DEFAULT_MODEL = "fastino/gliner2-privacy-filter-PII-multi"
MODEL = None
BACKEND = "gliner2"


def windows(text):
    if len(text) <= WIN:
        yield 0, text
        return
    s = 0
    while s < len(text):
        e = min(len(text), s + WIN)
        if e < len(text):
            sp = text.rfind(" ", s + WIN - OVL, e)
            e = sp if sp > s else e
        yield s, text[s:e]
        if e >= len(text):
            break
        ns = e - OVL
        sp = text.find(" ", ns)
        s = sp + 1 if 0 <= sp < e else ns


def extract(text, labels, thr):
    best = {}
    for off, chunk in windows(text):
        if BACKEND == "gliner2":
            result = MODEL.extract_entities(
                chunk,
                labels,
                threshold=thr,
                include_confidence=True,
                include_spans=True,
            )
            entities = [
                (label, entity)
                for label, items in (result.get("entities") or {}).items()
                for entity in items
            ]
            for label, entity in entities:
                start, end = off + entity["start"], off + entity["end"]
                score = float(entity.get("confidence", 1.0))
                if (start, end) not in best or best[(start, end)][1] < score:
                    best[(start, end)] = (label, score)
        else:
            for entity in MODEL.predict_entities(chunk, labels, threshold=thr):
                start, end = off + entity["start"], off + entity["end"]
                score = float(entity.get("score", 1.0))
                if (start, end) not in best or best[(start, end)][1] < score:
                    best[(start, end)] = (entity["label"], score)
    return [
        {"start": start, "end": end, "label": label, "score": score, "text": text[start:end]}
        for (start, end), (label, score) in sorted(best.items())
    ]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        d = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_GET(self):
        if self.path == "/health":
            self._send({"ok": True, "backend": BACKEND})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/extract":
            self.send_error(404)
            return
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(
            {
                "entities": extract(
                    b.get("text", ""), b.get("labels") or LABELS, float(b.get("threshold", 0.5))
                )
            }
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_port", nargs="?", type=int, help="legacy positional port")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--backend", choices=("gliner2", "gliner"), default="gliner2")
    args = parser.parse_args()
    port = args.port if args.port is not None else (args.legacy_port or 9111)
    BACKEND = args.backend
    if BACKEND == "gliner2":
        from gliner2 import GLiNER2

        MODEL = GLiNER2.from_pretrained(args.model)
    else:
        from gliner import GLiNER

        MODEL = GLiNER.from_pretrained(args.model)
    print(f"Loaded {args.model} using {BACKEND}; listening on 127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
