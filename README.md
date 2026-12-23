<div align="center">

<img src="iso/assets/sovran-hub-icon.svg" alt="SovranOS logo" width="144" />

# SovranOS

### Privacy. Sovereignty. Bitcoin.

**The pre-installed sovereign desktop, Bitcoin node & personal cloud OS built on NixOS.**  
Zero Docker · Two-drive automatic hourly & daily OS backups · Tested, one-click updates · 100% AGPL-3.0

[![CI](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-blue.svg)](LICENSE)

[Website](https://sovransystems.com) ·
[Download ISO](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.1.iso) ·
[SHA-256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.1.iso.sha256) ·
[Install](#install-sovranos) ·
[Discussions](https://github.com/sovransystems/SovranOS/discussions) ·
[Hardware](docs/HARDWARE.md) ·
[Build from Source](#build-from-source)

<img src="assets/desktop-screenshot.webp" alt="SovranOS — Privacy. Sovereignty. Bitcoin." width="800" />

</div>

> **Sovran Systems offers two paths:** install **SovranOS** free on your own computer below, or explore [The Royal Membership](https://sovransystems.com/#royal-tier) for private white-glove 1-on-1 guidance.  
> **Renamed from `Sovran_SystemsOS` → `SovranOS`.** Existing installs upgrade seamlessly via legacy flake aliases. Mirrored to our self-hosted [Gitea](https://git.sovransystems.com/Sovran_Systems/Sovran_SystemsOS).

---

## Why SovranOS?

- **Already installed & connected:** Everyday desktop (GNOME), **LibreOffice** (Microsoft Office replacement), private browsers (**Brave Origin**, **Firefox**, **Tor Browser**), Bitcoin Core, Electrs, LND, Tor, wallets (Sparrow, Bisq), and personal cloud apps come pre-wired out of the box — no Docker or app-store hunting.
- **Two-drive isolation & automatic hourly/daily OS backups (recommended):** Putting the Bitcoin timechain on a dedicated ≥2 TB NVMe keeps 24/7 `bitcoind`/`electrs`/`lnd` disk wear off your main OS drive, preserves your synced timechain across OS reinstalls, and runs **automatic hourly & daily `rsnapshot` backups of your main OS drive** (`/home`, `/var/lib`, `/etc/nixos`, `/etc/nix-bitcoin-secrets` — 5 hourly + 5 daily) onto the second drive, alongside USB backups in SovranOS Hub.
- **Built-in online access:** Optionally take Bitcoin payments and donations online in **Bitcoin Full Stack** (BTCPay Server & LNURL — no bank can stop you and no middleman fees), or run your own website (WordPress), personal cloud (Nextcloud), and private chat with audio & video calling for friends, family, or collaborators in **Full Home System**.
- **Isolated, minimal-permission safety:** Bitcoin services, **SovranOS Hub** (unprivileged `sovran-hub` + narrow `SO_PEERCRED` helper), and desktop apps run isolated by default. Keep cold storage keys on a hardware wallet — run **Bitcoin Full Stack** or **Full Home System** on a dedicated computer managed from SovranOS Hub, or use the desktop directly.
- **Tested, one-click updates & 100% AGPL-3.0:** Pure NixOS flake with systemd sandboxing, automatic PostgreSQL major upgrades ([guide](docs/postgresql-major-upgrades.md)), pre-tested releases installed with one click in SovranOS Hub, zero telemetry, and no commercial source-available lock-in.

| | **SovranOS** | **Start9 (StartOS 0.4.2)** | **Umbrel (umbrelOS 2.1)** |
| :--- | :--- | :--- | :--- |
| **Apps Included** | **Pre-installed & connected** (`custom.nix` extensible) | Install & connect from app store | Install & connect from 400+ app store |
| **Everyday Desktop** | **Yes** (GNOME, LibreOffice, Brave Origin, Firefox, Tor Browser, Sparrow, Bisq) | No (server box only) | No (server box only) |
| **Online Access** | **Built-in** — optional online Bitcoin payments/donations (BTCPay & LNURL) in Bitcoin Full Stack + website, personal cloud & audio/video chat in Full Home System *(uses home IP; see guide)* | Public domains (via router or StartTunnel VPS), WireGuard & Tor configured per app | Private remote access via Tailscale or opt-in Tor *(closed to public websites/payments by default)* |
| **Drives & Backups** | **Two-drive isolation + automatic hourly/daily OS backups** *(single ≥2 TB drive also works for Bitcoin Full Stack)* | Single data drive for apps; manual encrypted USB/LAN backups *(pauses apps)* | Multiple drives (OpenZFS FailSafe RAID) + automatic encrypted hourly USB/NAS/Umbrel backups |
| **Built-In Safety** | Unprivileged `sovran-hub` + systemd sandboxing; cold keys stay on hardware wallet *(dedicated box or desktop)* | Isolated containers | Isolated containers |
| **Updates** | **Tested, one-click updates** in SovranOS Hub (native NixOS flake, zero Docker) | OS and apps updated separately (Debian + LXC containers) | OS updates separately from individual apps (Debian + Docker) |
| **License** | **AGPL-3.0** (free & open source forever) | Open source | PolyForm Noncommercial *(source-available, not OSI open source)* |

<sub>*Comparison checked December 20, 2026 against StartOS 0.4.2 and umbrelOS 2.1. Spot something outdated or inaccurate? [Open an issue](https://github.com/sovransystems/SovranOS/issues/new?title=Comparison+table+correction) or [send us a correction](mailto:support@sovransystems.com?subject=Comparison%20table%20correction).*</sub>

---

## Three Install Options

Every install option includes the GNOME desktop, **LibreOffice**, **Brave Origin**, **Firefox**, **Tor Browser**, **SovranOS Hub**, and optional Bitcoin wallets (Sparrow & Bisq). For maximum Bitcoin separation, run **Bitcoin Full Stack** or **Full Home System** on a dedicated computer managed from SovranOS Hub and keep cold storage keys on a hardware wallet.

| Install Option (Installer Role) | Included Stack | Storage (Recommended) | Online Access & Exposure |
| :--- | :--- | :--- | :--- |
| **1 · Desktop Only** (`Desktop`) | GNOME, LibreOffice, Brave Origin, Firefox, Tor Browser, Sparrow, Bisq, Bisq 2, Tor, Mullvad VPN *(unconfigured; disable via `services.mullvad-vpn.enable = lib.mkForce false;`)* | **256 GB+ SSD** *(16 GB RAM)* | **None.** Publishes nothing; ships with no SSH daemon. Standalone. |
| **2 · Bitcoin Full Stack** (`Node`) | Everything in Desktop Only + Bitcoin Core, Electrs, Tor, LND, RTL, native NWC, BTCPay Server, LNURL, optional Mempool, Zeus QR | **256 GB+ OS + ≥2 TB second NVMe** *(single ≥2 TB NVMe also works; [guide](docs/single-drive-bitcoin-node.md))* | **LAN & Tor by default.** Optionally turn on online Bitcoin payments & donations (BTCPay Server / LNURL) — exposes your home IP only if enabled. Can expand into Full Home System. |
| **3 · Full Home System** (`Server + Desktop`) | Everything in Bitcoin Full Stack + Nextcloud (personal cloud), WordPress (website), Matrix Synapse / Element + LiveKit (private chat, audio & video calling), Vaultwarden, Nostr relay, Caddy HTTPS | **256 GB+ OS + ≥2 TB second NVMe** *(32 GB RAM recommended)* | **Online hosting** (ports 80/443 + DDNS). Links your private web address to your home IP — see [home-IP guide](#server--desktop-and-your-home-ip-address). |

### Server + Desktop and your home IP address

**Full Home System (`Server + Desktop`) publishes services online, so your private web address resolves to your home connection's public IP address** (the ISP-assigned router address, e.g., `203.0.113.42` — not your name or street address).

Enabling online services points a [Njal.la](https://njal.la) Dynamic DNS record at your router (`sovran-ddns-update`), opens TCP/UDP 80 & 443 for automatic Caddy HTTPS, and logs hostnames in public Certificate Transparency logs. Confirm your ISP allows port forwarding (not behind CGNAT) before choosing **Full Home System** — or use **Bitcoin Full Stack** (`Node`, Tor/LAN) or **Desktop Only** (`Desktop`) to keep your home IP address private.

---

## SovranOS Hub

Built-in management interface available locally on desktop and — on **Bitcoin Full Stack** (`Node`) and **Full Home System** (`Server + Desktop`) — on your LAN at `http://sovransystemsos.local:8937` (login-protected, LAN-restricted, running unprivileged with a narrow `SO_PEERCRED` helper).

- Manage Bitcoin, Lightning, and personal cloud apps, web addresses, QR wallet links, USB backups, tested one-click OS updates, and Nix store integrity checks
- Optional 24-hour **Tech Support** on Node and Server + Desktop (requires enabling SSH Remote Access, off by default; Desktop ships with no SSH or support account — see [`SECURITY.md`](SECURITY.md#restricted-support-access))

<img src="assets/sovran-hub-screenshot.webp" alt="SovranOS Hub" width="800" />

---

## Install SovranOS

1. **Download the ISO & checksum:**
   [Sovran_SystemsOS-1.3.1.iso](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.1.iso) ·
   [Sovran_SystemsOS-1.3.1.iso.sha256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.3.1.iso.sha256) ·
   [`KEYS.asc`](KEYS.asc)
2. **Verify GPG signature & SHA-256** before flashing:
   ```bash
   # Fingerprint: B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619
   curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import
   gpg --verify Sovran_SystemsOS-1.3.1.iso.sha256.asc Sovran_SystemsOS-1.3.1.iso.sha256
   sha256sum --check Sovran_SystemsOS-1.3.1.iso.sha256
   ```
3. **Flash to USB** (Balena Etcher or `dd`), boot from USB, and choose your install option in the graphical installer.

<details>
<summary><strong>macOS / Windows checksums & VM testing notes</strong></summary>

- **macOS:** `shasum -a 256 Sovran_SystemsOS-1.3.1.iso`
- **Windows:** `Get-FileHash .\Sovran_SystemsOS-1.3.1.iso -Algorithm SHA256`
- **VMs (QEMU/KVM, Proxmox, VirtualBox):** 8–32 GB RAM, UEFI preferred (GRUB fallback on BIOS), NAT/bridged networking. Use a 256 GB+ thin-provisioned OS disk + 2 TB second disk (or single ≥2 TB full / ≥256 GB VM-only pruned disk for Bitcoin Full Stack — see [Storage & VM Testing Guide](docs/single-drive-bitcoin-node.md)). Never put real funds on a trial VM.
- **Hub LAN troubleshooting:** `http://sovransystemsos.local:8937` applies to Bitcoin Full Stack (`Node`) & Full Home System (`Server + Desktop`) only; wait 2–3 minutes after first boot, stay on the same LAN, and pause client VPNs.

</details>

---

## Build from Source

```bash
git clone https://github.com/sovransystems/SovranOS.git && cd SovranOS
nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
```

<details>
<summary><strong>Repository layout & dev commands</strong></summary>

| Path | Purpose |
| :--- | :--- |
| `flake.nix` · `configuration.nix` | Flake outputs, base host, GNOME, LibreOffice, private browsers, hardening, `rsnapshot` two-drive backups |
| `modules/core/` · `modules/*.nix` | Install options/roles, Hub, Caddy, DDNS, Bitcoin integration (`Sovran_Bitcoin`), self-hosted services |
| `app/sovranos_hub/` | SovranOS Hub FastAPI app (`routers/`), privileged helper (`priv_helper.py`), backup scripts, UI |
| `iso/` · `docs/` | Graphical/headless installers & operator guides ([hardware & VMs](docs/HARDWARE.md), [storage/VM](docs/single-drive-bitcoin-node.md), [PostgreSQL](docs/postgresql-major-upgrades.md)) |
| `scripts/` · `tests/` | Release/signing scripts & 530+ automated tests (`pytest -v tests/` && `node tests/update_review_test.js`) |

```bash
nixos-rebuild build --flake .#nixos
sudo nixos-rebuild switch --flake .#nixos
./scripts/release-stable.sh [version]
./scripts/upload-cdn.sh --sign --attach-release --upload
```

</details>

---

## Security, Acknowledgements & License

- **Security:** Firewall on by default, SSH/RDP off by default (no SSH on Desktop Only), systemd sandboxing, Tor-enforced Bitcoin stack, build-time CVE assertions. Read [`SECURITY.md`](SECURITY.md) for our threat model, unprivileged Hub/helper architecture, and private vulnerability reporting.
- **Built on:** [NixOS](https://nixos.org), [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) (adapted from [`nix-bitcoin`](https://github.com/fort-nix/nix-bitcoin)), [`btc-clients-nix`](https://github.com/emmanuelrosa/btc-clients-nix), and upstream Bitcoin & FOSS projects (see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)).
- **License:** **[AGPL-3.0](LICENSE)** · Contribute via [`CONTRIBUTING.md`](CONTRIBUTING.md), [Issues](https://github.com/sovransystems/SovranOS/issues), or [Discussions](https://github.com/sovransystems/SovranOS/discussions).
