# GitHub Hygiene, Org Migration & First Contributor Issues Checklist

Use this checklist to turn GitHub into a clean, high-trust front door for `Sovran_SystemsOS` while keeping Gitea (`git.sovransystems.com`) as your sovereign mirror.

---

## Part A — 30-Minute GitHub Setup Checklist

1. **Create a GitHub Organization (recommended):**
   - Create `github.com/sovransystems` (or `sovran-systems`).
   - Transfer `Sovran_SystemsOS` (consider renaming to `SovranOS` if you rebrand) and `Sovran_Bitcoin` into the org. GitHub automatically redirects all old `naturallaw777/...` links and git remotes forever.
2. **Fix Repo Description & Framing:**
   - Change description from `(Dev Repo) Official Repository of Sovran_SystemsOS` →
     `Docker-free, reproducible Bitcoin & self-hosting OS built on NixOS — atomic upgrades & instant rollbacks.`
   - Add GitHub Topics: `bitcoin`, `lightning-network`, `nixos`, `nixos-flake`, `self-hosted`, `privacy`, `homelab`, `nostr`.
3. **Unify the Branch Story:**
   - Make GitHub the primary collaboration and release-discovery hub (`main` + tagged `vX.Y.Z` GitHub Releases with `.sha256` and `.sha256.asc` attached).
   - Keep Gitea (`git.sovransystems.com`) as an **automatic sovereign mirror** (`git push --mirror` or Gitea pull mirror) so you preserve censorship resistance without confusing newcomers about where the "real" code lives.
4. **Enable Community Features in GitHub Settings:**
   - Turn on **GitHub Discussions** (categories: *Q&A / Setup Help*, *Hardware & Mini-PC Builds*, *Show & Tell*, *Ideas / App Requests*).
   - Turn on **Private Vulnerability Reporting** under *Settings → Code security and analysis*.
   - Enable **Branch Protection** on `main`: require the `CI` workflow checks (`Python & Security Tests`, `Hub Frontend JS Tests`, `Shell Script Syntax & Lint`, `NixOS Flake & Role Evaluation`) to pass before merging.
5. **Add CI Status Badge to top of `README.md`:** *(already included in the updated `README.md`)*
   ```markdown
   [![CI](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sovransystems/SovranOS/actions/workflows/ci.yml)
   ```

---

## Part B — 6 Ready-to-Post `good first issue` Tickets

Copy and paste these into GitHub Issues (labeled `good first issue` + `help wanted`) so prospective NixOS and Bitcoin contributors immediately see concrete, welcoming ways to participate.

---

### Issue 1: Support single-drive installation for Bitcoin Node mode
- **Labels:** `enhancement`, `help wanted`
- **Body:**
  Currently, Bitcoin Node mode requires two separate drives (`500 GB NVMe OS + 2 TB NVMe timechain`). Many DIY node runners use affordable single-NVMe mini-PCs (e.g., Intel N100 boxes with one 2 TB SSD), spare laptops, or single-disk VMs.
  **Goal:** Allow the installer (`iso/`) and `modules/sovran-bitcoin-integration.nix` to run Node mode on a single >=2 TB drive (or a pruned node on >=256 GB for testing), while keeping the two-drive layout as an optional layout when two drives are present.

---

### Issue 2: Modularize `app/sovran_systemsos_web/server.py` into FastAPI routers
- **Labels:** `refactor`, `good first issue`, `help wanted`
- **Body:**
  `app/sovran_systemsos_web/server.py` has grown to ~255 KB in a single file, making security auditing and contributions harder than necessary.
  **Goal:** Extract cohesive endpoint groups (e.g., updates, backups, Bitcoin/Lightning status, system health) into dedicated FastAPI `APIRouter` modules under `app/sovran_systemsos_web/routers/` with zero behavior changes and full `pytest tests/` coverage.

---

### Issue 3: Add local LAN HTTPS for The Sovran Hub (per-machine Root CA)
- **Labels:** `security`, `enhancement`, `help wanted`
- **Body:**
  Currently, The Sovran Hub is served over unencrypted HTTP on LAN port `8937`.
  **Goal:** Front the Hub with Caddy using a per-machine locally generated Root CA (with a downloadable Root CA certificate + setup instructions in the Hub UI) so LAN login credentials and API requests are encrypted end-to-end.

---

### Issue 4: De-privilege the Sovran Hub web process (run non-root with narrow privileged helper)
- **Labels:** `security`, `enhancement`, `help wanted`
- **Body:**
  The Sovran Hub FastAPI process currently runs as `root` so it can write `/etc/nixos/custom.nix` and trigger `nixos-rebuild`.
  **Goal:** Run the web server under an unprivileged systemd user (`sovran-hub`) with systemd sandboxing, delegating only strictly allowlisted privileged operations to a small, audited helper daemon or polkit/sudo policy.

---

### Issue 5: Add zero-config private remote access (Tailscale / WireGuard) without router port forwarding
- **Labels:** `enhancement`, `help wanted`
- **Body:**
  Many home users are behind ISP CGNAT or prefer not to expose ports 80/443 and their home IP via Dynamic DNS.
  **Goal:** Add an optional Hub-managed private remote access module (Tailscale/Headscale or WireGuard) so operators can privately reach The Hub, Nextcloud, Vaultwarden, and Bitcoin services from anywhere with zero open router ports.

---

### Issue 6: Document verified community hardware builds (mini-PCs, laptops, Proxmox VMs)
- **Labels:** `documentation`, `good first issue`
- **Body:**
  Help newcomers pick reliable hardware! Add a `docs/HARDWARE.md` table listing tested x86_64 mini-PCs, spare laptops, and hypervisor profiles (Proxmox, QEMU/KVM, VirtualBox) along with BIOS/UEFI notes and approximate sync times.
