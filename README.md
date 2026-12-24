<div align="center">

<img src="iso/assets/sovran-hub-icon.svg" alt="SovranOS logo" width="144" />

# SovranOS

### Privacy. Sovereignty. Bitcoin.

**The sovereign everyday desktop, Bitcoin node & personal cloud OS built on NixOS.**  
Zero Docker · Two-drive automatic hourly & daily OS backups · Tested, one-click updates · 100% AGPL-3.0

[![CI](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-blue.svg)](LICENSE)

[Website](https://sovransystems.com) ·
[Download ISO](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.2.iso) ·
[SHA-256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.2.iso.sha256) ·
[Install](#install-sovranos) ·
[Hardware & Storage](docs/HARDWARE.md) ·
[Discussions](https://github.com/sovransystems/SovranOS/discussions)

<img src="assets/desktop-screenshot.webp" alt="SovranOS — Privacy. Sovereignty. Bitcoin." width="800" />

</div>

> **Sovran Systems offers two paths:** install **SovranOS** free on your own computer below, or join [The Royal Membership](https://sovransystems.com/#royal-tier) for private 1-on-1 guidance.  
> **Renamed from `Sovran_SystemsOS` → `SovranOS`.** Existing installs upgrade seamlessly via legacy flake aliases. Mirrored to [Gitea](https://git.sovransystems.com/Sovran_Systems/Sovran_SystemsOS).

---

## Why SovranOS?

- **Built in & ready to use:** GNOME desktop, **LibreOffice**, **Brave Origin**, **Firefox**, **Tor Browser**, Bitcoin Core, Electrs, LND, Tor, wallets (Sparrow, Bisq), and personal cloud apps come pre-wired — no Docker or app-store hunting.
- **Two-drive isolation & automatic OS backups *(recommended)*:** Heavy 24/7 `bitcoind`/`electrs`/`lnd` writes stay on a dedicated `≥2 TB` NVMe, your timechain survives OS reinstalls, and `rsnapshot` automatically saves **5 hourly + 5 daily backups** of `/home`, `/var/lib`, `/etc/nixos`, and secrets onto the second drive.
- **Built-in online access:** Optionally accept Bitcoin payments/donations online in **Bitcoin Full Stack** (BTCPay Server & LNURL — no middleman fees), or host your own website (WordPress), personal cloud (Nextcloud), and private audio/video chat (Matrix/Element + LiveKit) in **Full Home System**.
- **Isolated safety, tested updates & AGPL-3.0:** Unprivileged `sovran-hub` + narrow `SO_PEERCRED` helper, systemd sandboxing, automatic [PostgreSQL upgrades](docs/postgresql-major-upgrades.md), tested one-click updates in SovranOS Hub, zero telemetry.

| | **SovranOS** | **Start9 (StartOS 0.4.2)** | **Umbrel (umbrelOS 2.1)** |
| :--- | :--- | :--- | :--- |
| **Apps Included** | **Built in & ready to use** (`custom.nix` extensible) | Add & connect from app store | Add & connect from 400+ app store |
| **Everyday Desktop** | **Yes** (GNOME, LibreOffice, Brave Origin, Firefox, Tor, Sparrow, Bisq) | No (server box only) | No (server box only) |
| **Online Access** | **Built-in** — optional online Bitcoin payments + website, cloud & calls *(uses home IP)* | Public domains (router/VPS), WireGuard & Tor per app | Tailscale or opt-in Tor *(closed to public web by default)* |
| **Drives & Backups** | **Two-drive isolation + automatic hourly/daily OS backups** *(single ≥2 TB works for Node)* | Single app drive; manual encrypted USB/LAN backups | Multi-drive OpenZFS RAID + automatic hourly backups |
| **Safety & Updates** | Unprivileged `sovran-hub` + systemd sandboxing; **tested one-click updates** (pure NixOS) | LXC containers; separate OS & app updates | Docker containers; separate OS & app updates |
| **License** | **AGPL-3.0** (free & open source forever) | Open source | PolyForm Noncommercial *(source-available)* |

<sub>*Comparison checked December 20, 2026 against StartOS 0.4.2 and umbrelOS 2.1. Spot something outdated? [Open an issue](https://github.com/sovransystems/SovranOS/issues/new?title=Comparison+table+correction) or [email us](mailto:support@sovransystems.com?subject=Comparison%20table%20correction).*</sub>

---

## Three Free Versions

Every version includes the GNOME desktop, **LibreOffice**, **Brave Origin**, **Firefox**, **Tor Browser**, **SovranOS Hub**, and optional Bitcoin wallets (Sparrow & Bisq). Keep cold storage keys on a hardware wallet.

| Version (`Installer Role`) | Built-In Stack | Storage *(see [Hardware & Storage Guide](docs/HARDWARE.md))* | Online Access |
| :--- | :--- | :--- | :--- |
| **1 · Desktop Only** (`Desktop`) | GNOME, LibreOffice, Brave Origin, Firefox, Tor Browser, Sparrow, Bisq, Tor, Mullvad VPN *(unconfigured)* | **256 GB+ SSD** *(16 GB RAM)* | **None** (ships with no SSH daemon; standalone) |
| **2 · Bitcoin Full Stack** (`Node`) | Everything above + Bitcoin Core, Electrs, Tor, LND, RTL, native NWC, BTCPay Server, LNURL, optional Mempool, Zeus QR | **256 GB+ OS + ≥2 TB second NVMe** *(single ≥2 TB NVMe also works)* | **LAN & Tor by default.** Optional online BTCPay/LNURL (exposes home IP only if enabled). Can expand to Full Home System. |
| **3 · Full Home System** (`Server + Desktop`) | Everything above + Nextcloud, WordPress, Matrix Synapse / Element + LiveKit audio/video, Vaultwarden, Nostr relay, Caddy HTTPS | **256 GB+ OS + ≥2 TB second NVMe** *(32 GB RAM)* | **Online hosting** (ports 80/443 + DDNS). Links private domain to home IP — see below. |

### Server + Desktop and your home IP address

**Full Home System (`Server + Desktop`)** points a [Njal.la](https://njal.la) DDNS record to your router's public IP (not your name or street address), opens TCP/UDP 80 & 443 for Caddy HTTPS, and logs hostnames in Certificate Transparency. Confirm your ISP allows port forwarding (not behind CGNAT), or use **Bitcoin Full Stack** (`Node`, Tor/LAN) / **Desktop Only** (`Desktop`) to keep your home IP private.

---

## SovranOS Hub

Built-in control center available locally on desktop and — on **Bitcoin Full Stack** and **Full Home System** — on your LAN at `http://sovransystemsos.local:8937` (unprivileged `sovran-hub` + `SO_PEERCRED` helper). Manage apps, Bitcoin/Lightning, QR wallet links, USB backups, tested one-click updates, Nix store integrity checks, and optional 24-hour Tech Support (off by default; Desktop ships with no SSH or support account — see [`SECURITY.md`](SECURITY.md#restricted-support-access)).

<img src="assets/sovran-hub-screenshot.webp" alt="SovranOS Hub" width="800" />

---

## Install SovranOS

1. **Download ISO & checksum:**
   [Sovran_SystemsOS-1.3.2.iso](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.2.iso) ·
   [Sovran_SystemsOS-1.3.2.iso.sha256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.2.iso.sha256) ·
   [`KEYS.asc`](KEYS.asc)
2. **Verify GPG signature & SHA-256** *(macOS: `shasum -a 256`; Windows: `Get-FileHash -Algorithm SHA256`)*:
   ```bash
   # Fingerprint: B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619
   curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import
   gpg --verify Sovran_SystemsOS-1.3.2.iso.sha256.asc Sovran_SystemsOS-1.3.2.iso.sha256
   sha256sum --check Sovran_SystemsOS-1.3.2.iso.sha256
   ```
3. **Flash & install:** Write the ISO to a `16 GB+` USB drive (Balena Etcher or `dd`), disable **Secure Boot** in BIOS, boot from USB, and choose your free version. See **[`docs/HARDWARE.md`](docs/HARDWARE.md)** for the recommended **GMKtec M6 Ultra + 2 TB second SSD**, single-drive `≥2 TB` installs, headless CLI, and Proxmox/QEMU/VirtualBox VMs.

---

## Build from Source

```bash
git clone https://github.com/sovransystems/SovranOS.git && cd SovranOS
nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
```

<details>
<summary><strong>Repository layout & developer commands</strong></summary>

| Path | Purpose |
| :--- | :--- |
| `flake.nix` · `configuration.nix` | Flake outputs, GNOME, LibreOffice, private browsers, hardening, `rsnapshot` two-drive backups |
| `modules/core/` · `modules/*.nix` | Versions/roles, Hub, Caddy, DDNS, Bitcoin (`Sovran_Bitcoin`), self-hosted services |
| `app/sovranos_hub/` | SovranOS Hub FastAPI app (`routers/`), `priv_helper.py`, backup scripts, UI |
| `iso/` · `docs/` | Installers & concise guides ([hardware/storage/VMs](docs/HARDWARE.md), [PostgreSQL](docs/postgresql-major-upgrades.md)) |
| `scripts/` · `tests/` | Release/signing scripts & 530+ tests (`pytest -v tests/` && `node tests/update_review_test.js`) |

```bash
sudo nixos-rebuild switch --flake .#nixos
./scripts/release-stable.sh [version]
./scripts/upload-cdn.sh --sign --attach-release --upload
```

</details>

---

## Security & License

- **Security:** Firewall on, SSH/RDP off by default (no SSH on Desktop Only), systemd sandboxing, Tor-enforced Bitcoin stack, build-time CVE assertions. See [`SECURITY.md`](SECURITY.md).
- **Built on:** [NixOS](https://nixos.org), [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) (adapted from [`nix-bitcoin`](https://github.com/fort-nix/nix-bitcoin)), [`btc-clients-nix`](https://github.com/emmanuelrosa/btc-clients-nix), and upstream FOSS ([`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)).
- **License:** **[AGPL-3.0](LICENSE)** · Contribute via [`CONTRIBUTING.md`](CONTRIBUTING.md), [Issues](https://github.com/sovransystems/SovranOS/issues), or [Discussions](https://github.com/sovransystems/SovranOS/discussions).
