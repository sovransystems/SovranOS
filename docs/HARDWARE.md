# Verified Hardware & VM Guide

SovranOS targets standard **`x86_64` (64-bit Intel or AMD)** hardware with UEFI firmware. ARM devices (such as Raspberry Pi) are not supported.

---

## Requirements by Version

| Version (`Installer Role`) | CPU (`x86_64`) | RAM | Storage | Network |
| :--- | :--- | :--- | :--- | :--- |
| **Desktop Only** (`Desktop`) | Intel/AMD (2018+) | 16 GB | 256 GB+ SSD | Any home connection |
| **Bitcoin Full Stack** (`Node`) | Modern 4+ core Intel/AMD | 16 GB+ | **256 GB+ OS + ≥2 TB data NVMe** *(recommended)*; single ≥2 TB NVMe also works | Unmetered Ethernet (200↓ / 50↑ Mbps) |
| **Full Home System** (`Server + Desktop`) | Modern 6+ core Intel/AMD | 32 GB | **256 GB+ OS + ≥2 TB data NVMe** *(required)* | Unmetered Ethernet + router ports 80/443 (non-CGNAT) + private domain |

### Why two drives is recommended
- **Automatic redundant OS backups:** `rsnapshot` automatically backs up `/home`, `/var/lib`, `/etc/nixos`, and `/etc/nix-bitcoin-secrets` to the second drive (**5 hourly + 5 daily snapshots**).
- **Drive wear isolation:** Keeps 24/7 `bitcoind`, `electrs`, and `lnd` writes off your main OS drive.
- **Preserved timechain across reinstalls:** Reinstalling the OS drive leaves your synced Bitcoin timechain & Electrs index intact on the second drive.

See [`docs/single-drive-bitcoin-node.md`](single-drive-bitcoin-node.md) for single-drive `≥2 TB` Node installs and VM-only pruned testing.

---

## Recommended Mini-PC: GMKtec NucBox M6 Ultra

Tested, compact, quiet, and has **two M.2 2280 PCIe 4.0 SSD slots** — ideal for **Bitcoin Full Stack** or **Full Home System**.

| Component | Spec |
| :--- | :--- |
| **CPU** | AMD Ryzen 5 7640HS (6 cores / 12 threads) |
| **RAM** | 32 GB DDR5 (dual SO-DIMM, upgradable) |
| **Main Drive (Slot 1)** | 1 TB M.2 2280 NVMe (ships pre-installed — OS drive) |
| **Second Drive (Slot 2)** | **Add a 2 TB (or larger) M.2 2280 NVMe SSD** before starting (Bitcoin data + automatic `rsnapshot` OS backups) |
| **Networking** | Dual 2.5GbE Ethernet + Wi-Fi 6E |
| **BIOS / UEFI Setup Key** | Tap **`ESC`** repeatedly after power-on → turn **Secure Boot off** → **`F10`** + `Enter` to save |
| **Temporary Boot Menu Key** | Tap **`F7`** repeatedly after power-on → select your USB drive |
| **Typical Full IBD Time** | ~8–16 hours on wired 200+ Mbps Ethernet (plus ~3–6 hours for Electrs index) |

---

## General Bare-Metal Compatibility & BIOS/UEFI Checklist

Any modern `x86_64` mini-PC, desktop, or laptop meeting the requirements above works well when configured as follows:

- **Firmware:** **UEFI** preferred (BIOS/Legacy GRUB fallback supported).
- **Secure Boot:** **Disable Secure Boot** before booting the SovranOS USB installer.
- **Storage controller:** Use **AHCI / NVMe** (disable Intel RST / RAID mode in BIOS if present).
- **Common firmware keys:** BIOS Setup is usually **`ESC`** (GMKtec), **`F2`**, or **`Delete`**; Boot Menu is usually **`F7`** (GMKtec) or **`F12`** (Dell, Lenovo, HP, Beelink, Minisforum).
- **Two-drive mini-PCs:** Look for models with **2× M.2 2280 NVMe slots** (or 1× M.2 NVMe + 1× 2.5" SATA bay) and 16–32 GB RAM.
- **Wired Ethernet:** Strongly recommended for **Bitcoin Full Stack** and **Full Home System** during Initial Block Download (IBD) and 24/7 operation.

### Verified Bare-Metal Builds

| Hardware | Role Tested | RAM / Storage | Firmware Notes | Approx. Full IBD | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **GMKtec NucBox M6 Ultra** (Ryzen 5 7640HS) | Full Home System / Bitcoin Full Stack | 32 GB / 1 TB OS + 2 TB+ M.2 NVMe | UEFI, Secure Boot off (`ESC` BIOS, `F7` boot menu) | ~8–16 h | Verified |
| Standard `x86_64` Laptop / Desktop (2018+) | Desktop Only | 16 GB / 256 GB+ SSD | UEFI, Secure Boot off (`F2`/`Del` BIOS, `F12` boot menu) | N/A | Verified |

---

## Hypervisor & VM Profiles (Testing & Labs)

> **Security note:** Never store real Bitcoin funds on a trial VM. Pruned mode (`<2 TB`, `≥256 GB`) is restricted to VMs for testing only and disables Electrs, Mempool, Sparrow Auto-Link, and historical wallet rescans.

| Hypervisor | Recommended Settings | Virtual Disks | Notes |
| :--- | :--- | :--- | :--- |
| **Proxmox VE** | Machine `q35`, BIOS **OVMF (UEFI)** *(uncheck Pre-Enroll Keys / Secure Boot off)*, CPU **`host`** (4–8 vCPUs), RAM **8–32 GB**, NIC **VirtIO**, Display **VirtIO-GPU** | `VirtIO SCSI` — `256G` OS + `2100G` thin-provisioned data disk *(or single `300G` for VM pruned test)* | Enable QEMU Guest Agent optional; use bridged `vmbr0` to reach SovranOS Hub on LAN (`:8937`). |
| **QEMU / KVM** | `-enable-kvm -cpu host -smp 4 -m 8192`, OVMF UEFI (or default SeaBIOS), `virtio` disk + `virtio-net-pci` | `qcow2`: `300G` (VM pruned) or `256G` + `2100G` (full two-drive) | Forward Hub with `hostfwd=tcp::8937-:8937` when using user-mode NAT. |
| **VirtualBox** | Type `Linux` / `Other Linux (64-bit)`, Enable **EFI**, 4+ vCPUs, 8 GB+ RAM, Graphics **VMSVGA** (128 MB), Bridged or NAT (forward `8937`) | Dynamically allocated VDI (`300 GB` VM pruned or `256 GB` + `2.1 TB` full) | Slower disk I/O than KVM/Proxmox; best for UI/Desktop testing. |

### Quick QEMU/KVM Test Command

```bash
qemu-img create -f qcow2 /tmp/sovran-os.qcow2 300G

qemu-system-x86_64 -enable-kvm -m 8192 -smp 4 -cpu host \
  -cdrom Sovran_SystemsOS-*.iso \
  -drive file=/tmp/sovran-os.qcow2,format=qcow2,if=virtio \
  -netdev user,id=net0,hostfwd=tcp::8937-:8937 \
  -device virtio-net-pci,netdev=net0
```

---

## Approximate Initial Block Download (IBD) Times

Times vary with ISP throughput, peer availability, and SSD random write speed:

| Hardware Class | Bitcoin Core Full Sync (IBD) | Electrs Index (After IBD) |
| :--- | :--- | :--- |
| Modern NVMe mini-PC (Ryzen 5 / Core i5+, 16–32 GB RAM, wired 200+ Mbps) | ~8–16 hours | ~3–6 hours |
| Older `x86_64` laptop/desktop or SATA SSD (16 GB RAM, 100+ Mbps) | ~18–36 hours | ~8–16 hours |
| VM Pruned Test (`prune=10000`, KVM + NVMe host) | ~6–14 hours *(verifies full chain)* | Disabled (VM pruned) |

---

## Share Your Verified Build

Tested SovranOS on another mini-PC, laptop, desktop, or hypervisor? Open a PR adding a row to the table above (or post in [GitHub Discussions](https://github.com/sovransystems/SovranOS/discussions)) with:

```markdown
| Model (CPU) | Role Tested | RAM / Storage | Firmware Notes (BIOS/Boot keys) | Approx. Full IBD | Status |
```
