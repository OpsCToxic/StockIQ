"""Settings loaded from the process environment (and `.env` when present).

Secrets live only here and in `.env`; never log a Settings instance.
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

# Model choice lives here, not in code paths: change it with EXPLANATION_MODEL in .env.
DEFAULT_EXPLANATION_MODEL = "claude-opus-5-5"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_user: str
    postgres_password: SecretStr
    postgres_db: str
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432

    # Object storage for raw payloads. Locally this is the MinIO root user from docker-compose.
    s3_endpoint_url: str = "http://127.0.0.1:9000"
    s3_bucket: str = "stockiq-raw"
    minio_root_user: str = ""
    minio_root_password: SecretStr = SecretStr("")

    # SEC fair access: a descriptive User-Agent that includes a contact address.
    sec_user_agent: str = ""

    # Claude API, for grounded explanations. Empty means the LLM step is skipped, not faked.
    anthropic_api_key: SecretStr = SecretStr("")
    explanation_model: str = ""  # empty means DEFAULT_EXPLANATION_MODEL

    # The small classifier for news sentiment (ADR 0020). Licence CC BY-NC-SA 4.0: personal use.
    finbert_model: str = "ProsusAI/finbert"

    openfigi_api_key: SecretStr = SecretStr("")
    massive_api_key: SecretStr = SecretStr("")
    alpha_vantage_api_key: SecretStr = SecretStr("")  # earnings calendar (ADR 0025), free key

    # Alpaca market-data keys from a paper-trading account, for news (ADR 0018) and delayed minute
    # bars (ADR 0022). Paper keys can place paper trades, so only `connectors/alpaca_news/client.py`
    # and `connectors/alpaca_prices/client.py` use them, and they only reach Alpaca's market-data
    # hosts (a unit test fails otherwise). Never put live-account keys here.
    alpaca_api_key: SecretStr = SecretStr("")
    alpaca_api_secret: SecretStr = SecretStr("")

    # E*TRADE production key (ADR 0017). It cannot be limited to read-only, so only
    # `connectors/etrade/client.py` may use it, and that client only reads.
    etrade_production_consumer_key: SecretStr = SecretStr("")
    etrade_production_consumer_secret: SecretStr = SecretStr("")

    @property
    def explanation_model_id(self) -> str:
        return self.explanation_model.strip() or DEFAULT_EXPLANATION_MODEL

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
