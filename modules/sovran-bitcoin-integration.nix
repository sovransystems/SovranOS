# Sovran Bitcoin integration layer — bridges Sovran_SystemsOS options to the
# Sovran_Bitcoin flake module.
#
# This is the ONLY place where OS-specific Bitcoin customizations live.
# All bitcoin service modules (bitcoind, electrs, lnd, rtl, btcpayserver,
# mempool, albyhub, lnurl) and vendored packages come from the Sovran_Bitcoin
# flake input.
#
# What this file does:
#   1. Maps sovran_systemsOS.services.bitcoin → sovran-bitcoin.enable
#   2. Maps sovran_systemsOS.features.* → sovran-bitcoin.features.*
#   3. Applies OS-specific overrides (Second_Drive paths, operator "free",
#      forced wallet enable, Hub firewall port, domain requirements)
#   4. Wires the Sovran Hub's NWC environment to the Alby Hub service
{ config, pkgs, lib, options, ... }:

let
  cfg = config.sovran_systemsOS;

  singleDrive    = cfg.bitcoin.singleDrive;
  pruneMiB       = cfg.bitcoin.pruneMiB;
  isPruned       = pruneMiB != null;
  electrsEnabled = cfg.services.bitcoin && !isPruned;

  btcDataDir =
    if singleDrive
    then "/var/lib/bitcoind"
    else "/run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node";

  electrsDataDir =
    if singleDrive
    then "/var/lib/electrs"
    else "/run/media/Second_Drive/BTCEcoandBackup/Electrs_Data";

  mountDeps = lib.optionals (!singleDrive) [ "run-media-Second_Drive.mount" ];

  # ── NWC environment for the Sovran Hub web app ─────────────────
  # The Hub's web package provides nwc-wallet and nwc-lnurl binaries that
  # need to know where Alby Hub and LND are.  Sovran_Bitcoin's modules
  # handle the base Alby Hub service; this layers on the Hub-specific
  # tooling environment.
  lndRpcAddress = config.services.lnd.rpcAddress or "127.0.0.1";
  lndRpcPort = toString (config.services.lnd.rpcPort or 10009);
  lndCertPath = config.services.lnd.certPath or "/var/lib/lnd/tls.cert";

  hubNwcEnvironment = {
    NWC_ALBY_HUB_API_BASE = "http://127.0.0.1:18080";
    NWC_LND_ADDRESS = "${lndRpcAddress}:${lndRpcPort}";
    NWC_LND_CERT_FILE = lndCertPath;
    NWC_LND_MACAROON_FILE = "/run/lnd/albyhub.macaroon";
    # nostr-rs-relay listens on the same origin as the rest of the site,
    # so wallets connect to the relay domain itself (no path prefix — the
    # retired relay served WebSocket traffic under /nostr). The Hub writes
    # the configured relay domain to /var/lib/domains/nostr-rs-relay; read it
    # at evaluation time when present (a rebuild is triggered right after the
    # domain is saved, so the value here follows it).
    NWC_RELAY =
      let
        relayDomainFile = "/var/lib/domains/nostr-rs-relay";
        raw = if builtins.pathExists relayDomainFile then builtins.readFile relayDomainFile else "";
        match = builtins.match "[[:space:]]*([^[:space:]]+)[[:space:]]*" raw;
        relayDomain = if match == null then "" else builtins.head match;
      in
      if cfg.features.nostr-rs-relay && relayDomain != ""
      then "wss://${relayDomain}"
      else "wss://relay.getalby.com,wss://relay2.getalby.com";
  };
in {
  assertions = [
    {
      assertion = (!isPruned) || (pruneMiB >= 550);
      message = "sovran_systemsOS.bitcoin.pruneMiB must be at least 550 (Bitcoin Core's minimum pruning target in MiB).";
    }
  ];

  # ── 1. Map OS options → Sovran_Bitcoin options ─────────────────
  sovran-bitcoin = lib.mkIf cfg.services.bitcoin {
    enable = true;
    operatorName = "free";
    bitcoindTorGossip = cfg.features.bitcoin-tor-gossip;

    features = {
      electrs = !isPruned;
      lnd = true;
      rtl = true;
      btcpayserver = cfg.web.btcpayserver;
      mempool = cfg.features.mempool && !isPruned;
      nwc = cfg.features."nwc-wallets";
      lnurl = cfg.features."nwc-wallets";
    };
  };

  # ── 2. Bitcoin & Electrs data paths (single-drive or Second_Drive) ──
  services.bitcoind = lib.mkIf cfg.services.bitcoin ({
    dataDir = btcDataDir;
    # The OS always enables the bitcoind wallet — the Hub and BTCPay need it.
    disablewallet = lib.mkForce false;
    # electrs 0.12.0 (bindex) requires bitcoind's REST interface (rest=1).
    extraConfig = lib.optionalString (electrsEnabled && !(options.services.bitcoind ? rest)) "rest=1";
  } // lib.optionalAttrs isPruned {
    prune = lib.mkForce pruneMiB;
    # Bitcoin Core refuses to start when both -txindex and -prune are enabled.
    txindex = lib.mkForce false;
  } // lib.optionalAttrs cfg.web.btcpayserver {
    rpc.users.btcpayserver.rpcwhitelist = lib.mkForce (lib.unique (config.services.bitcoind.rpc.users.public.rpcwhitelist ++ [
      "setban"
      "generatetoaddress"
      "getrpcinfo"
      "gettransaction"
      "getwalletinfo"
      "getnewaddress"
      "listunspent"
      "listtransactions"
      "listreceivedbyaddress"
      "importmulti"
      "importdescriptors"
      "importaddress"
      "importprivkey"
      "importpubkey"
      "rescanblockchain"
      "createwallet"
      "loadwallet"
      "signrawtransactionwithwallet"
    ]));
  });

  services.electrs = lib.mkIf electrsEnabled {
    dataDir = electrsDataDir;
  };

  # ── 3. Storage mount dependencies (two-drive layout only) ──────
  systemd.services.bitcoind = lib.mkIf cfg.services.bitcoin {
    requires = mountDeps;
    after    = mountDeps;
    serviceConfig.PrivateUsers = lib.mkForce false;
  };

  systemd.services.electrs = lib.mkIf electrsEnabled (
    let
      bitcoind = config.services.bitcoind;
      electrsCfg = config.services.electrs;
      nbLib = config.nix-bitcoin.lib;
    in {
      requires = lib.mkForce mountDeps;
      after    = mountDeps ++ [ "bitcoind.service" ];
      wants    = [ "bitcoind.service" ];
    } // lib.optionalAttrs (!(options.services.bitcoind ? rest)) {
      # Fallback when locked against Sovran_Bitcoin <= 1.1.1:
      # electrs 0.12.0 removed --daemon-p2p-addr and switched to bindex (format v1).
      preStart = lib.mkAfter ''
        dbNetDir='${electrsCfg.dataDir}/${bitcoind.makeNetworkName "bitcoin" "regtest"}'
        if [[ -d "$dbNetDir" ]] && grep -q 'prefix_extractor=rocksdb\.FixedPrefix\.8' "$dbNetDir"/OPTIONS-* 2>/dev/null; then
          echo "electrs: removing pre-0.12.0 database at $dbNetDir for bindex 0.12.0 reindex"
          rm -rf "$dbNetDir"
        fi
      '';
      serviceConfig.ExecStart = lib.mkForce ''
        ${pkgs.electrs}/bin/electrs \
        --log-filters=INFO \
        --network=${bitcoind.makeNetworkName "bitcoin" "regtest"} \
        --db-dir='${electrsCfg.dataDir}' \
        --daemon-dir='${bitcoind.dataDir}' \
        --electrum-rpc-addr=${electrsCfg.address}:${toString electrsCfg.port} \
        --monitoring-addr=${electrsCfg.address}:${toString electrsCfg.monitoringPort} \
        --daemon-rpc-addr=${nbLib.addressWithPort bitcoind.rpc.address bitcoind.rpc.port} \
        ${electrsCfg.extraArgs}
      '';
    }
  );

  systemd.services.lnd = lib.mkIf cfg.services.bitcoin {
    wants    = [ "bitcoind.service" ];
    # nix-bitcoin sets `requires = [ "bitcoind.service" ]`; the OS removes it
    # so LND can start even if bitcoind is temporarily down.
    requires = lib.mkForce [ ];
  };

  # Keep NBXplorer and BTCPay Server ordered behind postgresql-setup.service and
  # cleanly restarted when PostgreSQL restarts or performs a major upgrade.
  systemd.services.nbxplorer = lib.mkIf (cfg.services.bitcoin && config.services.nbxplorer.enable && config.services.postgresql.enable) {
    after = [ "postgresql.service" "postgresql-setup.service" ];
    requires = [ "postgresql-setup.service" ];
    partOf = [ "postgresql.service" ];
    restartTriggers = [
      (pkgs.writeText "postgresql-major-trigger" config.services.postgresql.package.psqlSchema)
    ];
  };

  systemd.services.btcpayserver = lib.mkIf (cfg.services.bitcoin && config.services.btcpayserver.enable && config.services.postgresql.enable) {
    after = [ "postgresql.service" "postgresql-setup.service" "nbxplorer.service" ];
    requires = [ "postgresql-setup.service" ];
    partOf = [ "postgresql.service" ];
    restartTriggers = [
      (pkgs.writeText "postgresql-major-trigger" config.services.postgresql.package.psqlSchema)
    ];
  };

  # ── 4. Permission fixup for Second_Drive (two-drive layout only) ──
  # In single-drive mode, Sovran_Bitcoin's bitcoind/electrs modules manage
  # /var/lib/bitcoind and /var/lib/electrs directly via systemd.tmpfiles.rules.
  systemd.services.sovran-btc-permissions = lib.mkIf (cfg.services.bitcoin && !singleDrive) {
    description = "Fix Bitcoin/Electrs data directory ownership on second drive";
    wantedBy = [ "multi-user.target" ];
    after  = [ "run-media-Second_Drive.mount" ];
    before = [ "bitcoind.service" ] ++ lib.optionals electrsEnabled [ "electrs.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      if [ -d /run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node ]; then
        chown -R bitcoin:bitcoin /run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node
      fi
      if [ -d /run/media/Second_Drive/BTCEcoandBackup/Electrs_Data ]; then
        chown -R electrs:electrs /run/media/Second_Drive/BTCEcoandBackup/Electrs_Data
      fi
    '';
  };

  # ── 5. Firewall — RTL ──────────────────────────────────────────
  # RTL is a web app served by Caddy over TCP on 3051. The matching UDP rule
  # that used to sit here was carried over from the TCP line and opened a port
  # nothing listens on.
  networking.firewall.allowedTCPPorts = lib.mkIf cfg.services.bitcoin [ 3051 ];

  # ── 6. NWC / LNURL & Hub Bitcoin datadir wiring ────────────────
  # Sovran_Bitcoin's albyhub.nix and lnurl.nix handle the base services.
  # This section wires the Hub's web app and helper environments so Bitcoin
  # sync probes work identically in single-drive and two-drive layouts and
  # NWC status / CLI work from the Hub shell.

  services.sovran-lnurl = lib.mkIf cfg.features."nwc-wallets" {
    # The Hub writes the Lightning Address domain to this file.
    domainFile = "/var/lib/domains/lightning";
  };

  systemd.services.sovran-hub-web.environment = lib.mkMerge [
    (lib.mkIf cfg.services.bitcoin {
      SOVRAN_BITCOIN_DATADIR = btcDataDir;
    })
    (lib.mkIf cfg.features."nwc-wallets" hubNwcEnvironment)
  ];

  systemd.services.sovran-hub-helper.environment = lib.mkIf cfg.services.bitcoin {
    SOVRAN_BITCOIN_DATADIR = btcDataDir;
  };

  # ── 7. Domain requirements ─────────────────────────────────────
  sovran_systemsOS.domainRequirements = lib.mkIf cfg.services.bitcoin (
    [
      { name = "btcpayserver"; label = "BTCPay Server"; example = "pay.yourdomain.com"; }
    ]
    ++ lib.optionals cfg.features."nwc-wallets" [
      { name = "lightning"; label = "Lightning Address Domain"; example = "pay.yourdomain.com"; needsDDNS = true; }
    ]
  );
}
