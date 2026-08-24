from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine_agent.engineering.compressor.cfd.convergence import (
    ConvergenceRecord,
    IncrementalCfxOutReader,
    assess_cfx_convergence,
    assess_convergence_records,
    capture_output_cursor,
    create_convergence_artifacts,
    normalise_equation_name,
    parse_completed_cfx_out,
    parse_out_file_direct,
    resolve_output_start,
)


def _iteration(
    number: int,
    rows: list[tuple[str, str, str, str]],
    *,
    close: bool = True,
) -> str:
    body = [
        f" OUTER LOOP ITERATION = {number}   CPU SECONDS = {number * 1.25:E}\n",
        "| Equation | Rate | RMS Res | Max Res | Linear Solution |\n",
        "+--------------------------------------------------------+\n",
    ]
    body.extend(
        f"| {equation} | {rate} | {rms} | {maximum} | OK |\n"
        for equation, rate, rms, maximum in rows
    )
    if close:
        body.append("+--------------------------------------------------------+\n")
    return "".join(body)


@pytest.mark.unit
def test_parser_accepts_arbitrary_equations_and_keeps_open_iteration_pending(
    tmp_path: Path,
):
    output = tmp_path / "case.out"
    output.write_text(
        _iteration(
            1,
            [
                ("U-Mom", "0.0", "1.0E-3", "2.0E-3"),
                ("H-Energy", "1.0D-1", "2.0D-4", "3.0D-4"),
                ("K-TurbKE", "2.0e-1", "3.0e-4", "4.0e-4"),
            ],
        )
        + _iteration(
            2,
            [
                ("U-Mom", "0", "1e-5", "2e-5"),
                ("H-Energy", "0", "2e-5", "3e-5"),
            ],
            close=False,
        ),
        encoding="utf-8",
    )

    records = parse_completed_cfx_out(output)

    assert {record.equation for record in records} == {
        "U-Mom",
        "H-Energy",
        "K-TurbKE",
    }
    assert {record.iteration for record in records} == {1}
    assert next(record for record in records if record.equation == "H-Energy").rate == 0.1


@pytest.mark.unit
def test_headerless_legacy_rows_remain_compatible_without_faking_convergence(
    tmp_path: Path,
):
    output = tmp_path / "legacy.out"
    output.write_text(
        "OUTER LOOP ITERATION = 1\n"
        "| U-Mom | 1.0E+00 | 1.0E-03 |\n"
        "OUTER LOOP ITERATION = 2\n"
        "| U-Mom | 1.0E+00 | 1.0E-04 |",
        encoding="utf-8",
    )

    completed = parse_completed_cfx_out(output)
    legacy = parse_out_file_direct(output)
    assessment = assess_cfx_convergence(output)

    assert [record.iteration for record in completed] == [1]
    assert completed[0].max_res != completed[0].max_res
    assert legacy == {
        "case_name": "legacy.out",
        "current_iteration": 1,
        "variables": {
            "U-Mom": {
                "iterations": [1],
                "rms_res": [1.0e-3],
            }
        },
    }
    assert assessment["status"] == "unknown"


@pytest.mark.unit
def test_parser_uses_reordered_header_names_and_unterminated_end_marker(
    tmp_path: Path,
):
    output = tmp_path / "variant.out"
    output.write_text(
        "OUTER   LOOP ITERATION = 7 CPU SECONDS = 2.5D+01\n"
        "| Linear Solution | Maximum Residual | Equation | RMS Residual | Rate |\n"
        "+--------------------------------------------------------------------+\n"
        "| OK | 9.0D-4 | H-Energy | 8.0D-5 | 1.5D-1 |\n"
        "End of solution stage.",
        encoding="utf-8",
    )

    records = parse_completed_cfx_out(output)

    assert len(records) == 1
    assert records[0].iteration == 7
    assert records[0].cpu_seconds == 25.0
    assert records[0].equation == "H-Energy"
    assert records[0].rate == 0.15
    assert records[0].rms_res == 8.0e-5
    assert records[0].max_res == 9.0e-4


@pytest.mark.unit
def test_malformed_residual_row_makes_assessment_unknown(tmp_path: Path):
    output = tmp_path / "malformed.out"
    output.write_text(
        "OUTER LOOP ITERATION = 1\n"
        "| Equation | Rate | RMS Res | Max Res | Status |\n"
        "| U-Mom | 0 | 1e-5 | 2e-5 | OK |\n"
        "| H-Energy | 0 | invalid-3 | 2e-5 | FAILED |\n"
        "+------------------------------------------------+\n",
        encoding="utf-8",
    )
    from engine_agent.engineering.compressor.cfd.convergence import (
        assess_cfx_convergence,
    )

    assessment = assess_cfx_convergence(output)

    assert assessment["status"] == "unknown"
    assert "无法解析" in assessment["reasons"][0]


@pytest.mark.unit
def test_cursor_detects_append_rewrite_truncation_and_tail_marker_collision(
    tmp_path: Path,
):
    output = tmp_path / "case.out"
    old_prefix = b"A" * 4096
    shared_tail = b"tail-marker" * 128
    output.write_bytes(old_prefix + shared_tail)
    cursor = capture_output_cursor(output, marker_bytes=len(shared_tail))

    with output.open("ab") as handle:
        handle.write(b"\nnew run")
    assert resolve_output_start(output, cursor) == cursor.start_position

    output.write_bytes(b"B" * 4096 + shared_tail + b"\nnew run")
    assert resolve_output_start(output, cursor) == 0

    output.write_bytes(b"short")
    assert resolve_output_start(output, cursor) == 0


@pytest.mark.unit
def test_incremental_reader_only_consumes_new_complete_utf8_lines(tmp_path: Path):
    output = tmp_path / "case.out"
    output.write_text(_iteration(1, [("U-Mom", "0", "1e-3", "2e-3")]), encoding="utf-8")
    cursor = capture_output_cursor(output)
    reader = IncrementalCfxOutReader(output, cursor=cursor, log_tail_chars=10000)

    with output.open("ab") as handle:
        handle.write(_iteration(2, [("H-Energy", "0", "1e-5", "2e-5")]).encode("utf-8"))
        handle.write("中文半行".encode("utf-8")[:-1])
    first = reader.snapshot()
    first_bytes = reader.bytes_read
    assert first["records"] == []
    assert first["current_iteration"] == 0
    assert first["pending_iteration"] == 2
    assert "中文半" not in first["log_tail"]

    second = reader.snapshot()
    assert reader.bytes_read == first_bytes
    assert second["records"] == first["records"]

    with output.open("ab") as handle:
        handle.write("行".encode("utf-8")[-1:] + b"\n")
    third = reader.snapshot()
    assert "中文半行" in third["log_tail"]
    assert third["records"] == []

    with output.open("ab") as handle:
        handle.write(b"OUTER LOOP ITERATION = 3\n")
    fourth = reader.snapshot()
    assert [item["equation"] for item in fourth["records"]] == ["H-Energy"]
    assert fourth["current_iteration"] == 2
    assert fourth["pending_iteration"] == 3


@pytest.mark.unit
def test_multiple_tables_publish_one_deduplicated_outer_iteration_batch(
    tmp_path: Path,
):
    output = tmp_path / "multi-table.out"
    output.write_text("", encoding="utf-8")
    reader = IncrementalCfxOutReader(output, cursor=capture_output_cursor(output))

    with output.open("a", encoding="utf-8") as handle:
        handle.write(
            _iteration(
                1,
                [
                    ("U-Mom", "0", "1e-3", "2e-3"),
                    ("Wall Scale", "0", "2e-3", "3e-3"),
                ],
            )
        )
    after_first_table = reader.snapshot()

    with output.open("a", encoding="utf-8") as handle:
        handle.write(
            "| Equation | Rate | RMS Res | Max Res |\n"
            "| U_Mom | 0 | 7e-4 | 8e-4 |\n"
            "| H-Energy | 0 | 5e-4 | 6e-4 |\n"
            "+--------------------------------------+\n"
        )
    after_second_table = reader.snapshot()

    with output.open("a", encoding="utf-8") as handle:
        handle.write("OUTER LOOP ITERATION = 2\n")
    published = reader.snapshot()

    assert after_first_table["records"] == []
    assert after_second_table["records"] == []
    by_equation = {normalise_equation_name(item["equation"]): item for item in published["records"]}
    assert set(by_equation) == {"umom", "wallscale", "henergy"}
    assert by_equation["umom"]["equation"] == "U_Mom"
    assert by_equation["umom"]["rms_res"] == pytest.approx(7e-4)
    assert published["current_iteration"] == 1
    assert published["pending_iteration"] == 2


@pytest.mark.unit
def test_finalization_discards_an_open_tail_but_publishes_closed_tables(
    tmp_path: Path,
):
    output = tmp_path / "truncated.out"
    output.write_text("", encoding="utf-8")
    reader = IncrementalCfxOutReader(output, cursor=capture_output_cursor(output))
    output.write_text(
        _iteration(1, [("U-Mom", "0", "1e-3", "2e-3")])
        + "| Equation | Rate | RMS Res | Max Res |\n"
        + "| H-Energy | 0 | 5e-4 | 6e-4 |\n",
        encoding="utf-8",
    )

    records = reader.records(finalize=True)

    assert [(item.iteration, item.equation) for item in records] == [(1, "U-Mom")]


@pytest.mark.unit
def test_incremental_reader_closes_unterminated_separator_only_when_finalized(
    tmp_path: Path,
):
    output = tmp_path / "case.out"
    output.write_text("", encoding="utf-8")
    reader = IncrementalCfxOutReader(output, cursor=capture_output_cursor(output))
    output.write_text(
        "OUTER LOOP ITERATION = 1\n"
        "| Equation | Rate | RMS Res | Max Res |\n"
        "| U-Mom | 0 | 1e-5 | 2e-5 |\n"
        "+--------------------------------------+",
        encoding="utf-8",
    )

    assert reader.records() == []
    records = reader.records(finalize=True)

    assert len(records) == 1
    assert records[0].iteration == 1


@pytest.mark.unit
def test_assessment_uses_one_final_iteration_and_has_tri_state():
    records = [
        ConvergenceRecord(1, 1.0, "U-Mom", 0.0, 1e-3, 2e-3),
        ConvergenceRecord(1, 1.0, "P-Mass", 0.0, 1e-3, 2e-3),
        ConvergenceRecord(2, 2.0, "U-Mom", 0.0, 1e-5, 1e-4),
    ]
    stopped_subsystem = assess_convergence_records(records)
    assert stopped_subsystem["status"] == "converged"
    assert stopped_subsystem["final_iteration"] == 2
    assert stopped_subsystem["equations"] == ["U-Mom"]
    assert stopped_subsystem["missing_equations"] == []

    boundary = assess_convergence_records(
        [
            ConvergenceRecord(1, 1.0, "U-Mom", 0.0, 1e-4, 1e-3),
        ]
    )
    assert boundary["status"] == "converged"

    nonfinite = assess_convergence_records(
        [ConvergenceRecord(1, 1.0, "U-Mom", 0.0, float("nan"), 1e-4)]
    )
    assert nonfinite["status"] == "unknown"
    assert nonfinite["latest_residuals"]["U-Mom"]["rms_res"] is None


@pytest.mark.unit
def test_real_solver_tail_publishes_iteration_150_and_ignores_later_tables(
    tmp_path: Path,
):
    output = tmp_path / "real-tail.out"
    output.write_text("", encoding="utf-8")
    reader = IncrementalCfxOutReader(output, cursor=capture_output_cursor(output))
    with output.open("a", encoding="utf-8") as handle:
        handle.write(
            "+--------------------------------------------------------------------+\n"
            "|            Host Memory Information (Mbytes): Solver                |\n"
            "+--------------------------------------------------------------------+\n"
            "|          Host           |     System     |   Allocated    |   %    |\n"
            "| fastcomputer1           |     65293.18   |        49.62   |   0.08 |\n"
            "+--------------------------------------------------------------------+\n"
            + _iteration(
                149,
                [
                    ("U-Mom", "0", "8e-5", "8e-4"),
                    ("Wall Scale", "0", "5e-5", "5e-4"),
                ],
            )
            + "OUTER LOOP ITERATION = 150 CPU SECONDS = 1.875E+02\n"
        )

    running = reader.snapshot()
    assert running["current_iteration"] == 149
    assert running["pending_iteration"] == 150

    with output.open("a", encoding="utf-8") as handle:
        handle.write(
            "| Equation | Rate | RMS Res | Max Res | Linear Solution |\n"
            "+--------------------------------------------------------+\n"
            "| U_Mom | 0 | 7e-5 | 7e-4 | OK |\n"
            "| H-Energy | 0 | 6e-5 | 6e-4 | OK |\n"
            "+--------------------------------------------------------+\n"
            "CFD Solver finished\n"
            "| Boundary | Mass Flow | Area Average Pressure |\n"
            "| Outlet | 14.93 | 151325 |\n"
        )

    finished = reader.snapshot()
    final_records = [record for record in finished["records"] if record["iteration"] == 150]
    assert finished["current_iteration"] == 150
    assert finished["pending_iteration"] is None
    assert {record["equation"] for record in final_records} == {
        "U_Mom",
        "H-Energy",
    }
    assessment = assess_convergence_records(reader.records())
    assert assessment["status"] == "converged"
    assert assessment["final_iteration"] == 150
    assert "Wall Scale" not in assessment["equations"]
    assert "Boundary" not in assessment["equations"]


@pytest.mark.unit
def test_final_valid_equation_over_limit_is_not_converged() -> None:
    assessment = assess_convergence_records(
        [
            ConvergenceRecord(149, 1.0, "Wall Scale", 0.0, 1e-5, 1e-4),
            ConvergenceRecord(150, 2.0, "U-Mom", 0.0, 2e-4, 2e-3),
        ]
    )

    assert assessment["status"] == "not_converged"
    assert assessment["converged"] is False
    assert assessment["missing_equations"] == []


@pytest.mark.unit
def test_convergence_artifacts_include_csv_png_and_json(tmp_path: Path):
    assessment, artifacts = create_convergence_artifacts(
        [ConvergenceRecord(1, 1.0, "U-Mom", 0.0, 1e-5, 2e-5)],
        tmp_path / "diagnostics",
        rms_limit=1e-4,
        max_limit=1e-3,
    )

    assert assessment["status"] == "converged"
    assert set(artifacts) == {"csv", "json", "png"}
    assert all(Path(path).is_file() for path in artifacts.values())
    saved = json.loads(Path(artifacts["json"]).read_text(encoding="utf-8"))
    assert saved["final_iteration"] == 1
