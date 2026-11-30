def test_removed_endpoints_are_absent():
    from app.main import app
    paths = {route.path for route in app.routes}
    assert not any('/models/llm' in path or '/tools/local-video-merge' in path for path in paths)
    assert not any('/projects/' in path and path.endswith('/preview') for path in paths)
    assert not any(path.endswith('/subtitles/alignment') for path in paths)
    assert '/projects/{project_id}/render/scenes/{scene_id}' not in paths
    assert '/api/projects/{project_id}/render/scenes/{scene_id}' not in paths
