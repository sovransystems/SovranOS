# Security Policy

## Supported versions

| Release | Supported |
|---|:---:|
| Latest stable release | Yes |
| `main` / `staging-dev` | Development only |
| Older than `1.0.0` | No |

## Report a vulnerability

**Do not open a public issue or pull request.** Report privately via [GitHub Private Vulnerability Reporting](https://github.com/sovransystems/SovranOS/security/advisories/new) or [support@sovransystems.com](mailto:support@sovransystems.com) (never include seed words, private keys, or live credentials). Target acknowledgement: 2 business days.

## Security model

### Local-first SovranOS Hub

SovranOS Hub is for a trusted local network and must not be port-forwarded to the internet. It listens directly on port 8937 (not fronted by Caddy) over HTTP, so local traffic is not TLS-encrypted.

- **Node & Server + Desktop:** Opens port 8937 for LAN access at `http://sovransystemsos.local:8937`.
- **Desktop Only:** Reached on localhost only; opens no TCP port in the firewall by default (UDP 5353 for mDNS only). Set `sovran_systemsOS.hub.directPort = true` in `custom.nix` to open port 8937.
- **Client address check:** Hub answers only loopback, private, VPN, and link-local addresses (`sovran_systemsOS.hub.extraLanNetworks` to extend; `sovran_systemsOS.hub.lanOnly = false` to disable).
- **Least privilege:** `sovran-hub-web.service` runs as unprivileged user `sovran-hub` (`NoNewPrivileges`, empty `CapabilityBoundingSet`, `ProtectSystem=strict`, `ProtectHome=true`). Only allowlisted privileged actions are delegated to `sovran-hub-helper.service` over a `SO_PEERCRED`-authenticated Unix socket (`/run/sovran-hub-helper/helper.sock`, mode `0660`, group `sovran-hub`).

### Public services and your home IP address

"Home IP address" means the public IP address your ISP assigns to your router (e.g., `203.0.113.42`). Server + Desktop (and optional public BTCPay/NWC on Node) points DDNS at that address and logs hostnames in Certificate Transparency logs. Desktop publishes nothing. See [Server + Desktop and your home IP address](README.md#server--desktop-and-your-home-ip-address).

### Bitcoin stack & supply chain

- Bitcoin/Lightning modules live in [`Sovran_Bitcoin`](https://github.com/sovransystems/Sovran_Bitcoin) (`modules/sovran-bitcoin-integration.nix`); `nix-bitcoin.*` and `/etc/nix-bitcoin-secrets` remain for upgrade compatibility.
- `flake.lock` pins all inputs; official `.iso.sha256` files are GPG-signed with [`KEYS.asc`](KEYS.asc) (`B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619`).
- Hub's integrity check compares the Nix store against local `/etc/nixos`; it does not defend against an attacker who already has root.

### SSH & service isolation

- Firewall on by default; SSH Remote Access and RDP off by default; Tor enforced for Bitcoin services; administrative backends bound to loopback.
- Enabling SSH Remote Access listens on TCP 22 (key auth only) and should be turned off when done.
- **Desktop Only ships no SSH at all:** no `sshd` daemon (not even loopback), no factory SSH key/passphrase, no Hub SSH toggle, and remote deploy (`--deploy-key` / `--headscale-*`) is rejected. To add SSH on Desktop later, configure `services.openssh` in `/etc/nixos/custom.nix` (see `custom.template.nix`).
- **Mullvad VPN (Desktop Only):** Installed stock via `modules/mullvad.nix`; its kill switch blocks LAN traffic until local network sharing is enabled in the app.

### Restricted support access

Tech Support runs over SSH via a per-session key on the non-root `sovran-support` account (24-hour expiry, ending a session also disconnects support, narrow `sudo` allowlist, wallet deny ACLs, logged to `/var/log/sovran-support-audit.log`). **Tech Support does not exist on Desktop Only** — no tile, no endpoints, and no `sovran-support` account.

## Out of scope & operator basics

SovranOS cannot protect against compromised root credentials, stolen recovery words/backups, compromised hardware/firmware, or deliberately exposed services. Always verify signed checksums, apply updates promptly, use a hardware signer for meaningful balances, and test offline backups.
