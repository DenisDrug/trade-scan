from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    database_url: str = "postgresql+psycopg://trade_scan:trade_scan@localhost:5432/trade_scan"
    redis_url: str = "redis://localhost:6379/0"
    exchange_timeout_ms: int = 10_000
    exchange_max_retries: int = 3
    exchange_rate_limit_ms: int = 1000
    default_min_rr: float = 3.0
    default_risk_pct: float = 0.01
    default_fee_rate: float = 0.001
    default_slippage_rate: float = 0.0005
    news_rss_urls: list[str] = []
    news_gdelt_url: str | None = None
    news_timeout_seconds: float = 10.0
    news_freshness_hours: float = 6.0
    news_max_items: int = 100
    backtest_job_timeout_seconds: int = 1800
    web_origins: list[str] = [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    ]


settings = Settings()
