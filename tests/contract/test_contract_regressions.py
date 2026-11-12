"""验证合同检查能发现违规，同时允许不改变语义的源码变化。"""

from copy import deepcopy

import pytest

import test_architecture_boundaries as architecture
import test_domain_io_ports as domain_io
import test_package_dependency_graph as dependencies
import test_web_sse_event_goldens as events


def test_domain_io_contract_rejects_missing_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(domain_io, "DOMAIN_ROOT", tmp_path / "missing")
    with pytest.raises(AssertionError, match="未找到 Python 源码"):
        domain_io.test_compressor_domains_use_ports_for_filesystem_io()


def test_domain_io_contract_rejects_filesystem_access(monkeypatch, tmp_path):
    (tmp_path / "domain.py").write_text("open('example.csv')\n", encoding="utf-8")
    monkeypatch.setattr(domain_io, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(domain_io, "DOMAIN_ROOT", tmp_path)
    with pytest.raises(AssertionError, match="open"):
        domain_io.test_compressor_domains_use_ports_for_filesystem_io()


@pytest.mark.parametrize(
    "statement",
    [
        "import engine_agent.web",
        "from engine_agent.web import probe",
        "from engine_agent import web",
        "from ..web import probe",
        "from .. import web",
    ],
)
def test_layer_contracts_reject_equivalent_upward_imports(monkeypatch, tmp_path, statement):
    package = tmp_path / "engine_agent"
    (package / "core").mkdir(parents=True)
    (package / "core" / "probe.py").write_text(statement + "\n", encoding="utf-8")
    for module, check in (
        (architecture, architecture.test_core_layer_stays_framework_and_layer_pure),
        (dependencies, dependencies.test_low_layers_do_not_import_high_layers_or_legacy_tools),
    ):
        monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
        monkeypatch.setattr(module, "PACKAGE_ROOT", package)
        with pytest.raises(AssertionError, match="engine_agent.web"):
            check()


@pytest.mark.parametrize("change", ["layout", "fields", "missing_exit"])
def test_event_census_ignores_layout_but_rejects_contract_changes(monkeypatch, change):
    entries = deepcopy(
        events.CENSUS_GOLDEN["producer_callsites"]
        + events.CENSUS_GOLDEN["transport_exemptions"]
    )
    for entry in entries:
        entry["site"]["line"] += 100
    if change == "fields":
        entry = next(
            value for value in entries
            if "event_schemas" in value and "fields" in value["source"]
        )
        entry["source"]["fields"]["unexpected_field"] = "string"
    elif change == "missing_exit":
        # 同一函数有多个出口，删除一个也必须被发现。
        entry = next(
            value for value in entries
            if value["site"]["function"] == "_optimization_expert_node_body"
        )
        entries.remove(entry)
    monkeypatch.setattr(events, "_event_exit_census", lambda: entries)
    check = events.test_ast_census_requires_a_contract_or_transport_exemption_for_every_event_exit
    if change == "layout":
        check()
    else:
        with pytest.raises(AssertionError):
            check()
