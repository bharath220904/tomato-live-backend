import os
from dataclasses import dataclass, field

def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes"}

@dataclass(frozen=True)
class Settings:
    db_path: str = field(default_factory=lambda: os.getenv("DATABASE_PATH", "./data/tomato.db"))
    jwt_secret: str = field(default_factory=lambda: os.getenv("JWT_SECRET", ""))
    webhook_secret: str = field(default_factory=lambda: os.getenv("WEBHOOK_SECRET", ""))
    enable_eval: bool = field(default_factory=lambda: env_bool("ENABLE_EVAL"))
    radius_km: float = field(default_factory=lambda: float(os.getenv("DISPATCH_RADIUS_KM", "8")))
    offer_ttl: float = field(default_factory=lambda: float(os.getenv("OFFER_TTL_SECONDS", "30")))
    offline_seconds: float = field(default_factory=lambda: float(os.getenv("RIDER_OFFLINE_SECONDS", "60")))
    poll_seconds: float = field(default_factory=lambda: float(os.getenv("DISPATCH_POLL_SECONDS", "0.25")))
    eta_speed: float = field(default_factory=lambda: float(os.getenv("ETA_SPEED_KMH", "25")))
    http_worker_threads: int = field(default_factory=lambda: int(os.getenv("HTTP_WORKER_THREADS", "8")))
    rate_limit: int = field(default_factory=lambda: int(os.getenv("RATE_LIMIT_PER_MINUTE", "600")))
    support_llm_url: str = field(default_factory=lambda: os.getenv("SUPPORT_LLM_URL", ""))
    support_llm_key: str = field(default_factory=lambda: os.getenv("SUPPORT_LLM_KEY", ""))
    support_llm_model: str = field(default_factory=lambda: os.getenv("SUPPORT_LLM_MODEL", ""))
    webhook_max_age: int = 300

    def validate(self):
        if len(self.jwt_secret) < 32:
            raise RuntimeError("Set JWT_SECRET to at least 32 characters.")
        if not self.webhook_secret:
            raise RuntimeError("Set WEBHOOK_SECRET.")
        if not 1 <= self.http_worker_threads <= 64:
            raise RuntimeError("HTTP_WORKER_THREADS must be between 1 and 64.")
        if min(self.radius_km, self.offer_ttl, self.offline_seconds, self.poll_seconds, self.eta_speed) <= 0:
            raise RuntimeError("Timing, radius and speed settings must be positive.")
