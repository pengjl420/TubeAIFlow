import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.integrations.tts import runner_io


class TtsRecoveryTests(unittest.TestCase):
    def test_atomic_json_write_retries_transient_windows_lock(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tts_progress.json"
            real_replace = runner_io.os.replace
            calls = 0

            def locked_once(source, target):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise PermissionError(5, "file is in use")
                return real_replace(source, target)

            with (
                patch.object(runner_io.os, "replace", side_effect=locked_once),
                patch.object(runner_io.time, "sleep") as sleep,
            ):
                runner_io.write_json(path, {"status": "running"})

            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "running"})
            self.assertEqual(calls, 2)
            sleep.assert_called_once()
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

if __name__ == "__main__":
    unittest.main()
