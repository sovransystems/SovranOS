<div align="center">

<img src="iso/assets/sovran-hub-icon.svg" alt="SovranOS logo" width="144" />

# SovranOS

### Privacy. Sovereignty. Bitcoin.

**The pre-packaged sovereign desktop, Bitcoin node & self-hosting OS built on NixOS.**  
Everything pre-installed and pre-wired out of the box · Zero containers · Atomic rollbacks · 100% AGPL-3.0

[![CI](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL%203.0-blue.svg)](LICENSE)

[Website](https://sovransystems.com) ·
[Download ISO](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso) ·
[Verify SHA-256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso.sha256) ·
[Quickstart](#install-sovranos) ·
[Why SovranOS](#why-sovranos) ·
[Discussions](https://github.com/sovransystems/SovranOS/discussions) ·
[Build from Source](#build-from-source)

<img src="assets/desktop-screenshot.webp" alt="SovranOS — Privacy. Sovereignty. Bitcoin." width="800" />

*One reproducible NixOS operating system, three install roles: a private **Desktop** workstation, a dedicated Bitcoin **Node**, or an all-in-one **Server + Desktop** — with Bitcoin, Lightning, wallets, privacy browsers, and self-hosted apps already installed and wired together.*

</div>

> **Renamed from `Sovran_SystemsOS` → `SovranOS`.** Existing installations continue upgrading seamlessly — legacy flake outputs and NixOS module aliases remain supported.
> **Sovereign mirror:** Primary development, issues, and discussions live here on [GitHub](https://github.com/sovransystems/SovranOS), mirrored to our self-hosted [Gitea](https://git.sovransystems.com/Sovran_Systems/Sovran_SystemsOS).

---

## Contents

- [Why SovranOS?](#why-sovranos)
- [Choose Your Role](#choose-your-role)
- [What Is Included](#what-is-included)
- [SovranOS Hub](#sovranos-hub)
- [Install SovranOS](#install-sovranos)
- [For Developers & NixOS Users](#for-developers--nixos-users)
- [Security & Threat Model](#security--threat-model)
- [Acknowledgements](#acknowledgements)
- [License & Contributing](#license--contributing)

---

## Why SovranOS?

Most Bitcoin node and home-server OSes give you an empty headless box running Docker containers — leaving you to figure out what Electrs, LND, Tor, and wallets are, install them one by one, and wire them together yourself.

**SovranOS is built differently — pre-packaged and native on [NixOS](https://nixos.org) flakes:**

- **Pre-installed & pre-wired out of the box** — You don't need to know how to assemble a Bitcoin node or self-hosted stack. Bitcoin Core, Electrs, LND, Tor, wallets (Sparrow, Bisq), privacy browsers, and self-hosted apps come already installed and wired together — ready to use from day one.
- **Full sovereign computer, not just a headless box** — Install it as a private **Desktop** computer, a dedicated Bitcoin **Node**, or an all-in-one **Server + Desktop**.
- **Zero Docker sprawl** — Every service runs natively with strict systemd sandboxing, isolated service accounts, and pinned flake inputs.
- **Atomic upgrades & one-command rollbacks** — Every OS generation is immutable and reproducible. If an update ever misbehaves, roll back to the previous known-good boot in seconds.
- **Automatic PostgreSQL major upgrades** — Database migrations run automatically via a pre-start gate during upgrades — no manual `pg_upgrade` surgery.
- **Bitcoin-grade defaults** — Built on our standalone [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) flake (adapted from `nix-bitcoin`) with Tor enforcement, zero-fetch Nix-native Nostr Wallet Connect (`sovran-nwc`), and automatic wallet-to-node wiring.
- **Genuinely Free Software (AGPL-3.0)** — No source-available commercial lock-in, no telemetry, and full reproducibility from source.

### How SovranOS compares to Start9 and Umbrel

| | **SovranOS** | **Start9 (StartOS)** | **Umbrel** |
| :--- | :--- | :--- | :--- |
| **Setup & Apps** | **Pre-installed & pre-wired out of the box** (extensible via `custom.nix`) | Install & configure apps from marketplace (~40+ apps) | Install & configure apps from Docker app store (100+ apps) |
| **Full Desktop OS** | **Yes** (GNOME, Brave, Firefox, Sparrow, Bisq — Desktop or Server + Desktop) | No (headless server only) | No (headless server only) |
| **Foundation** | Native **NixOS Flake** (declarative, zero Docker) | Hardened Debian + isolated containers | Debian/Ubuntu + Docker Compose |
| **Upgrades & Rollbacks** | **Atomic OS-level generations + instant rollback** | Manual package upgrades | Automatic / manual container updates |
| **License** | **AGPL-3.0** (100% FOSS) | Fully open source | Source-available (PolyForm) |
| **Bitcoin Stack** | Bitcoin Core, Electrs, LND, RTL, BTCPay, Mempool, native NWC, Tor | Bitcoin Core, Electrs/Fulcrum, LND/CLN, BTCPay, Mempool, Tor | Bitcoin Core, Electrs, LND/CLN, BTCPay, Mempool, Tor |
| **Hardware** | x86\_64 (dedicated PC, mini-PC, or VM) | Raspberry Pi, x86\_64, Start9 hardware | Raspberry Pi, x86\_64, Umbrel Home |

*Be honest about trade-offs:* If you want a large third-party Docker app store on a Raspberry Pi, Umbrel or Start9 will fit better today. If you want **everything already installed and wired together — a full sovereign desktop, dedicated Bitcoin node, or home server on reproducible, Docker-free NixOS with atomic rollbacks** — SovranOS is built for you.

---

## Choose Your Role

For strong operational security, **keep your dedicated Bitcoin/home server separate from your daily browsing machine** whenever possible. SovranOS lets you install the exact role you need on dedicated hardware:

| Role | Best For | Included Stack | Network Exposure |
| :--- | :--- | :--- | :--- |
| **Node** *(Recommended for Bitcoiners)* | Dedicated Bitcoin & Lightning node appliance (headless LAN management) | Bitcoin Core, Electrs, Tor, LND, Ride The Lightning, native NWC, BTCPay Server, optional Mempool, Zeus mobile QR setup, auto-connected Sparrow/Bisq | **LAN & Tor by default.** Exposes your home connection's public IP address only if you explicitly enable *Put BTCPay Server Online* or *Lightning Wallet Connections*. |
| **Server + Desktop** | Dedicated home server for Bitcoin + private cloud, chat, passwords, and web | Complete Node stack + Nextcloud, Matrix Synapse / Element (+ optional LiveKit calling), Vaultwarden, WordPress, optional Nostr relay, Caddy HTTPS | **Public internet** (ports 80/443 + Dynamic DNS), so your domain resolves to your home connection's public IP address — a number such as `203.0.113.42`. See [exposure notes](#server--desktop-and-your-home-ip-address). |
| **Desktop** | Private everyday Linux workstation with built-in self-custody tools | GNOME desktop, Brave Origin, Firefox, Sparrow Wallet, Bisq, Bisq 2, Tor, and the stock Mullvad VPN app (unconfigured; disable via `services.mullvad-vpn.enable = lib.mkForce false;` in `custom.nix`) | **None.** Publishes nothing on your LAN or the internet; ships with no SSH daemon. |

### Recommended Hardware

| | **Node** | **Server + Desktop** | **Desktop** |
| :--- | :--- | :--- | :--- |
| **CPU** | 64-bit Intel/AMD (~3 yrs old or newer) | Same as Node | 64-bit Intel/AMD (~2018+) |
| **RAM** | 16 GB | 32 GB | 16 GB |
| **Storage** | Single ≥2 TB NVMe *(or 256 GB+ OS + ≥2 TB data drive)* | 256 GB+ NVMe (OS) + ≥2 TB NVMe (timechain) | 256 GB SSD |
| **Network** | Unmetered, ~200 Mbps down / 50 Mbps up | Same as Node + router port forwarding & domain | Any broadband |

*(Single-drive full archival Bitcoin Nodes are supported on ≥2 TB drives — see [Single-Drive & VM Testing Guide](docs/single-drive-bitcoin-node.md). Local LAN HTTPS and zero-config private mesh VPN remote access are next on our active roadmap — see [Issues](https://github.com/sovransystems/SovranOS/issues) to follow or contribute.)*

### Server + Desktop and your home IP address

**Server + Desktop publishes services on the public internet, so your domain resolves to your home connection's public IP address.** This is standard for any self-hosted clearnet server on a residential connection.

> **What "home IP address" means.** Your internet provider assigns your router a number, called its public IP address (e.g., `203.0.113.42`). Only your ISP can link that number to a customer account; nothing in a DNS record carries your name or street address.

Enabling public services in **Server + Desktop** (or enabling *Put BTCPay Server Online* / *Lightning Wallet Connections* in **Node**) points a [Njal.la](https://njal.la) Dynamic DNS record at your router and opens ports 80 and 443 for automatic HTTPS via Caddy:

- **Public DNS & Certificate Transparency:** Your domain's `A` record points to your ISP-assigned IP, and service hostnames (e.g., `vault.yourdomain.com`) appear in public Certificate Transparency logs.
- **Routine internet scanning:** Open ports 80/443 receive automated background probes; only enabled services respond, each behind its own authentication, with backends bound to loopback.
- **Prerequisite:** Confirm your ISP allows port forwarding (not behind CGNAT) before choosing **Server + Desktop**. If you prefer not to publish your home IP address at all, use **Node** (with public features off), **Desktop**, or front the server with a remote reverse proxy.

<details>
<summary><strong>How Dynamic DNS & certificates work under the hood</strong></summary>

- Create a Dynamic DNS record at Njal.la and paste its `njal.la` update URL into SovranOS Hub.
- `sovran-ddns-update` updates the record on save, 2 minutes after boot, and every 15 minutes (`modules/core/njalla.nix`).
- When a domain-backed service is enabled, the firewall opens TCP/UDP 80 and 443 so Caddy can obtain public TLS certificates (`modules/core/caddy.nix`).

</details>

---

## What Is Included

- **Bitcoin & Lightning** — [Bitcoin Core](https://bitcoin.org), [Electrs](https://github.com/romanz/electrs), [Tor](https://www.torproject.org), [LND](https://github.com/lightningnetwork/lnd), [Ride The Lightning](https://github.com/Ride-The-Lightning/RTL), built-in Nix-native Lightning Wallet Connections (NWC), [BTCPay Server](https://btcpayserver.org), [Sparrow Wallet](https://sparrowwallet.com), [Bisq](https://bisq.network), [Bisq 2](https://github.com/bisq-network/bisq2), QR setup for [Zeus](https://zeusln.com/), and optional [Mempool](https://github.com/mempool/mempool).
- **Private Communications** — [Matrix Synapse](https://github.com/element-hq/synapse) & [Element](https://element.io), optional E2E audio/video calling via [LiveKit](https://livekit.io), and optional [`nostr-rs-relay`](https://git.sr.ht/~gheartsfield/nostr-rs-relay).
- **Private Cloud & Web** — [Nextcloud](https://nextcloud.com) (files, calendars, contacts), [Vaultwarden](https://github.com/dani-garcia/vaultwarden) password vault, [WordPress](https://wordpress.org), [Caddy](https://caddyserver.com) reverse proxy, and optional remote desktop.
- **Desktop Foundation** — [GNOME](https://www.gnome.org), [Brave Origin](https://brave.com/origin/), [Firefox](https://www.mozilla.org/firefox), and [Mullvad VPN](https://mullvad.net) (Desktop role only).

> SovranOS provides tools for self-custody and peer-to-peer Bitcoin use. You remain solely responsible for protecting your keys and verifying offline backups.

---

## SovranOS Hub

**SovranOS Hub** is the built-in control panel — available as a local desktop app and, on **Node** and **Server + Desktop**, from any browser on your local network at `http://sovransystemsos.local:8937` (login-protected and restricted to local/LAN addresses).

- Start, stop, and inspect Bitcoin, Lightning, and self-hosted services
- Toggle features, configure domains/credentials, and connect mobile wallets via QR
- Apply atomic OS updates and run Nix store integrity checks without touching a terminal
- Grant optional, time-limited **Tech Support** access on Node and Server + Desktop (requires explicitly enabling SSH Remote Access, which is off by default; Desktop ships with no SSH or support account — see [`SECURITY.md`](SECURITY.md#restricted-support-access))

<img src="assets/sovran-hub-screenshot.webp" alt="SovranOS Hub — manage your Bitcoin node and self-hosted services from one screen" width="800" />

*SovranOS Hub — manage Bitcoin Core, Lightning, self-hosted apps, backups, and atomic OS updates from one screen.*

---

## Install SovranOS

> **Want to test-drive it safely first?** Boot the ISO in a VM (Proxmox, QEMU/KVM, VirtualBox, or VMware) before wiping hardware — see *Installing in a virtual machine* below. Never put real funds on a trial VM.

1. **Check hardware & pick your role** ([Node, Server + Desktop, or Desktop](#choose-your-role)).
2. **Download the installer & checksum:**
   - [Sovran_SystemsOS-1.2.9.iso](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso)
   - [Sovran_SystemsOS-1.2.9.iso.sha256](https://downloads.sovransystems.com/Sovran_SystemsOS-1.2.9.iso.sha256)
3. **Verify your download before flashing** (never skip this step):
   ```bash
   # 1. Import the Sovran Systems release signing key (one time)
   #    Fingerprint: B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619
   curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import

   # 2. Verify the GPG signature on the checksum file (from the GitHub Release)
   gpg --verify Sovran_SystemsOS-1.2.9.iso.sha256.asc Sovran_SystemsOS-1.2.9.iso.sha256

   # 3. Verify the ISO matches the signed checksum
   sha256sum --check Sovran_SystemsOS-1.2.9.iso.sha256
   # Expected: Sovran_SystemsOS-1.2.9.iso: OK
   ```
   *(Public release signing key: [`KEYS.asc`](KEYS.asc) · also published on `keys.openpgp.org`.)*
4. **Flash to USB** using [Balena Etcher](https://etcher.balena.io) or `dd` (this erases the USB drive).
5. **Boot from USB** via your machine's boot menu (`F12`, `F11`, `F10`, `Esc`, or `Delete`) and follow the graphical installer.

<details>
<summary><strong>macOS & Windows checksum commands</strong></summary>

- **macOS:**
  ```bash
  shasum -a 256 Sovran_SystemsOS-1.2.9.iso
  ```
- **Windows (PowerShell):**
  ```powershell
  Get-FileHash .\Sovran_SystemsOS-1.2.9.iso -Algorithm SHA256
  ```
Compare the output hash against the contents of `Sovran_SystemsOS-1.2.9.iso.sha256` — stop if they do not match identically.

</details>

<details>
<summary><strong>Installing in a virtual machine</strong></summary>

- **RAM:** 8 GB+ for Desktop, 16 GB for Node, 32 GB for Server + Desktop.
- **Disks:** 256 GB+ thin-provisioned virtual OS disk (VirtIO, SATA, SCSI, or NVMe — USB disks are hidden by the installer). For **Node**, use a single ≥2 TB thin-provisioned virtual disk (full archival), a ≥256 GB virtual disk for VM-only pruned testing (Electrs & Mempool disabled), or a second 2 TB virtual data disk. For **Server + Desktop**, add a second 2 TB thin-provisioned virtual disk. See [Single-Drive & VM Testing Guide](docs/single-drive-bitcoin-node.md).
- **Firmware & network:** UEFI preferred (falls back to GRUB on legacy BIOS); NAT or bridged networking with internet access.

</details>

<details>
<summary><strong>Troubleshooting local Hub access & community help</strong></summary>

If `http://sovransystemsos.local:8937` does not open from another device on your LAN:
1. Confirm you installed **Node** or **Server + Desktop** (Desktop does not expose SovranOS Hub on the LAN).
2. Wait 2–3 minutes after first boot and include `:8937` in the URL.
3. Confirm both devices are on the same LAN (not guest Wi-Fi) and temporarily pause any client-side VPN.

Need help? Ask in **[GitHub Discussions](https://github.com/sovransystems/SovranOS/discussions)** or visit **[sovransystems.com](https://sovransystems.com)** for guided setup and pre-built hardware.

</details>

---

## For Developers & NixOS Users

SovranOS is a pure Nix flake combining NixOS, our standalone [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) flake input (bridged via `modules/sovran-bitcoin-integration.nix`), desktop Bitcoin clients from [`btc-clients-nix`](https://github.com/emmanuelrosa/btc-clients-nix), and the Python/FastAPI + vanilla JS SovranOS Hub (`app/`).

### Build from source

Requires Nix with flakes enabled:

```bash
git clone https://github.com/sovransystems/SovranOS.git
cd SovranOS

nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
```

The built ISO is linked under `./result`.

<details>
<summary><strong>Common NixOS, testing & release commands</strong></summary>

```bash
# Run automated test suites locally
pytest -v tests/
node tests/update_review_test.js

# Build / test / switch / roll back system configuration
nixos-rebuild build --flake .#nixos
sudo nixos-rebuild test --flake .#nixos
sudo nixos-rebuild switch --flake .#nixos
sudo nixos-rebuild switch --rollback

# Cut, sign, and publish a release
./scripts/release-stable.sh [version]
./scripts/upload-cdn.sh --sign --attach-release --upload
```

</details>

PostgreSQL major-version upgrades run automatically via a PostgreSQL pre-start gate during a NixOS switch or reboot — see the [PostgreSQL upgrade and recovery guide](docs/postgresql-major-upgrades.md) for architecture details and troubleshooting.

### Repository layout

| Path | Purpose |
| :--- | :--- |
| `flake.nix` / `flake.lock` | Pinned inputs, `nixosModules.SovranOS`, legacy aliases, and ISO outputs |
| `configuration.nix` | Base host, boot, GNOME desktop, users, hardening, and backups |
| `modules/core/` | Roles, Hub service, Caddy, DDNS, desktop wiring, support, remote deploy |
| `modules/sovran-bitcoin-integration.nix` | OS-specific overrides for the `Sovran_Bitcoin` flake input |
| `modules/*.nix` | Self-hosted services (Synapse, LiveKit, nostr-rs-relay, Nextcloud, Vaultwarden, WordPress), wallet autoconnect, RDP, SSH, Mullvad |
| `app/sovranos_hub/` | SovranOS Hub FastAPI backend (`routers/`), privileged helper (`priv_helper.py`), backup scripts, templates, and web UI |
| `iso/` | Graphical & headless installers and live ISO configuration |
| `docs/` | Operator guides ([single-drive Bitcoin Node](docs/single-drive-bitcoin-node.md), [PostgreSQL major upgrades](docs/postgresql-major-upgrades.md)) |
| `scripts/` · `tests/` | Release/signing/CDN automation and 530+ automated regression & security tests |
| `custom.template.nix` | Template for per-machine `/etc/nixos/custom.nix` overrides |

---

## Security & Threat Model

- **Hardened defaults:** Pinned flake inputs, firewall on by default, SSH and RDP off by default (no SSH daemon at all on Desktop), isolated service accounts with systemd sandboxing, and Tor enforcement across Bitcoin services.
- **Automated CVE floors:** Build-time NixOS assertions verify security-critical package floors (such as PHP and Matrix Synapse's Pillow version) so regressions fail CI instead of shipping silently.
- **Self-custody hygiene:** Never share seed words with anyone. Use a dedicated hardware signing device for meaningful balances and test offline recovery early.

Read [`SECURITY.md`](SECURITY.md) for our complete threat model, LAN HTTP and unprivileged Hub / helper architecture notes, and private vulnerability reporting instructions.

---

## Acknowledgements

SovranOS stands on the shoulders of the free and open-source community:

- **[NixOS](https://nixos.org) & Nixpkgs** for the declarative, reproducible operating system foundation.
- **[Emmanuel Rosa (`btc-clients-nix`)](https://github.com/emmanuelrosa/btc-clients-nix)** for packaging Sparrow Wallet, Bisq, and Bisq 2.
- **[nix-bitcoin](https://github.com/fort-nix/nix-bitcoin)** (adapted from [`360e30f`](https://github.com/fort-nix/nix-bitcoin/commit/360e30fee5ba32f9fecc89bc35628195d9d2dbbe); MIT notice in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)).
- The upstream maintainers behind Bitcoin Core, Electrs, LND, RTL, BTCPay Server, Tor, GNOME, Caddy, Matrix Synapse, Element, LiveKit, Nextcloud, Vaultwarden, WordPress, and every package in the stack.

---

## License & Contributing

Licensed under the **[GNU Affero General Public License v3.0](LICENSE)** (without warranty). See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for upstream component notices.

Contributions, bug reports, and hardware test reports are warmly welcomed!
- Browse open [`good first issue`](https://github.com/sovransystems/SovranOS/labels/good%20first%20issue) tickets
- Join **[GitHub Discussions](https://github.com/sovransystems/SovranOS/discussions)**
- Read [`CONTRIBUTING.md`](CONTRIBUTING.md) before opening a pull request
