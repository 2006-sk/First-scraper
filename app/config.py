"""Application configuration from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Default: SQLite file on disk (no server, no username/password). Override with DATABASE_URL for MySQL/Postgres.
    database_url: str = "sqlite:///./data/linkedin_ranker.db"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    max_profiles: int = 12
    # selenium browser: "chrome" (default; fewer macOS issues) or "safari" (see README).
    selenium_browser: str = "chrome"
    # Optional persistent Chrome profile (path to user data dir). Ignored when using Safari.
    chrome_user_data_dir: str = ""
    # When stdin is not a TTY (e.g. uvicorn under some supervisors), wait this many seconds for manual LinkedIn login instead of pressing Enter.
    linkedin_login_grace_seconds: int = 120
    # Save HTML snapshots under data/debug/ for parser debugging (see README).
    linkedin_save_dom_always: bool = False
    linkedin_save_dom_on_empty: bool = True
    # Max seconds to wait for people search UI (SPA + slow network).
    linkedin_results_wait_seconds: int = 150
    # For POST /search/raw: seconds to sleep after opening people search before saving HTML (SPA paint).
    linkedin_raw_capture_wait_seconds: int = 22
    # Comma-separated LinkedIn geography facet IDs (people search ``geoUrn``). Example: 103644278 = United States.
    linkedin_geo_urns: str = ""

    @property
    def selenium_action_delay_min_s(self) -> float:
        return 2.0

    @property
    def selenium_action_delay_max_s(self) -> float:
        return 5.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
