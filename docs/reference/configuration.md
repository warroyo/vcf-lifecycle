# Configuration

| Variable | Default | Meaning |
| - | - | - |
| `VCF_FLEET_LCM_HOST` | none | Fleet Lifecycle base URL |
| `VCF_USERNAME` | `admin@vsp.local` | Token request user |
| `VCF_PASSWORD` | none | Token request password |
| `VCF_SDDC_MANAGER_HOST` | none | SDDC Manager base URL |
| `VCF_SDDC_USERNAME` | none | `POST /v1/tokens` user |
| `VCF_SDDC_PASSWORD` | none | `POST /v1/tokens` password |
| `VCF_AVI_HOST` | none | Avi controller base URL |
| `VCF_AVI_USERNAME` | `admin` | Avi login user; must be a superuser for the `system` and `service_engines` scopes |
| `VCF_AVI_PASSWORD` | none | Avi login password |
| `VCF_AVI_BACKUP_DIR` | `~/avi-backups` | Folder for Avi backup bundles |
| `VCF_AVI_PASSPHRASE_DIR` | `~/.config/vcf-lifecycle/avi-passphrases` | Folder for backup passphrases; must not be inside the bundle folder, or the reverse |
| `VCF_CA_FILE` | none | CA bundle for TLS verification (all three APIs) |
| `VCF_INSECURE` | `false` | `true` skips TLS verification (all three APIs) |

The server reads these from its environment only; it does not read a `.env` file. Set them in
your agent's MCP server config, and take the passwords from your shell or the agent's secret
prompt rather than writing them into that config.
[Register with your agent](../how-to/register-with-your-agent.md) shows how for each agent.

With no `VCF_SDDC_MANAGER_HOST` the `sddc_*` tools return an error, and with no `VCF_AVI_HOST`
the `avi_*` tools do. `avi_precheck` and `avi_upgrade` also need Fleet Lifecycle
and SDDC Manager.
