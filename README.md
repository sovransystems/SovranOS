<div align="center">

<img src="iso/assets/sovran-hub-icon.svg" alt="SovranOS logo" width="144" />

# SovranOS

### Privacy. Sovereignty. Bitcoin.

**The pre-packaged sovereign desktop, Bitcoin node & self-hosting OS built on NixOS.**  
Zero containers · Two-drive redundant OS backups · Atomic rollbacks · 100% AGPL-3.0

[![CI](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-blue.svg)](LICENSE)

[Website](https://sovransystems.com) ·
[Download ISO](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso) ·
[SHA-256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso.sha256) ·
[Install](#install-sovranos) ·
[Discussions](https://github.com/sovransystems/SovranOS/discussions) ·
[Build from Source](#build-from-source)

<img src="assets/desktop-screenshot.webp" alt="SovranOS — Privacy. Sovereignty. Bitcoin." width="800" />

</div>

> **Renamed from `Sovran_SystemsOS` → `SovranOS`.** Existing installs upgrade seamlessly via legacy flake aliases. Mirrored to our self-hosted [Gitea](https://git.sovransystems.com/Sovran_Systems/Sovran_SystemsOS).

---

## Why SovranOS?

- **Pre-installed & pre-wired:** Bitcoin Core, Electrs, LND, Tor, wallets (Sparrow, Bisq), privacy browsers, and self-hosted apps come ready out of the box — no Docker or manual wiring.
- **Two-drive isolation & redundant OS backups (recommended):** Putting the Bitcoin timechain on a dedicated ≥2 TB NVMe keeps 24/7 `bitcoind`/`electrs`/`lnd` disk wear off your OS drive, preserves your synced timechain across OS reinstalls, and runs **automatic hourly & daily `rsnapshot` backups of the main OS drive** (`/home`, `/var/lib`, `/etc/nixos`, `/etc/nix-bitcoin-secrets` — 5 hourly + 5 daily) onto the second drive, alongside manual USB backups in SovranOS Hub.
- **Real x86\_64 workstation or appliance:** Choose **Desktop**, dedicated **Node**, or all-in-one **Server + Desktop** — not a cramped single-drive Raspberry Pi.
- **Zero Docker & atomic rollbacks:** Pure NixOS flake with strict systemd sandboxing, automatic PostgreSQL major upgrades ([guide](docs/postgresql-major-upgrades.md)), and instant rollback to the previous boot generation.
- **100% AGPL-3.0:** No commercial source-available lock-in and no telemetry.

| | **SovranOS** | **Start9 (StartOS)** | **Umbrel** |
| :--- | :--- | :--- | :--- |
| **Setup** | Pre-installed & pre-wired (`custom.nix` extensible) | App marketplace (~40+ apps) | Docker app store (100+ apps) |
| **Full Desktop OS** | **Yes** (GNOME, Brave, Firefox, Sparrow, Bisq) | No (headless only) | No (headless only) |
| **Storage & Redundancy** | **Two-drive isolation + automatic hourly/daily OS snapshots** | Single drive | Single drive |
| **Foundation** | Native **NixOS Flake** (zero Docker, atomic rollbacks) | Debian + containers | Debian/Ubuntu + Docker |
| **License** | **AGPL-3.0** | Open source | Source-available (PolyForm) |

---

## Choose Your Role

Keep your dedicated Bitcoin/home server separate from daily browsing whenever possible.

| Role | Included Stack | Storage (Recommended) | Network Exposure |
| :--- | :--- | :--- | :--- |
| **Node** *(Recommended for Bitcoiners)* | Bitcoin Core, Electrs, Tor, LND, RTL, native NWC, BTCPay, optional Mempool, Zeus QR, Sparrow/Bisq | **256 GB+ OS + ≥2 TB data NVMe** *(single ≥2 TB NVMe also supported; [guide](docs/single-drive-bitcoin-node.md))* | **LAN & Tor.** Exposes your home IP address only if you enable public BTCPay or NWC. |
| **Server + Desktop** | Full Node stack + Nextcloud, Matrix Synapse / Element (+ LiveKit), Vaultwarden, WordPress, Nostr relay, Caddy HTTPS | **256 GB+ OS + ≥2 TB data NVMe** *(16–32 GB RAM)* | **Public internet** (ports 80/443 + DDNS). See [home IP notes](#server--desktop-and-your-home-ip-address). |
| **Desktop** | GNOME, Brave Origin, Firefox, Sparrow, Bisq, Bisq 2, Tor, Mullvad VPN (unconfigured; disable via `services.mullvad-vpn.enable = lib.mkForce false;`) | **256 GB+ SSD** *(16 GB RAM)* | **None.** Publishes nothing; ships with no SSH daemon. |

### Server + Desktop and your home IP address

**Server + Desktop publishes services on the public internet, so your domain resolves to your home connection's public IP address** (the ISP-assigned router address, e.g., `203.0.113.42`).

Enabling public services points a [Njal.la](https://njal.la) Dynamic DNS record at your router (`sovran-ddns-update`), opens TCP/UDP 80 & 443 for automatic Caddy HTTPS, and logs hostnames in public Certificate Transparency logs. Confirm your ISP allows port forwarding (not behind CGNAT) before choosing **Server + Desktop** — or use **Node** (Tor/LAN) or **Desktop** to keep your home IP address private.

---

## SovranOS Hub

Built-in control panel available locally on desktop and — on **Node** and **Server + Desktop** — on your LAN at `http://sovransystemsos.local:8937` (login-protected, LAN-restricted, running unprivileged with a narrow `SO_PEERCRED` helper).

- Manage Bitcoin, Lightning, and self-hosted services, domains, QR wallet links, USB backups, atomic OS updates, and Nix store integrity checks
- Optional 24-hour **Tech Support** on Node and Server + Desktop (requires enabling SSH Remote Access, off by default; Desktop ships with no SSH or support account — see [`SECURITY.md`](SECURITY.md#restricted-support-access))

<img src="assets/sovran-hub-screenshot.webp" alt="SovranOS Hub" width="800" />

---

## Install SovranOS

1. **Download the ISO & checksum:**
   [Sovran_SystemsOS-1.2.9.iso](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso) ·
   [Sovran_SystemsOS-1.2.9.iso.sha256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso.sha256) ·
   [`KEYS.asc`](KEYS.asc)
2. **Verify GPG signature & SHA-256** before flashing:
   ```bash
   # Fingerprint: B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619
   curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import
   gpg --verify Sovran_SystemsOS-1.2.9.iso.sha256.asc Sovran_SystemsOS-1.2.9.iso.sha256
   sha256sum --check Sovran_SystemsOS-1.2.9.iso.sha256
   ```
3. **Flash to USB** (Balena Etcher or `dd`), boot from USB, and follow the graphical installer.

<details>
<summary><strong>macOS / Windows checksums & VM testing notes</strong></summary>

- **macOS:** `shasum -a 256 Sovran_SystemsOS-1.2.9.iso`
- **Windows:** `Get-FileHash .\Sovran_SystemsOS-1.2.9.iso -Algorithm SHA256`
- **VMs (QEMU/KVM, Proxmox, VirtualBox):** 8–32 GB RAM, UEFI preferred (GRUB fallback on BIOS), NAT/bridged networking. Use a 256 GB+ thin-provisioned OS disk + 2 TB data disk (or single ≥2 TB full / ≥256 GB VM-only pruned disk for Node — see [Storage & VM Testing Guide](docs/single-drive-bitcoin-node.md)). Never put real funds on a trial VM.
- **Hub LAN troubleshooting:** `http://sovransystemsos.local:8937` applies to Node & Server + Desktop only; wait 2–3 minutes after first boot, stay on the same LAN, and pause client VPNs.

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
| `flake.nix` · `configuration.nix` | Flake outputs, base host, GNOME, hardening, `rsnapshot` two-drive backups |
| `modules/core/` · `modules/*.nix` | Roles, Hub, Caddy, DDNS, Bitcoin integration (`Sovran_Bitcoin`), self-hosted services |
| `app/sovranos_hub/` | SovranOS Hub FastAPI app (`routers/`), privileged helper (`priv_helper.py`), backup scripts, UI |
| `iso/` · `docs/` | Graphical/headless installers & operator guides ([storage/VM](docs/single-drive-bitcoin-node.md), [PostgreSQL](docs/postgresql-major-upgrades.md)) |
| `scripts/` · `tests/` | Release/signing scripts & 530+ automated tests (`pytest -v tests/` && `node tests/update_review_test.js`) |

```bash
nixos-rebuild build --flake .#nixos
sudo nixos-rebuild switch --flake .#nixos   # or --rollback
./scripts/release-stable.sh [version]
./scripts/upload-cdn.sh --sign --attach-release --upload
```

</details>

---

## Security, Acknowledgements & License

- **Security:** Firewall on by default, SSH/RDP off by default (no SSH on Desktop), systemd sandboxing, Tor-enforced Bitcoin stack, build-time CVE assertions. Read [`SECURITY.md`](SECURITY.md) for our threat model, unprivileged Hub/helper architecture, and private vulnerability reporting.
- **Built on:** [NixOS](https://nixos.org), [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) (adapted from [`nix-bitcoin`](https://github.com/fort-nix/nix-bitcoin)), [`btc-clients-nix`](https://github.com/emmanuelrosa/btc-clients-nix), and upstream Bitcoin & FOSS projects (see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)).
- **License:** **[AGPL-3.0](LICENSE)** · Contribute via [`CONTRIBUTING.md`](CONTRIBUTING.md), [Issues](https://github.com/sovransystems/SovranOS/issues), or [Discussions](https://github.com/sovransystems/SovranOS/discussions).
