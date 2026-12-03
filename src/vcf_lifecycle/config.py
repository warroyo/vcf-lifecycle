from __future__ import annotations

import os
from dataclasses import dataclass

BACKUP_DIR = "~/avi-backups"
PASSPHRASE_DIR = "~/.config/vcf-lifecycle/avi-passphrases"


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


@dataclass(frozen=True)
class SddcSettings:
    host: str
    username: str = ""
    password: str = ""
    ca_file: str | None = None
    insecure: bool = False

    @property
    def verify(self) -> bool | str:
        if self.insecure:
            return False
        return self.ca_file or True

    @classmethod
    def from_env(cls) -> SddcSettings:
        return cls(
            host=os.environ.get("VCF_SDDC_MANAGER_HOST", "").rstrip("/"),
            username=os.environ.get("VCF_SDDC_USERNAME", ""),
            password=os.environ.get("VCF_SDDC_PASSWORD", ""),
            ca_file=os.environ.get("VCF_CA_FILE") or None,
            insecure=_truthy(os.environ.get("VCF_INSECURE")),
        )


@dataclass(frozen=True)
class AviSettings:
    host: str
    username: str = "admin"
    password: str = ""
    ca_file: str | None = None
    insecure: bool = False
    backup_dir: str = BACKUP_DIR
    passphrase_dir: str = PASSPHRASE_DIR

    @property
    def verify(self) -> bool | str:
        if self.insecure:
            return False
        return self.ca_file or True

    @classmethod
    def from_env(cls) -> AviSettings:
        return cls(
            host=os.environ.get("VCF_AVI_HOST", "").rstrip("/"),
            username=os.environ.get("VCF_AVI_USERNAME") or "admin",
            password=os.environ.get("VCF_AVI_PASSWORD", ""),
            ca_file=os.environ.get("VCF_CA_FILE") or None,
            insecure=_truthy(os.environ.get("VCF_INSECURE")),
            backup_dir=os.environ.get("VCF_AVI_BACKUP_DIR") or BACKUP_DIR,
            passphrase_dir=os.environ.get("VCF_AVI_PASSPHRASE_DIR") or PASSPHRASE_DIR,
        )


@dataclass(frozen=True)
class BackupSettings:
    """Logins for the vCenter and NSX backup tools. The hosts come from SDDC Manager."""

    vcenter_username: str = ""
    vcenter_password: str = ""
    nsx_username: str = "admin"
    nsx_password: str = ""
    location_password: str = ""
    ca_file: str | None = None
    insecure: bool = False

    @property
    def verify(self) -> bool | str:
        if self.insecure:
            return False
        return self.ca_file or True

    @classmethod
    def from_env(cls) -> BackupSettings:
        # SDDC Manager usually logs in as the SSO administrator, which vCenter accepts too.
        return cls(
            vcenter_username=os.environ.get("VCF_VCENTER_USERNAME")
            or os.environ.get("VCF_SDDC_USERNAME", ""),
            vcenter_password=os.environ.get("VCF_VCENTER_PASSWORD")
            or os.environ.get("VCF_SDDC_PASSWORD", ""),
            nsx_username=os.environ.get("VCF_NSX_USERNAME") or "admin",
            nsx_password=os.environ.get("VCF_NSX_PASSWORD", ""),
            location_password=os.environ.get("VCF_BACKUP_LOCATION_PASSWORD", ""),
            ca_file=os.environ.get("VCF_CA_FILE") or None,
            insecure=_truthy(os.environ.get("VCF_INSECURE")),
        )
