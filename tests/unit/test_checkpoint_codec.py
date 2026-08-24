from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage
import numpy as np
import pytest

from engine_agent.agents.session.codec import (
    CheckpointCodec,
    CheckpointTooLargeError,
    UnsupportedCheckpointValue,
    validate_checkpoint_stage,
)


def test_checkpoint_codec_round_trips_allowed_types(tmp_path):
    runtime = tmp_path / "runtime"
    codec = CheckpointCodec(runtime)
    state = {
        "messages": [HumanMessage(content="hello"), AIMessage(content="done")],
        "datetime": datetime(2026, 7, 21, 12, 30, tzinfo=timezone.utc),
        "date": date(2026, 7, 21),
        "path": runtime / "runs" / "r_0123456789abcdef" / "result",
        "scalar": np.int64(7),
    }

    restored = codec.loads(codec.dumps(state))

    assert [message.content for message in restored["messages"]] == ["hello", "done"]
    assert restored["datetime"] == state["datetime"]
    assert restored["date"] == state["date"]
    assert restored["path"] == state["path"].resolve()
    assert restored["scalar"] == 7
    assert type(restored["scalar"]) is int


def test_checkpoint_codec_maps_external_path_to_artifact_id(tmp_path):
    external = tmp_path / "assets" / "model.bin"
    codec = CheckpointCodec(
        tmp_path / "runtime",
        artifact_id_for_path=lambda path: "a_0123456789abcdef" if path == external else None,
    )

    assert codec.loads(codec.dumps({"model": external}))["model"] == "a_0123456789abcdef"


@pytest.mark.parametrize("value", [np.arange(3), object(), (1, 2)])
def test_checkpoint_codec_rejects_unknown_or_large_container_types(tmp_path, value):
    with pytest.raises(UnsupportedCheckpointValue):
        CheckpointCodec(tmp_path / "runtime").dumps({"value": value})


def test_checkpoint_codec_rejects_path_escape_and_oversize_payload(tmp_path):
    codec = CheckpointCodec(tmp_path / "runtime", max_bytes=128)
    with pytest.raises(UnsupportedCheckpointValue, match="artifact_id"):
        codec.dumps({"path": tmp_path / "outside.txt"})
    with pytest.raises(CheckpointTooLargeError, match="Artifact"):
        codec.dumps({"text": "x" * 512})


def test_checkpoint_stage_is_closed_enum():
    assert validate_checkpoint_stage("waiting") == "waiting"
    with pytest.raises(ValueError, match="checkpoint stage"):
        validate_checkpoint_stage("solver_specific_stage")
