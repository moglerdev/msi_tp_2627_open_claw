#!/usr/bin/env python3
"""GLiNER / GLiNER2 implementation of the detector's /extract API for benchmarks.

Same windows (2000 characters, 300 overlap) and the 19 default labels of the
real service. Local models may use different names for those labels; the
mapping to and from the service labels is defined in MODEL_LABEL_MAPS. Results
are therefore an approximation, a run against the real proxy is authoritative
(bench.py --proxy http://<proxy-host>:9112).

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
MODEL_NAME = DEFAULT_MODEL
BACKEND = "gliner2"

# Label names from the model cards, mapped from the service's canonical labels.
# Models not listed here are queried with the canonical labels unchanged.
GLINER_PII_LABELS = {
    "date_of_birth": "date of birth",
    "phone_number": "phone number",
    "postal_code": "postal code",
    "government_id": "national id number",
    "tax_id": "tax identification number",
    "account_number": "bank account number",
    "payment_card": "credit card number",
    "ip_address": "ip address",
    "api_key": "api key",
    "access_token": "access token",
}
KNOWLEDGATOR_LABELS = {
    "person": "name",
    "date_of_birth": "dob",
    "email": "email address",
    "phone_number": "phone number",
    "address": "location address",
    "city": "location city",
    "postal_code": "location zip",
    "government_id": "ssn",
    "passport_number": "passport number",
    "tax_id": "tax identification number",
    "account_number": "account number",
    "payment_card": "credit card",
    "ip_address": "ip address",
    "api_key": "api key",
    "access_token": "access token",
}
MODEL_LABEL_MAPS = {
    DEFAULT_MODEL: {},
    "urchade/gliner_multi_pii-v1": GLINER_PII_LABELS,
    "E3-JSI/gliner-multi-pii-domains-v1": {**GLINER_PII_LABELS, "person": "name"},
    "knowledgator/gliner-pii-small-v1.0": KNOWLEDGATOR_LABELS,
    "knowledgator/gliner-pii-base-v1.0": KNOWLEDGATOR_LABELS,
}


def model_labels(model, labels=LABELS):
    mapping = MODEL_LABEL_MAPS.get(model, {})
    return [mapping.get(label, label) for label in labels]


def canonical_label(model, label):
    mapping = MODEL_LABEL_MAPS.get(model, {})
    for canonical, model_label in mapping.items():
        if model_label.lower() == label.lower():
            return canonical
    return label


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
    query_labels = model_labels(MODEL_NAME, labels)
    best = {}
    for off, chunk in windows(text):
        if BACKEND == "gliner2":
            result = MODEL.extract_entities(
                chunk,
                query_labels,
                threshold=thr,
                include_confidence=True,
                include_spans=True,
            )
            entities = [
                (canonical_label(MODEL_NAME, label), entity)
                for label, items in (result.get("entities") or {}).items()
                for entity in items
            ]
            for label, entity in entities:
                start, end = off + entity["start"], off + entity["end"]
                score = float(entity.get("confidence", 1.0))
                if (start, end) not in best or best[(start, end)][1] < score:
                    best[(start, end)] = (label, score)
        else:
            for entity in MODEL.predict_entities(chunk, query_labels, threshold=thr):
                start, end = off + entity["start"], off + entity["end"]
                score = float(entity.get("score", 1.0))
                if (start, end) not in best or best[(start, end)][1] < score:
                    best[(start, end)] = (canonical_label(MODEL_NAME, entity["label"]), score)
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
    MODEL_NAME = args.model
    if BACKEND == "gliner2":
        from gliner2 import GLiNER2

        MODEL = GLiNER2.from_pretrained(args.model)
    else:
        from gliner import GLiNER

        MODEL = GLiNER.from_pretrained(args.model)
    print(f"Loaded {args.model} using {BACKEND}; listening on 127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
