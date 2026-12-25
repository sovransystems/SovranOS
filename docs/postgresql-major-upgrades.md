# PostgreSQL Major-Version Upgrades

SovranOS runs one shared PostgreSQL cluster for services such as Matrix Synapse, Nextcloud, and BTCPay Server / NBXplorer. **Upgrades are automatic** — normal users do not need to run `pg_upgrade` manually.

## Normal automatic path

When a SovranOS update bumps `services.postgresql.package` (explicitly pinned to `pkgs.postgresql_18` in `configuration.nix`; keep `system.stateVersion = "22.05"` unchanged), a `preStart` gate in `postgresql.service` handles migration automatically before the new cluster starts:

- Keeps previous PostgreSQL binaries (14+) in closure and validates with `pg_upgrade --check --copy` (preserving the untouched old data directory; requires old cluster size + ~10% + 1 GiB free).
- Matches source locale, encoding, and checksum settings (`--no-data-checksums` when the source cluster had checksums disabled).
- Runs `update_extensions.sql`, `vacuumdb --all --analyze-in-stages --missing-stats-only`, and `vacuumdb --all --analyze-only` via `postgresql-setup.service` before Synapse, Nextcloud, NBXplorer, and BTCPay Server reconnect.
- Stops safely on any check failure without modifying the old cluster (boot the previous NixOS generation if needed).

**Inspect status or logs (if troubleshooting):**
```bash
sudo systemctl status postgresql.service postgresql-setup.service
sudo cat /var/lib/postgresql/.sovran-postgresql-upgrade-18.state
sudo tail -n 100 /var/lib/postgresql/.sovran-postgresql-upgrade-18.log
```

## Manual Recovery Only

Use manual recovery **only** if automatic migration reports an unsupported cluster and booting the previous generation is not enough:

1. Take and verify a **SovranOS Hub full backup** (logical PostgreSQL dump) off-disk — raw `rsnapshot` files alone are not a database-consistent backup.
2. Inspect the running source cluster before stopping PostgreSQL and dependent services:
   ```bash
   sudo -u postgres psql -Atc 'SHOW server_version; SHOW data_directory;'
   ```
3. Stop `postgresql.service` (and clients), initialize the target cluster with matching encoding/locale (and `--no-data-checksums` only if the old cluster lacked checksums), run `pg_upgrade --check --copy` then `pg_upgrade --copy`, start the target cluster, run `update_extensions.sql`, and analyze with:
   ```bash
   sudo -u postgres vacuumdb --all --analyze-in-stages --missing-stats-only
   sudo -u postgres vacuumdb --all --analyze-only
   ```
4. Keep the old data directory until all apps and a fresh backup are verified; only then run the generated `delete_old_cluster.sh` (or remove the old sibling directory).
