# Bitcoin Node Storage & VM Testing

SovranOS supports **two-drive** (recommended) and **single-drive** installations for **Node Only**.

## Storage Layouts

| Layout | Disks | Data Paths | Electrs & Mempool | Best For |
| :--- | :--- | :--- | :---: | :--- |
| **Two-drive full** *(recommended)* | ≥256 GB OS + ≥2 TB data | `/run/media/Second_Drive/BTCEcoandBackup/...` | Yes | Production Node & Server + Desktop |
| **Single-drive full** | One ≥2 TB drive | `/var/lib/bitcoind`, `/var/lib/electrs` | Yes | Single-NVMe mini-PCs (full sovereignty) |
| **Single-drive pruned** *(VM only)* | One ≥256 GB (<2 TB) drive | `/var/lib/bitcoind` (`prune=10000`) | No | VM testing only |

### Why two drives is recommended
- **I/O & wear isolation:** `bitcoind`, `electrs`, and `lnd` write continuously 24/7; a dedicated data drive keeps that wear and I/O load off your OS drive.
- **Survives OS reinstalls:** Wiping or upgrading the OS drive preserves your synced timechain and Electrs index on the second drive (the installer detects and mounts it as-is).
- **Local snapshot room:** The second drive also holds `NixOS_Snapshot_Backup` alongside external USB backups (`sovran-hub-backup.sh` excludes the blockchain and Electrs index in both layouts).

### Why pruned mode is VM-only
Pruned nodes still verify consensus from Genesis, but drop older block files — which **disables Electrs, Mempool, Sparrow Auto-Link, and historical wallet/LND rescans** (risking fallback to third-party servers). The GUI installer therefore requires `≥2 TB` (full archival) on bare metal and only offers pruned mode inside a detected VM behind an explicit warning.

---

## Configuration & Headless CLI

The installer writes these options to `/etc/nixos/role-state.nix` (defaults stay `singleDrive = false`, `pruneMiB = null` for two-drive compatibility):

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

## Testing in QEMU/KVM

```bash
# Build ISO & create a thin-provisioned virtual disk (2100G = full, 300G = VM pruned)
nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
qemu-img create -f qcow2 /tmp/sovran-node.qcow2 300G

# Boot with Hub forwarded to http://localhost:8937
qemu-system-x86_64 -enable-kvm -m 8192 -smp 4 -cpu host \
  -cdrom result/iso/*.iso \
  -drive file=/tmp/sovran-node.qcow2,format=qcow2,if=virtio \
  -netdev user,id=net0,hostfwd=tcp::8937-:8937 \
  -device virtio-net-pci,netdev=net0
```

Post-install checks inside the VM:
```bash
cat /etc/nixos/role-state.nix
systemctl show -p Requires,After bitcoind.service           # no Second_Drive mount dep
grep -E '^(prune|txindex)=' /var/lib/bitcoind/bitcoin.conf  # prune=0/txindex=1 (full) or prune=10000 (pruned)
systemctl show -p Environment sovran-hub-helper.service     # SOVRAN_BITCOIN_DATADIR=/var/lib/bitcoind
```
