from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel

BACKEND_DIR = Path(__file__).resolve().parent.parent
TAGGING_DIR = BACKEND_DIR.parent

# Looked up in order; the first file holding the variable wins.
TYPESAFE_ENV_FILES: tuple[Path, ...] = (
    TAGGING_DIR / ".env",
    TAGGING_DIR.parent / "Codestormer" / ".env",
)
OPENAI_ENV_FILE = TAGGING_DIR.parent / "backend" / ".env"


def read_env_var(name: str, env_file: Path) -> str | None:
    """The environment variable if set, else its value in env_file, else None.

    Reads the file without loading it into os.environ. Callers must never print the result.
    """
    value = os.environ.get(name)
    if value:
        return value
    if not Path(env_file).is_file():
        return None
    return dotenv_values(env_file).get(name) or None


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (TAGGING_DIR / p).resolve()


class SearchConfig(BaseModel):
    max_tries_per_code: int
    target_positives: int
    hard_to_find_below: int
    random_share: float
    jev_concurrency: int
    sample_size: int


class JevConfig(BaseModel):
    url: str
    model: str
    max_attempts: int
    backoff_start_seconds: float
    state_note: str
    max_starred_examples: int = 5
    max_edge_examples: int = 3


class EmbeddingConfig(BaseModel):
    model: str
    dir: str
    batch_size: int
    usd_per_million_tokens: float
    reembed_timeout_seconds: float = 20

    @property
    def dir_abspath(self) -> Path:
        path = _resolve(self.dir)
        path.mkdir(parents=True, exist_ok=True)
        return path


class DriftConfig(BaseModel):
    model: str
    reasoning_effort: str
    daily_token_cap: int
    max_judged_examples: int
    timeout_seconds: float
    min_disagreements_for_threshold: int
    redraft_after_judgments: int
    rewrite_min_yes: int = 5
    rewrite_max_examples: int = 150


class TopicsConfig(BaseModel):
    read_model: str
    read_reasoning_effort: str | None = None
    merge_model: str
    merge_reasoning_effort: str | None = None  # None leaves the API default
    batch_size: int
    concurrency: int
    highlight_max_words: int
    context_max_words: int
    max_labels_per_highlight: int
    merge_chunk_labels: int
    min_topics: int
    max_topics: int
    examples_per_topic: int
    turn_tolerance_seconds: float
    timeout_seconds: float
    dir: str

    @property
    def dir_abspath(self) -> Path:
        path = _resolve(self.dir)
        path.mkdir(parents=True, exist_ok=True)
        return path


class BulkConfig(BaseModel):
    judgments_after_refinement: int
    clean_streak: int
    agreement_warn_below: float
    spot_check_bands: list[float] = [0.95, 0.85, 0.75, 0.65, 0.55]
    spot_check_per_band: int = 5
    spot_check_band_halfwidth: float = 0.05
    spot_check_below_threshold: int = 5
    correction_warn_at: int
    page_size: int


class ActivityConfig(BaseModel):
    max_ping_seconds: int = 120
    session_gap_minutes: int = 30


class HostedConfig(BaseModel):
    sample_size: int = 100
    allowed_origins: list[str] = ["http://localhost:5176"]
    token_ttl_hours: int = 720
    login_max_failures: int = 10
    login_window_seconds: int = 600
    pool_size: int = 8
    pool_max_overflow: int = 4
    pool_timeout_seconds: int = 30


class Config(BaseModel):
    user_id: int
    cortico_db_path: str
    tagging_db_path: str
    search: SearchConfig
    jev: JevConfig
    embeddings: EmbeddingConfig
    drift: DriftConfig
    topics: TopicsConfig
    bulk: BulkConfig
    hosted_settings: HostedConfig = HostedConfig()
    activity: ActivityConfig = ActivityConfig()
    # Only DATABASE_URL makes the app hosted; TAGGING_TEST_PG_URL never does.
    database_url: str | None = None

    @property
    def hosted(self) -> bool:
        return bool(self.database_url)

    @property
    def cortico_db_abspath(self) -> Path:
        return _resolve(self.cortico_db_path)

    @property
    def tagging_db_abspath(self) -> Path:
        path = _resolve(self.tagging_db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def typesafe_api_key(self) -> str | None:
        for env_file in TYPESAFE_ENV_FILES:
            value = read_env_var("TYPESAFE_API_KEY", env_file)
            if value:
                return value
        return None

    def openai_api_key(self) -> str | None:
        return read_env_var("OPENAI_API_KEY", OPENAI_ENV_FILE)

    def openai_base_url(self) -> str | None:
        return read_env_var("OPENAI_BASE_URL", OPENAI_ENV_FILE)


@lru_cache
def get_config() -> Config:
    with open(BACKEND_DIR / "config.yaml") as f:
        raw = yaml.safe_load(f)
    if os.environ.get("TAGGING_DB_PATH"):
        raw["tagging_db_path"] = os.environ["TAGGING_DB_PATH"]
    if os.environ.get("TAGGING_TOPICS_DIR"):
        raw["topics"]["dir"] = os.environ["TAGGING_TOPICS_DIR"]
    if os.environ.get("TAGGING_EMBEDDINGS_DIR"):
        raw["embeddings"]["dir"] = os.environ["TAGGING_EMBEDDINGS_DIR"]
    raw["hosted_settings"] = raw.pop("hosted", None) or {}
    raw["database_url"] = os.environ.get("DATABASE_URL") or None
    config = Config.model_validate(raw)
    if config.hosted:
        config.search.sample_size = config.hosted_settings.sample_size
    return config
