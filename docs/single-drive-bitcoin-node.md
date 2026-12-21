# Bitcoin Node Storage & VM Testing

SovranOS recommends a **two-drive setup** (`256 GB+ OS NVMe + ≥2 TB data NVMe`) for production nodes and servers, and also supports **single-drive** installs for **Node Only**.

## Storage Layouts

| Layout | Disks | Data Paths | Redundant OS Snapshots | Electrs & Mempool |
| :--- | :--- | :--- | :---: | :---: |
| **Two-drive full** *(recommended)* | ≥256 GB OS + ≥2 TB data | `/run/media/Second_Drive/BTCEcoandBackup/...` | **Yes (5 hourly + 5 daily)** | Yes |
| **Single-drive full** | One ≥2 TB drive | `/var/lib/bitcoind`, `/var/lib/electrs` | USB backup only | Yes |
| **Single-drive pruned** *(VM only)* | One ≥256 GB (<2 TB) drive | `/var/lib/bitcoind` (`prune=10000`) | No | No |

### Why two drives is recommended (key SovranOS advantage)
- **Automatic redundant OS-drive backups:** `rsnapshot` automatically backs up `/home`, `/var/lib`, `/etc/nixos`, and `/etc/nix-bitcoin-secrets` to `/run/media/Second_Drive/BTCEcoandBackup/NixOS_Snapshot_Backup` (**5 hourly + 5 daily snapshots**). If your main OS drive fails, your system state and synced timechain survive on the second drive (add manual USB backups in SovranOS Hub for off-machine redundancy).
- **Drive wear & I/O isolation:** `bitcoind`, `electrs`, and `lnd` write 24/7; a dedicated data NVMe keeps that write load off your OS drive.
- **Instant OS reinstalls:** Wiping or reinstalling the OS drive preserves your synced Bitcoin timechain & Electrs index — the installer detects and mounts the second drive as-is.

### Why pruned mode is VM-only
Pruned nodes still verify consensus from Genesis, but drop older block files — disabling **Electrs, Mempool, Sparrow Auto-Link, and historical wallet/LND rescans**. The GUI installer enforces `≥2 TB` (full archival) on bare metal and restricts pruned mode to VMs behind an explicit warning.

---

## Options & Headless CLI

Defaults stay `singleDrive = false`, `pruneMiB = null` (two-drive compatible). The installer writes these to `/etc/nixos/role-state.nix`:

```nix
sovran_systemsOS.bitcoin.singleDrive = true; # /var/lib/bitcoind & /var/lib/electrs
# sovran_systemsOS.bitcoin.pruneMiB = 10000; # VM testing only (>= 550 MiB; disables Electrs/Mempool)
```

```bash
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --data-disk /dev/nvme1n1 --role node # Two-drive (recommended)
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --role node                          # Single-drive full (>=2 TB)
sudo sovran-install-headless.sh --disk /dev/vda --role node --prune                      # VM testing pruned (>=256 GB)
```

---

## Quick QEMU/KVM Test

```bash
nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
qemu-img create -f qcow2 /tmp/sovran-node.qcow2 300G   # 300G = VM pruned, 2100G = full

qemu-system-x86_64 -enable-kvm -m 8192 -smp 4 -cpu host \
  -cdrom result/iso/*.iso \
  -drive file=/tmp/sovran-node.qcow2,format=qcow2,if=virtio \
  -netdev user,id=net0,hostfwd=tcp::8937-:8937 \
  -device virtio-net-pci,netdev=net0
```

Verify inside the booted VM:
```bash
cat /etc/nixos/role-state.nix
systemctl show -p Requires,After bitcoind.service           # no Second_Drive mount dep
grep -E '^(prune|txindex)=' /var/lib/bitcoind/bitcoin.conf
systemctl show -p Environment sovran-hub-helper.service     # SOVRAN_BITCOIN_DATADIR=/var/lib/bitcoind
```
