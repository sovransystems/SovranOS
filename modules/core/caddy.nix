{ config, pkgs, lib, ... }:

let
  exposeBtcpay = config.sovran_systemsOS.web.btcpayserver;
  extraVhosts = config.sovran_systemsOS.caddy.extraVirtualHosts;

  # True when any service needs HTTPS/ACME (domain-based vhosts)
  needsHttpsPorts =
    config.sovran_systemsOS.web.btcpayserver
    || config.sovran_systemsOS.services.synapse
    || config.sovran_systemsOS.services.wordpress
    || config.sovran_systemsOS.services.nextcloud
    || config.sovran_systemsOS.services.vaultwarden
    || config.sovran_systemsOS.features.nostr-rs-relay
    || config.sovran_systemsOS.features."nwc-wallets"
    || config.sovran_systemsOS.features.element-calling;

  # RTL and Mempool listen on loopback only: Sovran_Bitcoin binds them to
  # 127.0.0.1, and RTL's unit is sandboxed to loopback besides. Caddy is how
  # the local network reaches them (:3051 and :60847), so it has to run
  # wherever they do. That includes Bitcoin Node Only, which has no
  # domain-based service and so no other reason to run Caddy.
  #
  # The Hub is not one of these. It listens on 0.0.0.0:8937 itself, so it is
  # served on its own port rather than through Caddy: the one service that
  # runs as root has nothing in front of it that it does not need, and the
  # public sites on ports 80/443 cannot be asked for it by Host header.
  servesRtl = config.sovran_systemsOS.services.bitcoin;
  servesMempool = servesRtl && config.sovran_systemsOS.features.mempool;

  caddyEnabled = needsHttpsPorts || extraVhosts != "" || servesRtl;

  # Sites for the local network, one per loopback-only service. Written after
  # the public domain sites; each exists only where its service does.
  #
  # They do not filter by client address. A request can only reach them on
  # their own ports, which no setup step asks you to forward, so forwarding
  # 80/443 for public services does not expose them (a Host header on those
  # ports cannot select a site that listens elsewhere). RTL has its own
  # password and lockout, and Mempool shows public chain data. An address
  # check here could not be made right for IPv6 anyway: a laptop's global
  # address on the LAN looks exactly like a stranger's.
  bitcoinUiSites =
    lib.optionalString servesRtl ''

:3051 {
  reverse_proxy :3050
  encode gzip zstd
}
''
    + lib.optionalString servesMempool ''

:60847 {
  reverse_proxy :60845
  encode gzip zstd
}
'';
in
{
  services.caddy = {
    # Caddy runs when a domain-based service needs it, when the operator has
    # defined custom vhosts, or when it is the way to reach RTL and Mempool.
    # Desktop Only has none of those, so Caddy stays off there.
    enable = caddyEnabled;
    user = "caddy";
    group = "caddy";
  };

  # Allow Caddy to connect to PHP-FPM sockets owned by caddy:caddy or *:php
  # without putting Caddy back into the root group. Keep the mkIf on the
  # entire users.users attrset so NixOS does not instantiate an incomplete
  # users.users.caddy submodule when services.caddy.enable is false (e.g. on
  # the Desktop Only role, where the caddy NixOS module does not create the
  # caddy system user).
  users.users = lib.mkIf (config.services.caddy.enable && config.services.caddy.user == "caddy") {
    caddy.extraGroups = [ "php" ];
  };

  # Only open ports 80/443 when at least one domain-based service is active
  networking.firewall.allowedTCPPorts = lib.mkIf needsHttpsPorts [ 80 443 ];
  networking.firewall.allowedUDPPorts = lib.mkIf needsHttpsPorts [ 80 443 ];

  systemd.tmpfiles.rules = [
    "d /var/lib/domains 0755 caddy caddy -"
    # The old installer made these files 0770, which hides them from the Hub.
    "z /var/lib/domains/* 0644 - - -"
  ];

  # Override ExecStart + ExecReload to point at the runtime-generated Caddyfile
  systemd.services.caddy.serviceConfig = {
    ExecStart = lib.mkForce [
      ""
      "${pkgs.caddy}/bin/caddy run --config /run/caddy/Caddyfile --adapter caddyfile"
    ];
    ExecReload = lib.mkForce [
      ""
      "${pkgs.caddy}/bin/caddy reload --config /run/caddy/Caddyfile --adapter caddyfile --force"
    ];
  };

  systemd.services.caddy-generate-config = {
    description = "Generate Caddyfile from /var/lib/domains at runtime";
    before = [ "caddy.service" ];
    requiredBy = [ "caddy.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      RuntimeDirectory = "caddy";
    };
    path = [ pkgs.coreutils ];
    script = ''
      read_domain() {
        if [ -f "/var/lib/domains/$1" ]; then
          cat "/var/lib/domains/$1"
        else
          echo ""
        fi
      }

      MATRIX=$(read_domain matrix)
      WORDPRESS=$(read_domain wordpress)
      NEXTCLOUD=$(read_domain nextcloud)
      BTCPAY=$(read_domain btcpayserver)
      VAULTWARDEN=$(read_domain vaultwarden)
      NOSTR_RELAY=$(read_domain nostr-rs-relay)
      LIGHTNING=$(read_domain lightning)
      ACME_EMAIL=$(read_domain sslemail)

      # Start with global config — use ACME only when domain-based services are active
      ${if needsHttpsPorts then ''
      cat > /run/caddy/Caddyfile <<EOF
{
  email $ACME_EMAIL
}
EOF
      '' else ''
      cat > /run/caddy/Caddyfile <<EOF
{
  auto_https off
}
EOF
      ''}

      # Shared security headers for all public HTTPS vhosts
      cat >> /run/caddy/Caddyfile <<'EOF'

(sovran_security_headers) {
  header {
    Strict-Transport-Security "max-age=31536000"
    X-Content-Type-Options "nosniff"
    Referrer-Policy "strict-origin-when-cross-origin"
  }
}
EOF

      # ── Matrix ──────────────────────────────────────
      if [ -n "$MATRIX" ]; then
        if [ -f /run/caddy/element-calling.snippet ]; then
          cat /run/caddy/element-calling.snippet >> /run/caddy/Caddyfile
        else
          cat >> /run/caddy/Caddyfile <<EOF

$MATRIX {
  import sovran_security_headers
  reverse_proxy /_matrix/* http://localhost:8008
  reverse_proxy /_synapse/client/* http://localhost:8008
  handle /.well-known/matrix/server {
    header Content-Type application/json
    respond \`{"m.server":"$MATRIX:443"}\` 200
  }
}
EOF
        fi
      fi

      # ── WordPress ───────────────────────────────────
      if [ -n "$WORDPRESS" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$WORDPRESS {
  import sovran_security_headers
  encode gzip zstd
  root * /var/lib/www/wordpress
  @blocked_files path /wp-config.php /wp-config.php.* /.htaccess /.user.ini
  @blocked_dotfiles {
    path_regexp ^/\.
    not path /.well-known /.well-known/*
  }
  respond @blocked_files 403
  respond @blocked_dotfiles 403
  php_fastcgi unix//run/phpfpm/wordpress.sock
  file_server
}
EOF
      fi

      # ── Nextcloud ───────────────────────────────────
      if [ -n "$NEXTCLOUD" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$NEXTCLOUD {
  import sovran_security_headers
  encode gzip zstd
  root * /var/lib/www/nextcloud
  php_fastcgi unix//run/phpfpm/nextcloud.sock {
    trusted_proxies private_ranges
  }
  file_server
  redir /.well-known/carddav /remote.php/dav/ 301
  redir /.well-known/caldav /remote.php/dav/ 301
}
EOF
      fi

      # ── BTCPay (only if web exposure is enabled) ────
      ${if exposeBtcpay then ''
      if [ -n "$BTCPAY" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$BTCPAY {
  import sovran_security_headers
  reverse_proxy http://localhost:23000
  encode gzip zstd
}
EOF
      fi
      '' else ''
      # BTCPay web exposure disabled by sovran_systemsOS.web.btcpayserver = false
      ''}

      # ── Vaultwarden ─────────────────────────────────
      if [ -n "$VAULTWARDEN" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$VAULTWARDEN {
  import sovran_security_headers
  reverse_proxy http://localhost:8777
  encode gzip zstd
}
EOF
      fi

      # ── Nostr Relay (nostr-rs-relay) ────────────────
      if [ -n "$NOSTR_RELAY" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$NOSTR_RELAY {
  import sovran_security_headers
  reverse_proxy localhost:3355 {
    header_up Host {host}
    header_up X-Real-IP {remote_host}
    header_up X-Forwarded-For {remote_host}
    header_up X-Forwarded-Proto {scheme}
    transport http {
      versions 1.1
    }
  }
  request_body {
    max_size 100MB
  }
}
EOF
      fi

      # ── Lightning Wallet Connections LNURL ──────────────────────
      if [ -n "$LIGHTNING" ]; then
        cat >> /run/caddy/Caddyfile <<EOF

$LIGHTNING {
  import sovran_security_headers
  # LNURL discovery and callback are served by the dedicated
  # nwc-lnurl service on loopback port 8181.  Only these paths
  # are proxied; the Alby Hub management port (18080) is never exposed.
  reverse_proxy /.well-known/lnurlp/* http://127.0.0.1:8181
  reverse_proxy /lnurlp/* http://127.0.0.1:8181
}
EOF
      fi

      # ── RTL and Mempool (local network) ─────────────
      # Only where those services run; see bitcoinUiSites above.
      cat >> /run/caddy/Caddyfile <<'LAN_SITES_EOF'
${bitcoinUiSites}
LAN_SITES_EOF

      # ── Custom vhosts from custom.nix ──────────────
      cat >> /run/caddy/Caddyfile <<'CUSTOM_VHOSTS_EOF'
${extraVhosts}
CUSTOM_VHOSTS_EOF
    '';
  };
}
