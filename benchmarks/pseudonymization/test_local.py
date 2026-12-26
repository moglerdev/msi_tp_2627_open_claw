import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "pseudonymization_pii_local", Path(__file__).resolve().parent / "pii-local.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_PII_LOCAL = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PII_LOCAL)


def test_default_model_uses_canonical_service_labels() -> None:
    assert _PII_LOCAL.model_labels(_PII_LOCAL.DEFAULT_MODEL) == _PII_LOCAL.LABELS


def test_label_maps_round_trip_without_collisions() -> None:
    for model, mapping in _PII_LOCAL.MODEL_LABEL_MAPS.items():
        query_labels = _PII_LOCAL.model_labels(model)
        assert len(query_labels) == len({label.lower() for label in query_labels})
        assert all(canonical in _PII_LOCAL.LABELS for canonical in mapping)
        for canonical, model_label in mapping.items():
            assert _PII_LOCAL.canonical_label(model, model_label) == canonical
        for label in query_labels:
            assert _PII_LOCAL.canonical_label(model, label) in _PII_LOCAL.LABELS


def test_model_card_label_names_map_back_to_service_labels() -> None:
    assert _PII_LOCAL.model_labels(
        "urchade/gliner_multi_pii-v1",
        ["phone_number", "payment_card", "tax_id"],
    ) == ["phone number", "credit card number", "tax identification number"]
    assert (
        _PII_LOCAL.canonical_label("urchade/gliner_multi_pii-v1", "phone number") == "phone_number"
    )

    assert _PII_LOCAL.model_labels(
        "E3-JSI/gliner-multi-pii-domains-v1",
        ["person", "date_of_birth"],
    ) == ["name", "date of birth"]
    assert _PII_LOCAL.canonical_label("E3-JSI/gliner-multi-pii-domains-v1", "name") == "person"

    assert _PII_LOCAL.model_labels(
        "knowledgator/gliner-pii-small-v1.0",
        [
            "person",
            "date_of_birth",
            "email",
            "address",
            "city",
            "postal_code",
            "government_id",
            "payment_card",
        ],
    ) == [
        "name",
        "dob",
        "email address",
        "location address",
        "location city",
        "location zip",
        "ssn",
        "credit card",
    ]
    assert (
        _PII_LOCAL.canonical_label("knowledgator/gliner-pii-base-v1.0", "location zip")
        == "postal_code"
    )


class _FakeGliner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def predict_entities(self, text: str, labels: list[str], threshold: float):
        self.calls.append(labels)
        return [{"start": 0, "end": 4, "label": labels[0], "score": 0.9}]


class _FakeGliner2:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def extract_entities(self, text: str, labels: list[str], **kwargs):
        self.calls.append(labels)
        return {"entities": {"email": [{"start": 0, "end": 7, "confidence": 0.8}]}}


def test_extract_maps_local_model_labels_back(monkeypatch) -> None:
    fake = _FakeGliner()
    monkeypatch.setattr(_PII_LOCAL, "MODEL", fake)
    monkeypatch.setattr(_PII_LOCAL, "BACKEND", "gliner")
    monkeypatch.setattr(_PII_LOCAL, "MODEL_NAME", "knowledgator/gliner-pii-small-v1.0")

    entities = _PII_LOCAL.extract("Jane Doe", ["person"], 0.5)

    assert fake.calls == [["name"]]
    assert entities == [{"start": 0, "end": 4, "label": "person", "score": 0.9, "text": "Jane"}]


def test_extract_maps_gliner2_labels_back(monkeypatch) -> None:
    fake = _FakeGliner2()
    monkeypatch.setattr(_PII_LOCAL, "MODEL", fake)
    monkeypatch.setattr(_PII_LOCAL, "BACKEND", "gliner2")
    monkeypatch.setattr(_PII_LOCAL, "MODEL_NAME", _PII_LOCAL.DEFAULT_MODEL)

    entities = _PII_LOCAL.extract("max@example.org", ["email"], 0.5)

    assert fake.calls == [["email"]]
    assert entities == [{"start": 0, "end": 7, "label": "email", "score": 0.8, "text": "max@exa"}]
