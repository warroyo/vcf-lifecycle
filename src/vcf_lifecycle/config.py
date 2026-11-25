from __future__ import annotations

import os
from dataclasses import dataclass


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    host: str
    username: str = "admin@vsp.local"
    password: str = ""
    ca_file: str | None = None
    insecure: bool = False

    @property
    def verify(self) -> bool | str:
        if self.insecure:
            return False
        return self.ca_file or True

    @classmethod
    def from_env(cls) -> Settings:
        host = os.environ.get("VCF_FLEET_LCM_HOST", "").rstrip("/")
        return cls(
            host=host,
            username=os.environ.get("VCF_USERNAME") or "admin@vsp.local",
            password=os.environ.get("VCF_PASSWORD", ""),
            ca_file=os.environ.get("VCF_CA_FILE") or None,
            insecure=_truthy(os.environ.get("VCF_INSECURE")),
        )
