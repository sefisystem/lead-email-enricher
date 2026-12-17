import os

from enrich import find_default_env, load_env_file


def test_env_file_is_found_in_the_working_directory(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("VPS_HOST=192.0.2.10\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert find_default_env() == str(env_path)


def test_env_file_is_found_next_to_the_script(tmp_path, monkeypatch):
    script_dir = tmp_path / "project"
    script_dir.mkdir()
    env_path = script_dir / ".env"
    env_path.write_text("VPS_HOST=192.0.2.10\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("enrich.__file__", str(script_dir / "enrich.py"))
    assert find_default_env() == str(env_path)


def test_no_env_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("enrich.__file__", str(tmp_path / "enrich.py"))
    assert find_default_env() is None


def test_env_file_values_are_loaded(tmp_path, monkeypatch):
    keys = ("VPS_HOST", "VPS_USER", "VPS_SSH_PASSWORD")
    for key in keys:
        monkeypatch.delenv(key, raising=False)

    env_path = tmp_path / ".env"
    env_path.write_text(
        "VPS_HOST=192.0.2.10\nVPS_USER=root\nVPS_SSH_PASSWORD=secret\n",
        encoding="utf-8",
    )
    try:
        load_env_file(str(env_path))
        assert os.environ["VPS_HOST"] == "192.0.2.10"
        assert os.environ["VPS_USER"] == "root"
        assert os.environ["VPS_SSH_PASSWORD"] == "secret"
    finally:
        for key in keys:
            os.environ.pop(key, None)
