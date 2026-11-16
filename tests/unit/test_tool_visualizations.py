from engine_agent.orchestration.presentation.tool_views import tool_visualizations
from engine_agent.web.services.simulation_runs import _computation_status


def test_overall_design_projects_pareto_without_static_engine_image():
    data = {"visualization_path": "/api/artifacts/a_1111111111111111",
            "pareto_plot_path": "/api/artifacts/a_2222222222222222"}
    views = tool_visualizations(data, component_id="performance")
    assert len(views) == 1
    assert views[0]["image_path"] == data["pareto_plot_path"]
    assert views[0]["label"] == "Pareto 分布图"
    assert views[0]["type"] == "design"
    assert tool_visualizations({"image_path": data["visualization_path"]}, component_id="performance")


def test_tool_images_keep_owner_and_chat_target_without_duplicate_fallback():
    image = "/api/artifacts/a_1111111111111111"
    views = tool_visualizations(
        {"images": [{"image_path": image, "label": "50%叶高"}], "visualization_path": image},
        component_id="turbine",
        run_id="r_1111111111111111",
        display_target="chat_only",
    )
    assert len(views) == 1
    assert views[0]["component_id"] == "turbine"
    assert views[0]["display_target"] == "chat_only"
    assert views[0]["run_id"] == "r_1111111111111111"
    assert views[0]["label"] == "50%叶高"


def test_turbine_views_preserve_scene_and_compressor_single_plot_is_visible():
    views = tool_visualizations(
        {
            "visualization_all_schemes": [
                {
                    "image_path": "/api/artifacts/a_1111111111111111",
                    "json_path": "/api/artifacts/a_2222222222222222",
                },
                {"image_artifact_id": "a_1111111111111111"},
            ]
        },
        component_id="turbine",
    )
    assert len(views) == 1
    assert views[0]["json_path"].endswith("a_2222222222222222")
    assert tool_visualizations(
        {"plot_path": "/api/artifacts/a_3333333333333333"}, component_id="compressor"
    )


def test_published_results_do_not_hide_domain_failure_or_stop():
    for stored in ("succeeded", "recovered"):
        for domain, expected in (
            ("error", "failed"),
            ("stopped", "cancelled"),
            ("partial", "partial"),
            ("success", "completed"),
        ):
            assert _computation_status({"status": stored}, {"domain_status": domain}) == expected
