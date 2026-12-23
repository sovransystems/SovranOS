# Hardware, Storage & VM Guide

SovranOS targets standard **`x86_64` (64-bit Intel or AMD)** hardware with UEFI firmware. ARM devices (e.g., Raspberry Pi) are not supported.

---

## Requirements by Version

| Version (`Installer Role`) | CPU (`x86_64`) | RAM | Storage | Network |
| :--- | :--- | :--- | :--- | :--- |
| **Desktop Only** (`Desktop`) | Intel/AMD (2018+) | 16 GB | 256 GB+ SSD | Any home connection |
| **Bitcoin Full Stack** (`Node`) | Modern 4+ core | 16 GB+ | **256 GB+ OS + ≥2 TB data NVMe** *(recommended)*; single ≥2 TB NVMe works | Unmetered Ethernet (200↓ / 50↑ Mbps) |
| **Full Home System** (`Server + Desktop`) | Modern 6+ core | 32 GB | **256 GB+ OS + ≥2 TB data NVMe** *(required)* | Unmetered Ethernet + ports 80/443 (non-CGNAT) + private domain |

### Storage Layouts (Why Two Drives Is Recommended)

| Layout | Disks | Bitcoin Data Path | Automatic OS Snapshots (`rsnapshot`) | Electrs & Mempool |
| :--- | :--- | :--- | :---: | :---: |
| **Two-drive full** *(recommended)* | ≥256 GB OS + ≥2 TB data | `/run/media/Second_Drive/BTCEcoandBackup/...` | **Yes (5 hourly + 5 daily)** | Yes |
| **Single-drive full** (`Node` only) | One ≥2 TB NVMe | `/var/lib/bitcoind`, `/var/lib/electrs` | USB backup only | Yes |
| **Single-drive pruned** *(VM only)* | One ≥256 GB (<2 TB) | `/var/lib/bitcoind` (`prune=10000`) | No | No |

- **Why two drives wins:** Isolates 24/7 `bitcoind`/`electrs`/`lnd` disk wear from the OS drive, preserves your synced timechain across OS reinstalls, and automatically saves **5 hourly + 5 daily `rsnapshot` backups** of `/home`, `/var/lib`, `/etc/nixos`, and `/etc/nix-bitcoin-secrets` onto the second drive.
- **Why pruned mode is VM-only:** Pruning drops older blocks, disabling Electrs, Mempool, Sparrow Auto-Link, and historical rescans. Bare-metal installs require full archival (`≥2 TB`); the GUI offers pruned mode only inside VMs behind an explicit warning.

---

## Recommended Mini-PC: GMKtec NucBox M6 Ultra

Compact, quiet, and has **2× M.2 2280 PCIe 4.0 SSD slots** — ideal for **Bitcoin Full Stack** or **Full Home System**:

- **Specs:** AMD Ryzen 5 7640HS (6C/12T), 32 GB DDR5 RAM, 1 TB main NVMe (Slot 1), dual 2.5GbE LAN + Wi-Fi 6E.
- **Add before starting:** Place a **2 TB (or larger) M.2 2280 NVMe SSD** in its open second slot.
- **Verified firmware keys:** Tap **`ESC`** after power-on for BIOS Setup → disable **Secure Boot** → **`F10`** + `Enter` to save. Tap **`F7`** for temporary Boot Menu → select USB.
- **General bare-metal tips:** Use UEFI + AHCI/NVMe (disable Intel RST/RAID), turn Secure Boot off (`ESC`/`F2`/`Delete` BIOS; `F7`/`F12` boot menu), and plug in wired Ethernet during initial sync.

| Verified Hardware | Role | RAM / Storage | Firmware Notes | Approx. Full IBD |
| :--- | :--- | :--- | :--- | :--- |
| **GMKtec NucBox M6 Ultra** (Ryzen 5 7640HS) | Full Home System / Node | 32 GB / 1 TB OS + 2 TB+ M.2 NVMe | UEFI, Secure Boot off (`ESC` / `F7`) | ~8–16 h *(+3–6 h Electrs)* |
| Standard `x86_64` Laptop / Desktop (2018+) | Desktop Only | 16 GB / 256 GB+ SSD | UEFI, Secure Boot off (`F2`/`Del` / `F12`) | N/A |

*Tested another machine? Open a PR adding a row above or post in [GitHub Discussions](https://github.com/sovransystems/SovranOS/discussions).*

---

## Headless CLI & Storage Options

Defaults stay `singleDrive = false`, `pruneMiB = null` (`/etc/nixos/role-state.nix`):

```bash
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --data-disk /dev/nvme1n1 --role node # Two-drive (recommended)
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --role node                          # Single-drive full (>=2 TB)
sudo sovran-install-headless.sh --disk /dev/vda --role node --prune                      # VM testing pruned (>=256 GB)
```

---

## Hypervisors, VM Testing & Approx. IBD Times

> **Never store real funds on a trial VM.**

| Hypervisor | Recommended Profile | Virtual Disks |
| :--- | :--- | :--- |
| **Proxmox VE** | `q35`, **OVMF (UEFI)** *(Secure Boot / Pre-Enroll Keys off)*, CPU `host` (4–8 vCPUs), 8–32 GB RAM, `VirtIO` NIC (`vmbr0`) & GPU | `VirtIO SCSI`: `256G` + `2100G` thin *(or single `300G` VM pruned)* |
| **QEMU / KVM** | `-enable-kvm -cpu host -smp 4 -m 8192`, `virtio` disk + `virtio-net-pci` (forward `8937` for Hub) | `qcow2`: `300G` (VM pruned) or `256G` + `2100G` (full) |
| **VirtualBox** | `Other Linux (64-bit)`, **EFI on**, 4+ vCPUs, 8 GB+ RAM, `VMSVGA`, Bridged or NAT (`8937`) | VDI: `300G` (VM pruned) or `256G` + `2.1 TB` (full) |

```bash
qemu-img create -f qcow2 /tmp/sovran-os.qcow2 300G
qemu-system-x86_64 -enable-kvm -m 8192 -smp 4 -cpu host \
  -cdrom Sovran_SystemsOS-*.iso -drive file=/tmp/sovran-os.qcow2,format=qcow2,if=virtio \
  -netdev user,id=net0,hostfwd=tcp::8937-:8937 -device virtio-net-pci,netdev=net0
```

**Approx. IBD times:** Modern NVMe mini-PC (200+ Mbps): ~8–16 h (+3–6 h Electrs) · Older SATA/laptop (100+ Mbps): ~18–36 h (+8–16 h Electrs) · KVM VM pruned (`prune=10000`): ~6–14 h (Electrs disabled).
