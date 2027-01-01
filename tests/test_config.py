import pytest

from src.config import Config, ConfigError


def test_derive_mail_from_from_helo():
    config = Config(helo_hostname="verifier.example.com")
    config.derive_defaults()
    assert config.mail_from == "probe@verifier.example.com"


def test_derive_helo_from_mail_from():
    config = Config(mail_from="probe@example.com")
    config.derive_defaults()
    assert config.helo_hostname == "verifier.example.com"


def test_validate_rejects_free_mail_from():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@gmail.com",
    )
    with pytest.raises(ConfigError, match="free email provider"):
        config.validate()


def test_validate_requires_vps_host_for_ssh():
    config = Config(
        transport="ssh",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
    )
    with pytest.raises(ConfigError, match="VPS host"):
        config.validate()


def test_check_mode_does_not_require_smtp_identity():
    config = Config(transport="local")
    config.validate(require_smtp=False)


def test_dry_run_does_not_require_transport_details():
    config = Config(dry_run=True)
    config.validate()


def test_validate_rejects_crlf_injection():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com\r\nRCPT TO:<evil@example.com>",
    )
    with pytest.raises(ConfigError, match="whitespace or CR/LF"):
        config.validate()


def test_default_pacing_is_conservative():
    config = Config()
    assert config.concurrency == 1
    assert config.delay_seconds == 6.0
    assert config.delay_jitter_seconds == 2.0
    assert config.session_index is None
    assert config.session_count is None


def test_parse_session_spec():
    from src.config import parse_session_spec

    assert parse_session_spec("2/5") == (2, 5)
    assert parse_session_spec(" 5/5 ") == (5, 5)


@pytest.mark.parametrize("bad", ["", "abc", "0/5", "6/5", "2", "2/0", "2/5/6", "x/5"])
def test_parse_session_spec_rejects_bad_values(bad):
    from src.config import parse_session_spec

    with pytest.raises(ConfigError):
        parse_session_spec(bad)


def test_env_session_sets_slice(monkeypatch):
    monkeypatch.setenv("ENRICH_SESSION", "2/5")
    config = Config.from_env()
    assert (config.session_index, config.session_count) == (2, 5)
    assert config.public_dict()["session"] == "2/5"


def test_env_park_proofpoint(monkeypatch):
    monkeypatch.setenv("ENRICH_PARK_PROOFPOINT", "1")
    config = Config.from_env()
    assert config.park_proofpoint is True
    assert config.public_dict()["park_proofpoint"] is True


def test_env_ip_block_file(monkeypatch):
    monkeypatch.setenv("ENRICH_IP_BLOCK_FILE", "custom/ip-blocks.json")
    config = Config.from_env()
    assert config.ip_block_file == "custom/ip-blocks.json"
    assert config.public_dict()["ip_block_file"] == "custom/ip-blocks.json"


def test_validate_rejects_partial_session():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        session_index=2,
    )
    with pytest.raises(ConfigError, match="session"):
        config.validate()


def test_validate_rejects_out_of_range_session():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        session_index=6,
        session_count=5,
    )
    with pytest.raises(ConfigError, match="session index"):
        config.validate()


def test_validate_rejects_negative_delay():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        delay_seconds=-1,
    )
    with pytest.raises(ConfigError, match="delay-seconds"):
        config.validate()


def test_validate_rejects_negative_delay_jitter():
    config = Config(
        transport="local",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
        delay_jitter_seconds=-0.5,
    )
    with pytest.raises(ConfigError, match="delay-jitter-seconds"):
        config.validate()


def test_env_sets_delay_and_jitter(monkeypatch):
    monkeypatch.setenv("ENRICH_CONCURRENCY", "1")
    monkeypatch.setenv("ENRICH_DELAY_SECONDS", "8")
    monkeypatch.setenv("ENRICH_DELAY_JITTER_SECONDS", "2")
    config = Config.from_env()
    assert config.concurrency == 1
    assert config.delay_seconds == 8.0
    assert config.delay_jitter_seconds == 2.0
    assert config.public_dict()["delay_jitter_seconds"] == 2.0


def test_validate_rejects_example_vps_ip():
    config = Config(transport="ssh", ssh_host="203.0.113.10", ssh_user="root")
    with pytest.raises(ConfigError, match="example address"):
        config.validate(require_smtp=False)


def test_validate_rejects_placeholder_password():
    config = Config(
        transport="ssh",
        ssh_host="198.51.100.7",
        ssh_user="root",
        ssh_password="PASTE_YOUR_VPS_PASSWORD_HERE",
    )
    with pytest.raises(ConfigError, match="placeholder"):
        config.validate(require_smtp=False)


def test_validate_rejects_example_smtp_identity():
    config = Config(
        transport="local",
        helo_hostname="verifier.yourdomain.com",
        mail_from="probe@yourdomain.com",
    )
    with pytest.raises(ConfigError, match="still examples"):
        config.validate()


def test_public_dict_redacts_secrets():
    config = Config(
        ssh_password="super-secret",
        ssh_key_passphrase="another-secret",
        ssh_key="C:/keys/id_ed25519",
        transport="ssh",
        ssh_host="203.0.113.5",
        ssh_user="root",
        helo_hostname="verifier.example.com",
        mail_from="probe@example.com",
    )
    public = config.public_dict()
    serialized = repr(public)
    assert "super-secret" not in serialized
    assert "another-secret" not in serialized
    assert public["ssh_key"] == "id_ed25519"
