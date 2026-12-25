from hyperdive.config import Config, export_provider_settings


def write(tmp_path, text):
    (tmp_path / "hyper-dive").mkdir(exist_ok=True)
    (tmp_path / "hyper-dive/config.toml").write_text(text)
    return {"XDG_CONFIG_HOME": str(tmp_path)}


def test_file_then_environment(tmp_path):
    env = write(tmp_path, 'language = "en-IN"\npause_ms = 900\n')
    c = Config.load(env)
    assert (c.language, c.pause_ms, c.answers_in) == ("en-IN", 900, "English")
    assert Config.load(env | {"HYPERDIVE_PAUSE_MS": "2000"}).pause_ms == 2000


def test_defaults_without_a_file(tmp_path):
    assert Config.load({"XDG_CONFIG_HOME": str(tmp_path)}) == Config()


def test_edits_apply_without_a_restart(tmp_path):
    env = write(tmp_path, "pause_ms = 900")
    assert Config.load(env).pause_ms == 900
    write(tmp_path, "pause_ms = 1500")
    assert Config.load(env).pause_ms == 1500


def test_provider_settings_in_the_file_reach_the_environment(tmp_path, monkeypatch):
    for k, v in write(tmp_path, 'judge = "groq:m"\nspeak = false\npause_ms = 900').items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HYPERDIVE_JUDGE", "sarvam")
    monkeypatch.setenv("HYPERDIVE_SPEAK", "x"); monkeypatch.delenv("HYPERDIVE_SPEAK")
    export_provider_settings()
    import os
    assert os.environ["HYPERDIVE_JUDGE"] == "sarvam" and os.environ.pop("HYPERDIVE_SPEAK") == "0"
    assert "HYPERDIVE_PAUSE_MS" not in os.environ
