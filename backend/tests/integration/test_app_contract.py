import unittest

from fastapi.routing import APIRoute

from app.main import app


class ProductionAppContractTests(unittest.TestCase):
    def test_only_active_module_routes_are_registered(self) -> None:
        routes = {
            (method, route.path)
            for route in app.routes
            if isinstance(route, APIRoute)
            for method in route.methods
        }
        required = {
            ("GET", "/api/health"),
            ("GET", "/api/tools/voice-generation/tasks"),
            ("GET", "/api/tools/youtube-downloads/tasks"),
            ("POST", "/api/tools/youtube-downloads/tasks"),
            ("POST", "/api/tools/voice-generation/plans/{plan_id}/tts"),
            ("POST", "/api/tools/voice-generation/tasks/{task_id}/subtitles"),
            ("PATCH", "/api/video-productions/{production_id}/release-date"),
            ("GET", "/api/standard-prompts"),
            ("POST", "/api/shot-books/preview"),
            ("POST", "/api/shot-books/import"),
            ("POST", "/api/shot-books/{book_id}/shots/{shot_id}/image-jobs"),
            ("POST", "/api/shot-books/{book_id}/shots/{shot_id}/image-jobs/video"),
            ("GET", "/api/shot-books/voice-tasks"),
            ("POST", "/api/shot-books/{book_id}/media-batches/{batch_id}/merge"),
            ("GET", "/api/shot-books/{book_id}/media-batches/{batch_id}/video"),
            ("POST", "/api/shot-image-connections/check"),
            ("PUT", "/api/shot-image-connections/{port}/image-workflow/select"),
            ("PUT", "/api/shot-image-connections/{port}/video-workflow"),
            ("GET", "/api/voices"),
            ("GET", "/api/compute/connections/{connection_id}/instances"),
            ("POST", "/api/compute/connections/{connection_id}/power-schedules"),
            ("GET", "/api/settings"),
            ("GET", "/api/settings/hardware/status"),
            ("GET", "/api/channels"),
            ("GET", "/api/storyboard-tasks"),
            ("GET", "/api/publishing"),
        }
        self.assertTrue(required.issubset(routes), required - routes)
        self.assertNotIn(("POST", "/api/tools/voice-generation/tasks"), routes)
        paths = {path for _, path in routes}
        self.assertNotIn("/api/shot-books/{book_id}/media-batches/narration", paths)

        active_prefixes = (
            "/api/health",
            "/api/list-state",
            "/api/cloud-gpu-instances",
            "/api/cloud-tts-tests",
            "/api/tools/voice-generation",
            "/api/video-productions",
            "/api/tools/youtube-downloads",
            "/api/standard-prompts",
            "/api/shot-books",
            "/api/shot-image-connections",
            "/api/tools/select-directory",
            "/api/voices",
            "/api/compute/connections",
            "/api/settings",
            "/api/channels",
            "/api/storyboard-tasks",
            "/api/publishing",
        )
        unexpected = {
            path for path in paths
            if not any(path == prefix or path.startswith(f"{prefix}/") for prefix in active_prefixes)
        }
        self.assertEqual(unexpected, set())
        self.assertNotIn("/api/tools/voice-generation/subtitle-test", paths)
        self.assertNotIn("/api/settings/premiere/status", paths)
        self.assertNotIn("/api/providers", paths)

    def test_brand_and_development_mode_are_exposed_by_health(self) -> None:
        response = next(route for route in app.routes if route.path == "/api/health").endpoint()

        self.assertEqual(response["data"]["product"], "TubeAiFolw")
        self.assertEqual(response["data"]["mode"], "local-web-development")


if __name__ == "__main__":
    unittest.main()
