import unittest

from app.main import app


class ProductionAppContractTests(unittest.TestCase):
    def test_only_active_module_routes_are_registered(self) -> None:
        paths = {route.path for route in app.routes if route.path.startswith("/api/")}
        required = {
            "/api/health",
            "/api/tools/voice-generation/tasks",
            "/api/tools/voice-generation/plans",
            "/api/standard-prompts",
            "/api/shot-books/preview",
            "/api/shot-books/{book_id}/shots/{shot_id}/image-jobs",
            "/api/shot-image-connections/check",
            "/api/voices",
            "/api/compute/connections",
            "/api/compute/connections/{connection_id}/instances",
            "/api/visual-styles",
            "/api/visual-styles/{style_id}/tests",
            "/api/visual-styles/tests/{run_id}",
            "/api/settings",
            "/api/settings/hardware/status",
            "/api/providers",
        }
        self.assertTrue(required.issubset(paths), required - paths)

        active_prefixes = (
            "/api/health",
            "/api/tools/voice-generation",
            "/api/standard-prompts",
            "/api/shot-books",
            "/api/shot-image-connections",
            "/api/tools/select-directory",
            "/api/voices",
            "/api/compute/connections",
            "/api/visual-styles",
            "/api/settings",
            "/api/providers",
        )
        unexpected = {
            path for path in paths
            if not any(path == prefix or path.startswith(f"{prefix}/") for prefix in active_prefixes)
        }
        self.assertEqual(unexpected, set())
        self.assertNotIn("/api/visual-styles/projects/{project_id}", paths)
        self.assertNotIn("/api/settings/premiere/status", paths)

    def test_brand_and_development_mode_are_exposed_by_health(self) -> None:
        response = next(route for route in app.routes if route.path == "/api/health").endpoint()

        self.assertEqual(response["data"]["product"], "TubeAiFolw")
        self.assertEqual(response["data"]["mode"], "local-web-development")


if __name__ == "__main__":
    unittest.main()
