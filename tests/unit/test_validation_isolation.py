"""验收基线使用真实应用对象，但不访问用户运行目录。"""

from engine_agent.web.factory import create_app


def test_isolated_app_owns_temporary_database_and_registry(isolated_container, tmp_path):
    app = create_app(container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    assert services.container is isolated_container
    assert isolated_container.runtime_paths.state_db.is_relative_to(tmp_path)
    assert isolated_container.settings.asset_dir.is_relative_to(tmp_path)
    assert isolated_container.session_registry.store is isolated_container.session_repository
    assert isolated_container.session_repository.database_path.is_file()
