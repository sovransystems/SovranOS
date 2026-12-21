# Single-Drive Bitcoin Node & VM Testing Guide

SovranOS supports running a **Bitcoin Node** (`Node Only` role) on a single internal drive while keeping the classic two-drive layout (`/run/media/Second_Drive`) as an optional choice whenever two drives are detected.

---

## Supported Storage Layouts

| Layout | Disks | Data Paths | Electrs & Mempool | Historical Wallet / LND Rescans | Intended Use |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **Two-drive full archival** *(default)* | ≥256 GB OS + ≥2 TB data | `/run/media/Second_Drive/BTCEcoandBackup/{Bitcoin_Node,Electrs_Data}` | Full | Full | Dedicated two-drive hardware & Server + Desktop |
| **Single-drive full archival** | One **≥2 TB** drive | `/var/lib/bitcoind`, `/var/lib/electrs` | Full | Full | Single-NVMe mini-PCs & Node appliances (**100% full sovereignty**) |
| **Single-drive pruned** *(VM testing only)* | One **≥256 GB** (<2 TB) drive | `/var/lib/bitcoind` (`prune=10000`) | Disabled | Limited to prune window | **VM testing & development only** |

> **USB Backups:** In both two-drive and single-drive modes, SovranOS Hub's manual USB backup (`sovran-hub-backup.sh`) automatically excludes the Bitcoin blockchain and Electrs index (`/run/media/Second_Drive`, `/var/lib/bitcoind`, and `/var/lib/electrs`) so backup sticks only store secrets, configs, and wallet/service state.

---

## Why Pruned Nodes Are Restricted to VMs

A pruned Bitcoin Core node still validates every block from Genesis (2009) and keeps the full current UTXO set, so consensus verification remains trustless. However, pruning carries real **sovereignty consequences** in a full node appliance:

1. **No Electrs → No private hardware wallet lookups.** `electrs` requires unpruned historical block files (`bitcoind.prune == 0`). Without Electrs, Sparrow Wallet cannot query your own Electrum server for historical addresses, risking users falling back to public Electrum servers that leak xpubs and addresses.
2. **No Mempool Explorer.** Mempool depends on Electrs and is automatically disabled when `pruneMiB` is set.
3. **No historical rescans.** At `prune=10000` (~10 GB ≈ 2–3 weeks of blocks), restoring an older Bitcoin seed, rescanning a watch-only hardware wallet, or recovering an older LND wallet/channel backup fails past the prune horizon.
4. **Limited peer reciprocity.** A pruned node advertises `NODE_NETWORK_LIMITED` (~288 blocks) rather than serving historical blocks to help new sovereign nodes sync.

For these reasons, the SovranOS GUI installer **always enforces full archival nodes (`≥2 TB`) on bare metal**, and only offers pruned mode (`≥256 GB`, `<2 TB`) when running inside a detected virtual machine — behind an explicit sovereignty warning confirmation dialog.

---

## NixOS Configuration Options

The installer writes these options automatically to `/etc/nixos/role-state.nix`. You can also inspect or override them in `/etc/nixos/custom.nix`:

```nix
# Single-drive full archival Bitcoin Node (OS disk >= 2 TB)
sovran_systemsOS.bitcoin.singleDrive = true;

# Optional: VM-testing pruned node (minimum 550 MiB; automatically disables
# txindex, Electrs, Mempool, and Sparrow Auto-Link)
# sovran_systemsOS.bitcoin.pruneMiB = 10000;
```

- Default values are `singleDrive = false` and `pruneMiB = null`, preserving 100% backward compatibility with existing two-drive installations.
- `SOVRAN_BITCOIN_DATADIR` is wired automatically into both `sovran-hub-web.service` and `sovran-hub-helper.service` so SovranOS Hub's Bitcoin sync indicator works identically in single-drive and two-drive layouts.

---

## Headless Installer CLI (`iso/sovran-install-headless.sh`)

```bash
# Single-drive full archival Node (>= 2 TB disk)
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --role node

# Classic two-drive full archival Node
sudo sovran-install-headless.sh --disk /dev/nvme0n1 --data-disk /dev/nvme1n1 --role node

# Single-drive pruned Node for VM testing (>= 256 GB disk; reduced sovereignty)
sudo sovran-install-headless.sh --disk /dev/vda --role node --prune

# Custom prune target in MiB (>= 550)
sudo sovran-install-headless.sh --disk /dev/vda --role node --prune-mib 5000
```

---

## How to Test Locally (QEMU/KVM + NixOS Eval)

### 1. Fast Nix evaluation check (no VM required)

Verify all single-drive NixOS options, assertions, and unit dependencies evaluate cleanly:

```bash
# Full single-drive Node
nix eval --impure --raw --expr '
  let
    flake = builtins.getFlake ("path:" + toString ./.);
    eval = flake.inputs.nixpkgs.lib.nixosSystem {
      modules = [
        { nixpkgs.hostPlatform = "x86_64-linux"; }
        flake.nixosModules.SovranOS
        {
          fileSystems."/" = { device = "/dev/disk/by-label/nixos"; fsType = "ext4"; };
          fileSystems."/boot/efi" = { device = "/dev/disk/by-label/EFI"; fsType = "vfat"; };
          sovran_systemsOS.roles = { desktop = false; node = true; server_plus_desktop = false; };
          sovran_systemsOS.bitcoin = { singleDrive = true; pruneMiB = null; };
        }
      ];
    };
  in "${eval.config.services.bitcoind.dataDir} | electrs=${toString eval.config.services.electrs.enable}"
'

# Pruned single-drive Node (10000 MiB)
nix eval --impure --raw --expr '
  let
    flake = builtins.getFlake ("path:" + toString ./.);
    eval = flake.inputs.nixpkgs.lib.nixosSystem {
      modules = [
        { nixpkgs.hostPlatform = "x86_64-linux"; }
        flake.nixosModules.SovranOS
        {
          fileSystems."/" = { device = "/dev/disk/by-label/nixos"; fsType = "ext4"; };
          fileSystems."/boot/efi" = { device = "/dev/disk/by-label/EFI"; fsType = "vfat"; };
          sovran_systemsOS.roles = { desktop = false; node = true; server_plus_desktop = false; };
          sovran_systemsOS.bitcoin = { singleDrive = true; pruneMiB = 10000; };
        }
      ];
    };
  in "${eval.config.services.bitcoind.dataDir} | prune=${toString eval.config.services.bitcoind.prune} | electrs=${toString eval.config.services.electrs.enable} | mempool=${toString eval.config.sovran_systemsOS.features.mempool}"
'
```

### 2. End-to-end QEMU/KVM VM test (real ISO install)

Build the installer ISO from `main`:

```bash
nix build .#nixosConfigurations.sovranos-iso.config.system.build.isoImage
```

Create a **thin-provisioned** qcow2 virtual disk (consumes only actual bytes written on your host):

```bash
# Option A: Test full archival single-drive Node (2.1 TB thin-provisioned)
qemu-img create -f qcow2 /tmp/sovran-node-full.qcow2 2100G

# Option B: Test VM-only pruned single-drive Node (300 GB thin-provisioned)
qemu-img create -f qcow2 /tmp/sovran-node-pruned.qcow2 300G
```

Boot the ISO in QEMU/KVM (or attach the qcow2 + ISO in `virt-manager` / Proxmox with UEFI/OVMF, 8–16 GB RAM, VirtIO disk & NIC):

```bash
qemu-system-x86_64 \
  -enable-kvm -m 8192 -smp 4 -cpu host \
  -cdrom result/iso/*.iso \
  -drive file=/tmp/sovran-node-pruned.qcow2,format=qcow2,if=virtio \
  -netdev user,id=net0,hostfwd=tcp::8937-:8937 \
  -device virtio-net-pci,netdev=net0
```

### 3. Post-install verification checklist (inside the booted Node VM)

```bash
# 1. Confirm role-state.nix recorded singleDrive (and pruneMiB if pruned)
cat /etc/nixos/role-state.nix

# 2. Confirm bitcoind has NO Second_Drive mount dependency and is running
systemctl show -p Requires,After bitcoind.service
systemctl status bitcoind.service lnd.service rtl.service sovran-hub-web.service sovran-hub-helper.service

# 3. Confirm datadir and pruning/txindex in generated bitcoin.conf
grep -E '^(prune|txindex)=' /var/lib/bitcoind/bitcoin.conf

# 4. Confirm Electrs & Mempool match the mode:
#    - Full single-drive (>=2 TB): electrs.service & mempool.service active
#    - Pruned VM (<2 TB): electrs.service & mempool.service disabled/not loaded
systemctl is-active electrs.service mempool.service || true

# 5. Confirm SovranOS Hub reaches bitcoind on /var/lib/bitcoind
systemctl show -p Environment sovran-hub-helper.service
```
