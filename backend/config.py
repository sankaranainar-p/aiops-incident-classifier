"""Centralized application settings loaded from environment variables."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_provider: str = "anthropic"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-6"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = ""
    deepinfra_api_key: str = ""
    deepinfra_model: str = "meta-llama/Llama-3.3-70B-Instruct"

    slack_bot_token: str = ""
    slack_channel_id: str = ""
    pagerduty_routing_key: str = ""
    cors_origins: str = "http://localhost:5173,http://localhost:4173"
    ml_model_path: Path = Path("backend/models/ml_model.skops")
    ensemble_weights_path: Path = Path("backend/models/ensemble_weights.json")
    database_path: Path = Path("backend/data/incidents.db")
    incidents_json_path: Path = Path("backend/data/incidents.json")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
