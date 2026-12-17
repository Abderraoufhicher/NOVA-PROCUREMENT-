import pytest
from app import config


def test_production_config_rejects_default_secrets_and_wildcard_cors(monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr(config, "JWT_SECRET", "dev-only-change-me")
    monkeypatch.setattr(config, "LICENSE_SIGNING_SECRET", "a" * 48)
    monkeypatch.setattr(config, "CORS_ORIGINS", ["https://app.example.com"])
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        config.validate_production_config()

    monkeypatch.setattr(config, "JWT_SECRET", "j" * 48)
    monkeypatch.setattr(config, "CORS_ORIGINS", ["*"])
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        config.validate_production_config()


def test_production_config_accepts_explicit_origins_and_strong_secrets(monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr(config, "JWT_SECRET", "j" * 48)
    monkeypatch.setattr(config, "LICENSE_SIGNING_SECRET", "l" * 48)
    monkeypatch.setattr(config, "CORS_ORIGINS", ["https://app.example.com", "https://admin.example.com"])
    config.validate_production_config()
