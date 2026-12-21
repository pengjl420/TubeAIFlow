from types import SimpleNamespace

from app.services.local_ai_cli import codex_adapter as adapter


def test_windows_codex_lookup(monkeypatch, tmp_path):
    settings = SimpleNamespace(codex_cli_path="codex")
    monkeypatch.setattr(adapter, "get_settings", lambda: settings)
    monkeypatch.setattr(adapter, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(adapter.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "redirected"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("PATH", str(tmp_path))
    resolve = adapter.CodexCliAdapter()._resolve_binary
    assert resolve() == ("codex", None)
    for relative in (
        "roaming/npm/codex.cmd",
        "AppData/Local/Programs/OpenAI/Codex/bin/codex.exe",
        "redirected/Programs/OpenAI/Codex/bin/codex.exe",
    ):
        binary = tmp_path / relative
        binary.parent.mkdir(parents=True)
        binary.touch()
        assert resolve() == ("codex", str(binary))

    settings.codex_cli_path = "missing-custom-command"
    assert resolve() == ("missing-custom-command", None)
    settings.codex_cli_path = "codex"
    monkeypatch.setattr(adapter.shutil, "which", lambda name: "from-path")
    assert resolve() == ("codex", "from-path")
