from pathlib import Path

from engine_agent.engineering.compressor.geometry.atomic import (
    copy_files_to_new_folder,
    generate_geomturbo,
)
from engine_agent.engineering.compressor.geometry.status import (
    is_geomturbo_based_on_cfx_seed,
)


def test_geometry_executable_control_file_uses_working_directory_relative_paths(
    tmp_path,
):
    dependencies = tmp_path / "dependencies"
    dependencies.mkdir()
    for name in ("geometry.exe", "rotor.txt"):
        (dependencies / name).write_text(name, encoding="utf-8")

    destination = tmp_path / ("long-working-directory-" * 8) / "folder_7"
    copy_files_to_new_folder(
        dependencies,
        destination,
        ["geometry.exe", "rotor.txt"],
        7,
    )

    assert (destination / "BGin.dat").read_text(encoding="utf-8").splitlines() == [
        "processed_data.txt",
        "7.prt",
    ]


def test_generate_geomturbo_uses_template_section_count(tmp_path):
    template = tmp_path / "template.geomTurbo"
    template.write_text(
        "HEADER\n"
        "NI_BEGIN nibladegeometry\n"
        "blade_tangential_definition 1\n"
        "suction\nSECTIONAL\n2\n"
        "old blade data\n"
        "NI_END nibladegeometry\n"
        "TAIL\n",
        encoding="utf-8",
    )
    case_dir = tmp_path / "output" / "folder_1"
    case_dir.mkdir(parents=True)
    dat_rows = [
        "ROW NO 1",
        "2 2 2 1 0.001 0.0",
        "0 10 100",
        "1 11 101",
        "2 12 102",
        "3 13 103",
        "10 20 200",
        "11 21 201",
        "12 22 202",
        "13 23 203",
    ]
    (case_dir / "1_BladeIn_SM.dat").write_text(
        "\n".join(dat_rows) + "\n",
        encoding="utf-8",
    )

    output = Path(generate_geomturbo(1, template, tmp_path / "output"))
    content = output.read_text(encoding="utf-8")

    assert "suction\nSECTIONAL\n2\n" in content
    assert "pressure\nSECTIONAL\n2\n" in content
    assert content.count("# section") == 4
    assert "100.000000 10.000000 0.000000" in content
    assert "old blade data" not in content
    assert "NI_END nibladegeometry\nTAIL" in content
    assert output.with_name("1_scaled.geomTurbo").is_file()
    assert is_geomturbo_based_on_cfx_seed(output, template)

    mixed_geometry = tmp_path / "mixed.geomTurbo"
    mixed_geometry.write_text(
        content.replace("HEADER\n", "OTHER TEMPLATE\n", 1),
        encoding="utf-8",
    )
    assert not is_geomturbo_based_on_cfx_seed(mixed_geometry, template)
