{ config, lib, ... }:

{
  config = lib.mkMerge [

    # The Sovran_Bitcoin flake module is always imported (see flake.nix).
    # This default satisfies the secrets assertion so Desktop-Only systems evaluate
    # without enabling any Bitcoin services.
    {
      nix-bitcoin.generateSecrets = lib.mkDefault true;
    }

    # ── Server+Desktop Role (default) ─────────────────────────
    (lib.mkIf config.sovran_systemsOS.roles.server_plus_desktop {
      sovran_systemsOS.web.btcpayserver = lib.mkDefault true;
    })

    # ── Desktop Only Role ─────────────────────────────────────
    (lib.mkIf config.sovran_systemsOS.roles.desktop {
      services.desktopManager.gnome.enable = true;

      # Force all server/node services and features off so they cannot be
      # accidentally enabled via custom.nix or option defaults on Desktop Only.
      sovran_systemsOS.services = {
        synapse = lib.mkForce false;
        bitcoin = lib.mkForce false;
        vaultwarden = lib.mkForce false;
        wordpress = lib.mkForce false;
        nextcloud = lib.mkForce false;
      };

      sovran_systemsOS.features = {
        nostr-rs-relay = lib.mkForce false;
        mempool = lib.mkForce false;
        element-calling = lib.mkForce false;
        bitcoin-tor-gossip = lib.mkForce false;
        "nwc-wallets" = lib.mkForce false;
        # SSH Remote Access (and the Tech Support sessions that ride on it)
        # do not exist on Desktop Only. mkForce so custom.nix cannot turn it
        # back on for this role; sshd.nix then never opens TCP port 22.
        sshd = lib.mkForce false;
      };

      sovran_systemsOS.web.btcpayserver = lib.mkForce false;
    })

    # ── Bitcoin Node Only Role ────────────────────────────────
    # Bitcoin ecosystem + mempool, BTCPay runs but not exposed via Caddy
    (lib.mkIf config.sovran_systemsOS.roles.node {
      sovran_systemsOS.services = {
        bitcoin = lib.mkDefault true;
        synapse = lib.mkDefault false;
        vaultwarden = lib.mkDefault false;
        wordpress = lib.mkDefault false;
        nextcloud = lib.mkDefault false;
      };

      sovran_systemsOS.features = {
        mempool = lib.mkDefault true;
      };

      sovran_systemsOS.web.btcpayserver = lib.mkDefault false;
    })

    # ── Pruned Bitcoin Node compatibility ─────────────────────
    # Electrs (and therefore Mempool, which queries Electrs) requires an
    # unpruned node. When pruning is enabled (e.g. single-drive VM testing on
    # a >=256 GB disk), force Mempool off so Caddy, the firewall, and SovranOS
    # Hub all stay consistent without manual overrides.
    (lib.mkIf (config.sovran_systemsOS.bitcoin.pruneMiB != null) {
      sovran_systemsOS.features.mempool = lib.mkForce false;
    })

  ];
}
