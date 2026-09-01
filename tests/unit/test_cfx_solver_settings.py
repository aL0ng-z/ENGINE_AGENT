import pytest

from engine_agent.engineering.compressor.cfd.solver_settings import (
    CfxSolverSettingsError,
    apply_cfx_solver_settings,
    inject_cfx_pre_solver_settings,
)

_PRE_TEMPLATE = """>load filename=seed.def
> update
LIBRARY:
  CEL:
  END
END
>writeCaseFile filename=run.def
"""

_FULL_CCL = """FLOW: Flow Analysis 1
  DOMAIN: R0
    FLUID MODELS:
      TURBULENCE MODEL:
        Option = SST
      END
    END
  END
  SOLVER CONTROL:
    CONVERGENCE CONTROL:
      Maximum Number of Iterations = 500
      Minimum Number of Iterations = 1
    END
  END
  OUTPUT CONTROL:
    MONITOR OBJECTS:
      MONITOR POINT: Mass_in
        Option = Expression
      END
    END
    EFFICIENCY OUTPUT:
      Option = Full
    END
  END
END
"""


def test_inject_cfx_pre_solver_settings_places_update_before_case_write():
    rendered = inject_cfx_pre_solver_settings(
        _PRE_TEMPLATE,
        definition_file="run.def",
        max_iterations=420,
        turbulence_model="k epsilon",
    )

    assert "FLOW: Flow Analysis 1" in rendered
    assert "DOMAIN: R0" not in rendered
    assert "Maximum Number of Iterations = 420" in rendered
    assert "Option = k epsilon" in rendered
    assert rendered.index("Maximum Number of Iterations = 420") < rendered.index(">writeCaseFile")
    assert (
        rendered[rendered.index("FLOW: Flow Analysis 1") :]
        .split(
            ">writeCaseFile",
            maxsplit=1,
        )[0]
        .rstrip()
        .endswith("> update")
    )


def test_apply_cfx_solver_settings_replaces_full_ccl_fields_only():
    rendered = apply_cfx_solver_settings(
        _FULL_CCL,
        max_iterations=300,
        turbulence_model="SST",
    )

    assert "Maximum Number of Iterations = 300" in rendered
    assert "Maximum Number of Iterations = 500" not in rendered
    assert "Option = SST" in rendered
    assert "Minimum Number of Iterations = 1" in rendered
    assert "MONITOR POINT: Mass_in" in rendered
    assert "EFFICIENCY OUTPUT" in rendered


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("FLOW: Flow Analysis 1\nEND\n", "CONVERGENCE CONTROL"),
        (
            _FULL_CCL.replace("        Option = SST\n", ""),
            "Option",
        ),
    ],
)
def test_apply_cfx_solver_settings_rejects_incomplete_templates(content, error):
    with pytest.raises(CfxSolverSettingsError, match=error):
        apply_cfx_solver_settings(
            content,
            max_iterations=300,
            turbulence_model="SST",
        )


@pytest.mark.parametrize(
    ("iterations", "model"),
    [
        (0, "SST"),
        (True, "SST"),
        (300, "SST\nSOLVER CONTROL"),
    ],
)
def test_inject_cfx_pre_solver_settings_rejects_unsafe_values(iterations, model):
    with pytest.raises(CfxSolverSettingsError):
        inject_cfx_pre_solver_settings(
            _PRE_TEMPLATE,
            definition_file="run.def",
            max_iterations=iterations,
            turbulence_model=model,
        )


@pytest.mark.parametrize(
    "content",
    [
        ">load filename=seed.def\n> update\n",
        _PRE_TEMPLATE + ">writeCaseFile filename=second.def\n",
    ],
)
def test_inject_cfx_pre_solver_settings_requires_one_case_write(content):
    with pytest.raises(CfxSolverSettingsError, match=r">writeCaseFile.*实际为 [02] 次"):
        inject_cfx_pre_solver_settings(
            content,
            definition_file="run.def",
            max_iterations=300,
            turbulence_model="SST",
        )


def test_inject_cfx_pre_solver_settings_rejects_wrong_case_target():
    with pytest.raises(CfxSolverSettingsError, match="本次运行 DEF"):
        inject_cfx_pre_solver_settings(
            _PRE_TEMPLATE,
            definition_file="solve/run.def",
            max_iterations=300,
            turbulence_model="SST",
        )
