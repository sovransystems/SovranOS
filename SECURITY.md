# Security Policy

## Supported versions

| Release | Supported |
|---|:---:|
| Latest stable release | Yes |
| `main` / `staging-dev` | Development only |
| Older than `1.0.0` | No |

Install the newest stable point release to receive security fixes.

## Report a vulnerability

**Do not open a public issue or pull request.** Report privately through:

- [GitHub Private Vulnerability Reporting](https://github.com/sovransystems/SovranOS/security/advisories/new)
- Email: [support@sovransystems.com](mailto:support@sovransystems.com)

Include the affected version, impact, reproduction steps, and a minimal proof of
concept. Never send wallet recovery words, private keys, or live credentials.

We aim to acknowledge reports within two business days. Please allow reasonable
time for a fix and coordinated disclosure.

## Security model

### Local-first operation

SovranOS Hub and core data run on operator-owned hardware. SovranOS Hub is for a
trusted local network and must not be port-forwarded to the internet. It uses
HTTP, so authentication does not encrypt local network traffic.

SovranOS Hub is served on port 8937 and is not fronted by Caddy. Server + Desktop
and Bitcoin Node Only open that port in the firewall, so local devices reach
SovranOS Hub at `http://sovransystemsos.local:8937`. On Desktop Only, SovranOS Hub
is not published at all: reachable only from the machine itself, on localhost,
and the role opens no TCP port in the firewall by default (UDP 5353 for mDNS
only). `sovran_systemsOS.hub.directPort = true` in `custom.nix` opens port 8937
if you want to reach a Desktop Only SovranOS Hub from another device.

SovranOS Hub checks every client before showing a login page. It answers only
loopback, private, VPN and link-local addresses and turns everyone else away.
The check goes by the address a connection comes from, so it is a second lock
and not a reason to forward port 8937: don't. Addresses outside the local ranges
go in `sovran_systemsOS.hub.extraLanNetworks` in `custom.nix`;
`sovran_systemsOS.hub.lanOnly = false` turns the check off.

The HTTP-facing SovranOS Hub process (`sovran-hub-web.service`) runs as an
unprivileged `sovran-hub` system user with systemd sandboxing
(`NoNewPrivileges`, empty `CapabilityBoundingSet`, `ProtectSystem=strict`,
`ProtectHome=true`). Only strictly allowlisted privileged operations (such as
updating `custom.nix`, restarting allowlisted services, verifying/changing the
`free` login password, or triggering update/rebuild/backup oneshots) are
delegated to a minimal root helper (`sovran-hub-helper.service`) over a
`SO_PEERCRED`-authenticated Unix domain socket (`/run/sovran-hub-helper/helper.sock`,
mode `0660`, group `sovran-hub`).

### Public services and your home IP address

"Home IP address", here and throughout this project's documentation, means the
public IP address your internet provider assigns to your router — a number such
as `203.0.113.42`, and nothing more. It is the number that lets traffic reach
your connection. Only the provider can link that number to a customer account,
and it does not publish that link.

Publishing public services on Server + Desktop points a DDNS record at your
home connection's public IP address, which anyone can look up, and lists your
service hostnames in Certificate Transparency logs. Desktop publishes nothing.
Node publishes nothing unless *Put BTCPay Server Online* or *Lightning Wallet
Connections* is on. See
[Server + Desktop and your home IP address](README.md#server--desktop-and-your-home-ip-address)
for what this means and the alternatives.

### Bitcoin stack

Bitcoin and Lightning modules live in the standalone
[Sovran_Bitcoin](https://github.com/sovransystems/Sovran_Bitcoin) repository,
consumed as a flake input and bridged by
`modules/sovran-bitcoin-integration.nix`. The `nix-bitcoin.*` namespace and
`/etc/nix-bitcoin-secrets` path remain only for upgrade compatibility.

### Supply chain and integrity

`flake.lock` pins flake inputs, and fetched source archives use fixed hashes.
Builds still depend on pinned Nixpkgs and other inputs, upstream source
archives, and any configured binary cache.

Official release checksums (`.iso.sha256`) are GPG-signed with the published
release signing key in [`KEYS.asc`](KEYS.asc) (Ed25519 fingerprint
`B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619`, also published on
`keys.openpgp.org`). See [`README.md`](README.md#install-sovranos) for
verification commands.

SovranOS Hub's integrity check verifies Nix store contents against a build from
local `/etc/nixos`. It does not authenticate the release publisher or protect
against an attacker who already controls root.

### Access and service isolation

- Firewall enabled by default
- SSH Remote Access and remote desktop disabled by default
- Separate service users and systemd sandboxing where supported
- Administrative service ports bound to loopback where practical
- Tor enforced for supported Bitcoin traffic and onion services
- Public web services exposed only when enabled by the operator (this makes
  your connection's public IP number visible in public DNS)

SSH Remote Access is the only supported administrative port that faces the
network, and it is off by default. Enabling it listens on all interfaces and
opens TCP port 22; SovranOS Hub then asks you to forward port 22, which puts SSH
on the public internet. Key authentication only. Turn it off when you are done.

Desktop Only ships **no SSH at all**: no `sshd` daemon (not even loopback),
no factory SSH key or passphrase, no SSH Passphrase credential, no SovranOS Hub
SSH Remote Access feature, and remote deploy mode is rejected on that role.
SovranOS Hub hides the toggle, rejects toggle requests, and strips any stale
`features.sshd` override from `custom.nix` at startup. Server + Desktop and
Bitcoin Node keep a loopback-only sshd for local administration plus the
optional SSH Remote Access feature.

If an operator wants SSH on Desktop Only later, they must add the stock NixOS
module to `/etc/nixos/custom.nix` and rebuild, for example
`services.openssh = { enable = true; settings.PasswordAuthentication = false; };`
(see the commented example in `custom.template.nix`). The remote installer's
`--deploy-key` / `--headscale-*` options are unavailable with `--role desktop`.

Tor reduces network exposure for configured Bitcoin services. It is not a
guarantee against every IP leak, application bug, or traffic-analysis attack.

### Mullvad VPN (Desktop Only)

The Mullvad VPN client — daemon and app — is installed on the Desktop Role and
on no other role: Server + Desktop and Bitcoin Node keep the one network
configuration their services need. `modules/mullvad.nix` is a role gate around
the stock NixOS service, with nothing configured by this system on top of it.

Two behaviours are the app's own, and worth knowing before you connect:

- While the tunnel is up, Mullvad's kill switch blocks everything outside it,
  the local network included, so Remote Desktop and other local devices stop
  answering until you switch local network sharing on in the app.
- Name resolution follows the tunnel for as long as the client is enabled: the
  NixOS service turns on systemd-resolved and points NetworkManager at it.

Neither is set or restricted here; both are visible and changeable in the app.
The firewall rules, SovranOS Hub's exposure checks, the Bitcoin stack and Tor
are untouched by this module.

### Restricted support access

Tech Support runs over SSH, and SovranOS Hub refuses to start a session until
SSH Remote Access is enabled (see above). Support uses a per-session SSH key on
the non-root `sovran-support` account.

Tech Support does not exist on Desktop Only: no tile, no window, no support
endpoints and no `sovran-support` account. It is available on Server + Desktop
and Bitcoin Node only.

Sessions expire after 24 hours and have a small allowlist of `sudo` commands.
Wallet paths receive deny ACLs unless the operator explicitly removes them.
Disabling support removes the key and reapplies the ACLs but leaves SSH
enabled.

Support events are written to `/var/log/sovran-support-audit.log`. This is a
local audit log, not a cryptographically tamper-evident record.

## Out of scope

SovranOS cannot protect against:

- Compromised root or administrator credentials
- Stolen recovery words, private keys, or backups
- Malicious or compromised hardware, firmware, or build infrastructure
- Services the operator deliberately exposes or weakens
- Physical access without appropriate disk and firmware protections

## Operator basics

- Verify downloads and stop if the checksum does not match.
- Apply stable security updates promptly.
- Use unique passwords and keep SSH/RDP off when not needed.
- Prefer a well-reviewed hardware signer for meaningful Bitcoin balances.
- Keep tested, offline backups in separate secure locations.
- Never share recovery words or private keys with support.
- Disable support access when the session ends and review the audit log.

No software can provide absolute security. Review your configuration and threat
model before storing important funds or data.
