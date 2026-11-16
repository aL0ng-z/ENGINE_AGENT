from __future__ import annotations

import json

import pytest

from engine_agent.web.services.progress import ProgressBroker
from engine_agent.platform.public_payload import (
    MAX_PUBLIC_COLLECTION_ITEMS,
    MAX_PUBLIC_DEPTH,
    MAX_PUBLIC_TEXT_CHARS,
    PUBLIC_PATH_REDACTION,
    PUBLIC_TRUNCATION_MARKER,
    sanitize_public_payload,
    sanitize_public_text,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            r"solver failed at C:\runtime\runs\r_0123456789abcdef\result.dat retry later",
            f"solver failed at {PUBLIC_PATH_REDACTION}",
        ),
        (
            r"share \\solver-host\case-data\mesh.cgns unavailable",
            f"share {PUBLIC_PATH_REDACTION}",
        ),
        (
            "missing /srv/engine-agent/runs/result.res; retry later",
            f"missing {PUBLIC_PATH_REDACTION}; retry later",
        ),
        (
            r"failed at C:\Program Files\ANSYS Inc\case.res; retry",
            f"failed at {PUBLIC_PATH_REDACTION}; retry",
        ),
        (
            r"failed at \\solver-host\case-data\Program Files\case.res; retry",
            f"failed at {PUBLIC_PATH_REDACTION}; retry",
        ),
        (
            "failed at /srv/my solver data/case.res; retry",
            f"failed at {PUBLIC_PATH_REDACTION}; retry",
        ),
    ],
)
def test_public_text_redacts_embedded_absolute_paths(raw, expected):
    assert sanitize_public_text(raw) == expected


def test_public_text_preserves_artifact_urls_urls_relative_paths_and_colons():
    artifact = "/api/artifacts/a_0123456789abcdef"
    monitor_activation = (
        "/api/sessions/monitor-session/simulation-runs/" "r_0123456789abcdef/monitor/activate"
    )
    text = (
        f"artifact={artifact}; model:gpt-5.6; "
        f"monitor={monitor_activation}; "
        "https://viewer.example.test/?artifact_id=a_0123456789abcdef; "
        "relative=results/report.csv"
    )
    assert sanitize_public_text(text) == text


def test_public_text_preserves_slashes_inside_unicode_labels():
    text = "方案/版本、入口/出口与 Scheme/Version"

    assert sanitize_public_text(text) == text


@pytest.mark.parametrize("text", [
    "10000 m / 0.8 / RP3 / 413 N / 0.88 kg/s",
    "two_target_relative_error_sum / SFC",
    "100000 Pa / 90000 Pa；入口 / 出口；1/5 扇区",
])
def test_public_text_preserves_engineering_slash_separators(text):
    assert sanitize_public_text(text) == text


def test_public_payload_recurses_through_keys_values_and_location_fields():
    artifact = "/api/artifacts/a_fedcba9876543210"
    payload = {
        r"key-C:\runtime\secret": {
            "message": r"failed reading C:\runtime\solver\case.def",
            "source_file": r"C:\runtime\solver\case.def",
            "nested": [
                {"detail": "source /opt/turbo/private.dat is invalid"},
                {"artifact_url": artifact},
            ],
        }
    }

    assert sanitize_public_payload(payload) == {
        f"key-{PUBLIC_PATH_REDACTION}": {
            "message": f"failed reading {PUBLIC_PATH_REDACTION}",
            "source_file": None,
            "nested": [
                {"detail": f"source {PUBLIC_PATH_REDACTION}"},
                {"artifact_url": artifact},
            ],
        }
    }


def test_public_payload_is_bounded_and_cycle_safe():
    long_text = "safe:" + ("x" * (MAX_PUBLIC_TEXT_CHARS + 100))
    sanitized = sanitize_public_text(long_text)
    assert len(sanitized) == MAX_PUBLIC_TEXT_CHARS + len(PUBLIC_TRUNCATION_MARKER)
    assert sanitized.endswith(PUBLIC_TRUNCATION_MARKER)

    cyclic: list[object] = []
    cyclic.append(cyclic)
    assert sanitize_public_payload(cyclic) == [[]]

    many = list(range(MAX_PUBLIC_COLLECTION_ITEMS + 10))
    assert len(sanitize_public_payload(many)) == MAX_PUBLIC_COLLECTION_ITEMS

    nested: object = "leaf"
    for _ in range(MAX_PUBLIC_DEPTH + 3):
        nested = [nested]
    assert "leaf" not in repr(sanitize_public_payload(nested))


def test_progress_broker_redacts_every_public_string_before_backlog_and_sse():
    broker = ProgressBroker()
    artifact = "/api/artifacts/a_aaaaaaaaaaaaaaaa"
    secret = r"C:\runtime\runs\r_bbbbbbbbbbbbbbbb\result.res"
    broker.publish(
        "public-redaction",
        {
            "type": "error",
            "stage": "error",
            "message": f"solver failed at {secret}",
            "detail": {"trace": f"open({secret})", "artifact": artifact},
        },
    )

    event = json.loads(broker.backlogs["public-redaction"][0])
    serialized = json.dumps(event)
    assert secret not in serialized
    assert event["message"] == f"solver failed at {PUBLIC_PATH_REDACTION}"
    assert event["detail"] == {
        "trace": f"open({PUBLIC_PATH_REDACTION})",
        "artifact": artifact,
    }
