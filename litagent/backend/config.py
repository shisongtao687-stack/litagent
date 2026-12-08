import math
import os
from dataclasses import dataclass, field
from pathlib import Path

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
WILDCARD_HOSTS = {"0.0.0.0", "::"}


@dataclass(frozen=True)
class BackendConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    lib_dir: str | Path = "./lit_library"
    cors_origin: str = ""
    max_body_bytes: int = 1024 * 1024

    auth_token: str = field(default_factory=lambda: os.getenv("LITAGENT_API_TOKEN", ""), repr=False)
    allowed_hosts: tuple[str, ...] = ()
    request_timeout: float = 10.0
    shutdown_timeout: float = 10.0
    max_connections: int = 32

    def __post_init__(self):
        if isinstance(self.allowed_hosts, list):
            object.__setattr__(self, "allowed_hosts", tuple(self.allowed_hosts))
        if not isinstance(self.allowed_hosts, tuple) or any(
            not isinstance(h, str) or not h.strip() or any(c.isspace() for c in h)
            for h in self.allowed_hosts
        ):
            raise ValueError("allowed_hosts must contain non-empty hostnames without whitespace")
        if self.host.lower() not in LOOPBACK and not self.auth_token.strip():
            raise ValueError("non-loopback host requires an API token")
        if not math.isfinite(self.request_timeout) or self.request_timeout <= 0:
            raise ValueError("request_timeout must be finite and positive")
        if not math.isfinite(self.shutdown_timeout) or self.shutdown_timeout <= 0:
            raise ValueError("shutdown_timeout must be finite and positive")
        if type(self.max_connections) is not int or self.max_connections < 1:
            raise ValueError("max_connections must be positive")
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if not isinstance(self.lib_dir, (Path, str)) or not str(self.lib_dir).strip():
            raise ValueError("lib_dir must be a non-empty path")
        if type(self.max_body_bytes) is not int or self.max_body_bytes < 1:
            raise ValueError("max_body_bytes must be positive")
        if any(c in self.cors_origin for c in "\r\n"):
            raise ValueError("invalid CORS origin")
