{ config, pkgs, lib, ... }:

lib.mkIf config.sovran_systemsOS.services.nextcloud {

  # ── PostgreSQL database ───────────────────────────────────
  # Cluster-wide tuning (shared_buffers, autovacuum) lives in
  # configuration.nix so it is shared with Matrix Synapse.
  services.postgresql = {
    enable = true;
  };

  # ── Redis for Nextcloud distributed cache + file locking ───
  # Nextcloud does not recommend APCu for memcache.locking in production.
  # TCP on localhost avoids unix-socket permission juggling with the caddy user.
  # Scoped to Nextcloud only — Synapse / MariaDB / Bitcoin are unaffected.
  services.redis.servers.nextcloud = {
    enable = true;
    bind = "127.0.0.1";
    port = 6379;
  };

  # ── Auto-generate DB password and initialize ──────────────
  systemd.services.nextcloud-db-init = {
    description = "Initialize Nextcloud PostgreSQL database with auto-generated password";
    after = [ "postgresql.service" "postgresql-setup.service" ];
    requires = [ "postgresql.service" "postgresql-setup.service" ];
    partOf = [ "postgresql.service" ];
    before = [ "nextcloud-init.service" "phpfpm-nextcloud.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = [ config.services.postgresql.package config.sovran_systemsOS.phpPackage pkgs.pwgen pkgs.coreutils ];
    script = ''
      set -euo pipefail

      SECRET_FILE="/var/lib/secrets/nextclouddb"
      NC_CONFIG="/var/lib/www/nextcloud/config/config.php"

      write_secret_file() {
        local target="$1"
        local value="$2"
        local tmp="''${target}.tmp.$$"
        mkdir -p "$(dirname "$target")"
        (
          umask 077
          printf '%s\n' "$value" > "$tmp"
        )
        chmod 600 "$tmp"
        mv -f -- "$tmp" "$target"
      }

      DB_PASS=""
      if [ -f "$SECRET_FILE" ]; then
        DB_PASS=$(cat "$SECRET_FILE")
      fi
      if [ -z "$DB_PASS" ]; then
        DB_PASS=$(pwgen -s 64 1)
        write_secret_file "$SECRET_FILE" "$DB_PASS"
      fi

      DB_USER="ncusr"
      DB_NAME="nextclouddb"
      CONFIG_HAS_PG="0"
      CFG_DB_USER=""
      CFG_DB_NAME=""
      CFG_DB_PASS=""
      CFG_DB_HOST="localhost"

      # When Nextcloud is already installed (by SovranOS or pre-existing), read
      # the actual DB credentials from config.php so PostgreSQL scram-sha-256
      # auth always matches what PHP-FPM presents over loopback TCP. Previously,
      # trust auth on 127.0.0.1/::1 masked missing, md5-hashed, or drifted passwords.
      if [ -f "$NC_CONFIG" ]; then
        # Read into a file so a PHP failure cannot be hidden by process
        # substitution. The file contains credentials and is removed on exit.
        NC_CONFIG_DATA="$(mktemp)"
        trap 'rm -f "$NC_CONFIG_DATA"' EXIT
        if ! ${config.sovran_systemsOS.phpPackage}/bin/php -r '
          $CONFIG = null;
          $returned = @include $argv[1];
          $cfg = is_array($CONFIG) ? $CONFIG : $returned;
          if (!is_array($cfg)) { exit(1); }
          if (strtolower((string)($cfg["dbtype"] ?? "")) !== "pgsql") { exit(0); }
          echo "CONFIG_HAS_PG=1\0";
          echo "CFG_DB_USER=" . (string)($cfg["dbuser"] ?? "") . "\0";
          echo "CFG_DB_NAME=" . (string)($cfg["dbname"] ?? "") . "\0";
          echo "CFG_DB_PASS=" . (string)($cfg["dbpassword"] ?? "") . "\0";
          echo "CFG_DB_HOST=" . (string)($cfg["dbhost"] ?? "localhost") . "\0";
        ' "$NC_CONFIG" > "$NC_CONFIG_DATA"; then
          echo "Failed to read Nextcloud configuration: $NC_CONFIG" >&2
          exit 1
        fi
        while IFS= read -r -d "" kv; do
          case "$kv" in
            CONFIG_HAS_PG=*) CONFIG_HAS_PG="''${kv#CONFIG_HAS_PG=}" ;;
            CFG_DB_USER=*)   CFG_DB_USER="''${kv#CFG_DB_USER=}" ;;
            CFG_DB_NAME=*)   CFG_DB_NAME="''${kv#CFG_DB_NAME=}" ;;
            CFG_DB_PASS=*)   CFG_DB_PASS="''${kv#CFG_DB_PASS=}" ;;
            CFG_DB_HOST=*)   CFG_DB_HOST="''${kv#CFG_DB_HOST=}" ;;
          esac
        done < "$NC_CONFIG_DATA"
        rm -f "$NC_CONFIG_DATA"
        trap - EXIT
      fi

      if [ "$CONFIG_HAS_PG" = "1" ]; then
        if [ -n "$CFG_DB_USER" ]; then
          DB_USER="$CFG_DB_USER"
        fi
        if [ -n "$CFG_DB_NAME" ]; then
          DB_NAME="$CFG_DB_NAME"
        fi

        NEED_CONFIG_UPDATE="0"
        if [ -z "$CFG_DB_HOST" ] || [[ "$CFG_DB_HOST" == /* ]] || [[ "$CFG_DB_HOST" == *":/"* ]]; then
          # Unix-socket dbhost or empty host cannot authenticate under peer auth
          # because PHP-FPM runs as OS user caddy while the DB role is ncusr/nextcloud.
          CFG_DB_HOST="127.0.0.1"
          NEED_CONFIG_UPDATE="1"
        fi

        if [ -n "$CFG_DB_PASS" ]; then
          DB_PASS="$CFG_DB_PASS"
          if [ "$DB_USER" = "ncusr" ] && { [ ! -f "$SECRET_FILE" ] || [ "$(cat "$SECRET_FILE")" != "$DB_PASS" ]; }; then
            write_secret_file "$SECRET_FILE" "$DB_PASS"
          fi
        else
          # Pre-existing Nextcloud with an empty DB password previously worked
          # only under PostgreSQL trust auth. Generate a strong password for
          # scram-sha-256 and persist it into config.php.
          if [ "$DB_USER" != "ncusr" ] || [ -z "$DB_PASS" ]; then
            DB_PASS=$(pwgen -s 64 1)
          fi
          if [ "$DB_USER" = "ncusr" ]; then
            write_secret_file "$SECRET_FILE" "$DB_PASS"
          fi
          NEED_CONFIG_UPDATE="1"
        fi

        if [ "$NEED_CONFIG_UPDATE" = "1" ]; then
          ${config.sovran_systemsOS.phpPackage}/bin/php -r '
            $path = $argv[1];
            $CONFIG = null;
            $returned = @include $path;
            $cfg = is_array($CONFIG) ? $CONFIG : $returned;
            if (!is_array($cfg)) { exit(1); }
            $st = @stat($path);
            $mode = $st ? ($st[2] & 0777) : 0640;
            $uid = $st ? $st[4] : -1;
            $gid = $st ? $st[5] : -1;
            $cfg["dbpassword"] = $argv[2];
            $cfg["dbhost"] = $argv[3];
            $export = "<?php" . "\n" . chr(36) . "CONFIG = " . var_export($cfg, true) . ";\n";
            $tmp = $path . ".sovrantmp." . getmypid();
            if (file_put_contents($tmp, $export) === false) { exit(1); }
            @chmod($tmp, $mode);
            if ($uid >= 0 && $gid >= 0) { @chown($tmp, $uid); @chgrp($tmp, $gid); }
            if (!@rename($tmp, $path)) { @unlink($tmp); exit(1); }
          ' "$NC_CONFIG" "$DB_PASS" "$CFG_DB_HOST"
        fi
      fi

      psql -U postgres -v ON_ERROR_STOP=1 -v db_user="$DB_USER" -v db_pass="$DB_PASS" <<'SQL'
        SELECT CASE
          WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'db_user')
            THEN format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'db_user', :'db_pass')
          ELSE
            format('CREATE ROLE %I WITH LOGIN PASSWORD %L', :'db_user', :'db_pass')
        END \gexec
      SQL

      # Always keep the default ncusr role provisioned for fresh installs and
      # SovranOS tooling even when config.php uses a different pre-existing user.
      if [ "$DB_USER" != "ncusr" ]; then
        psql -U postgres -v ON_ERROR_STOP=1 -v db_pass="$(cat "$SECRET_FILE")" <<'SQL'
          SELECT CASE
            WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ncusr')
              THEN format('ALTER ROLE %I WITH LOGIN PASSWORD %L', 'ncusr', :'db_pass')
            ELSE
              format('CREATE ROLE %I WITH LOGIN PASSWORD %L', 'ncusr', :'db_pass')
          END \gexec
      SQL
      fi

      if [ "$CONFIG_HAS_PG" != "1" ] || [ "$DB_NAME" = "nextclouddb" ]; then
        if ! psql -U postgres -lqt | cut -d \| -f 1 | grep -qw "nextclouddb"; then
          psql -U postgres -v ON_ERROR_STOP=1 -v db_user="$DB_USER" <<'SQL'
            SELECT format(
              'CREATE DATABASE nextclouddb WITH OWNER %I TEMPLATE template0 LC_COLLATE %L LC_CTYPE %L',
              :'db_user', 'C', 'C'
            ) \gexec
      SQL
        fi
      fi

      # NOTE: autovacuum GUCs are SIGHUP-context, so they cannot be set
      # per-database — ALTER DATABASE ... SET rejects them with
      # 'parameter "..." cannot be changed now'. They are set
      # cluster-wide in configuration.nix instead, which already covers
      # both nextclouddb and matrix-synapse.
    '';
  };

  # ── Fully automated Nextcloud setup ───────────────────────
  systemd.services.nextcloud-init = {
    description = "Download, extract, and fully configure Nextcloud";
    after = [ "network-online.target" "postgresql.service" "postgresql-setup.service" "phpfpm-nextcloud.service" "nextcloud-db-init.service" "redis-nextcloud.service" ];
    wants = [ "network-online.target" "redis-nextcloud.service" ];
    requires = [ "postgresql.service" "postgresql-setup.service" "nextcloud-db-init.service" ];
    partOf = [ "postgresql.service" ];
    wantedBy = [ "multi-user.target" ];

    unitConfig = {
      ConditionPathExists = "!/var/lib/www/nextcloud/config/config.php";
    };

    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };

    path = with pkgs; [ curl unzip php pwgen coreutils shadow util-linux ];

    script = ''
      set -euo pipefail

      INSTALL_DIR="/var/lib/www/nextcloud"
      DATA_DIR="/var/lib/nextcloud"
      DOMAIN=$(cat /var/lib/domains/nextcloud)
      DB_NAME="nextclouddb"
      DB_USER="ncusr"
      DB_PASS=$(cat /var/lib/secrets/nextclouddb)
      DB_HOST="localhost"
      ADMIN_USER=$(pwgen -s 16 1)
      ADMIN_PASS=$(pwgen -s 24 1)
      SERVER_ID=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
      if [ -z "$SERVER_ID" ]; then
          echo "Failed to generate Nextcloud server_id"
          exit 1
      fi

      echo "══════════════════════════════════════════════"
      echo "  Nextcloud Automated Installation"
      echo "══════════════════════════════════════════════"

      if [ ! -f "$INSTALL_DIR/occ" ]; then
          echo "Downloading Nextcloud..."
          TEMP_DIR=$(mktemp -d)
          trap 'rm -rf "$TEMP_DIR"' EXIT
          curl -fsSL --proto '=https' --tlsv1.2 -o "$TEMP_DIR/nextcloud.zip" "https://download.nextcloud.com/server/releases/latest.zip" --retry 3 --retry-delay 2
          curl -fsSL --proto '=https' --tlsv1.2 -o "$TEMP_DIR/nextcloud.zip.sha256" "https://download.nextcloud.com/server/releases/latest.zip.sha256" --retry 3 --retry-delay 2
          EXPECTED_SHA256=$(cut -d' ' -f1 < "$TEMP_DIR/nextcloud.zip.sha256" | tr -d ' \t\r\n')
          if ! printf '%s' "$EXPECTED_SHA256" | grep -Eq '^[0-9a-fA-F]{64}$'; then
              echo "ERROR: Invalid Nextcloud SHA-256 checksum format" >&2
              exit 1
          fi
          printf '%s  %s\n' "$EXPECTED_SHA256" "$TEMP_DIR/nextcloud.zip" | sha256sum -c -
          unzip -q "$TEMP_DIR/nextcloud.zip" -d "$TEMP_DIR"
          mkdir -p "$INSTALL_DIR"
          cp -a "$TEMP_DIR/nextcloud/." "$INSTALL_DIR/"
          rm -rf "$TEMP_DIR"
          trap - EXIT
          echo "Download and checksum verification complete."
      fi

      chown -R caddy:php "$INSTALL_DIR"
      find "$INSTALL_DIR" -type d -exec chmod 750 {} \;
      find "$INSTALL_DIR" -type f -exec chmod 640 {} \;
      chmod -R 770 "$INSTALL_DIR/apps"
      chmod -R 770 "$INSTALL_DIR/config"

      if [ ! -d "$DATA_DIR" ]; then
          mkdir -p "$DATA_DIR"
          chown -R caddy:php "$DATA_DIR"
          chmod -R 770 "$DATA_DIR"
      fi

      echo "Waiting for PostgreSQL..."
      for i in $(seq 1 30); do
          if DB_HOST="$DB_HOST" DB_NAME="$DB_NAME" DB_USER="$DB_USER" DB_PASS="$DB_PASS" \
              runuser -u caddy -- php -r 'new PDO("pgsql:host=" . getenv("DB_HOST") . ";dbname=" . getenv("DB_NAME"), getenv("DB_USER"), getenv("DB_PASS"));' 2>/dev/null; then
              echo "Database ready."
              break
          fi
          sleep 2
      done

      echo "Running Nextcloud installation..."
      runuser -u caddy -- php "$INSTALL_DIR/occ" maintenance:install \
        --database pgsql \
        --database-name "$DB_NAME" \
        --database-user "$DB_USER" \
        --database-pass "$DB_PASS" \
        --database-host "$DB_HOST" \
        --admin-user "$ADMIN_USER" \
        --admin-pass "$ADMIN_PASS" \
        --data-dir "$DATA_DIR"

      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set trusted_domains 0 --value="$DOMAIN"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set overwrite.cli.url --value="https://$DOMAIN"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set overwritehost --value="$DOMAIN"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set overwriteprotocol --value="https"

      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set trusted_proxies 0 --value="127.0.0.1"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set trusted_proxies 1 --value="::1"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set forwarded_for_headers 0 --value="HTTP_X_FORWARDED_FOR"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set default_phone_region --value="US"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set maintenance_window_start --type=integer --value=1
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set memcache.local --value='\OC\Memcache\APCu'
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set memcache.distributed --value='\OC\Memcache\Redis'
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set memcache.locking --value='\OC\Memcache\Redis'
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set redis host --value="127.0.0.1"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set redis port --type=integer --value=6379
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set redis timeout --value="1.5"
      runuser -u caddy -- php "$INSTALL_DIR/occ" config:system:set server_id --value="$SERVER_ID"
      runuser -u caddy -- php "$INSTALL_DIR/occ" background:cron

      runuser -u caddy -- php "$INSTALL_DIR/occ" integrity:check-core
      runuser -u caddy -- php "$INSTALL_DIR/occ" maintenance:repair
      runuser -u caddy -- php "$INSTALL_DIR/occ" db:add-missing-indices
      runuser -u caddy -- php "$INSTALL_DIR/occ" db:add-missing-columns
      runuser -u caddy -- php "$INSTALL_DIR/occ" db:add-missing-primary-keys
      runuser -u caddy -- php "$INSTALL_DIR/occ" maintenance:repair --include-expensive
      # AppAPI deploy daemon warnings are avoided by disabling app_api when present.
      if runuser -u caddy -- php "$INSTALL_DIR/occ" app:info app_api >/dev/null 2>&1; then
        runuser -u caddy -- php "$INSTALL_DIR/occ" app:disable app_api
      fi

      for app in calendar contacts tasks notes deck; do
        runuser -u caddy -- php "$INSTALL_DIR/occ" app:install "$app" || true
        runuser -u caddy -- php "$INSTALL_DIR/occ" app:enable "$app" || true
      done

      CREDS_FILE="/var/lib/secrets/nextcloud-admin"
      (
        umask 077
        cat > "$CREDS_FILE" << CREDS
Nextcloud Admin Credentials
═══════════════════════════
URL:      https://$DOMAIN/
Username: $ADMIN_USER
Password: $ADMIN_PASS
CREDS
      )
      chmod 600 "$CREDS_FILE"

      echo ""
      echo "══════════════════════════════════════════════"
      echo "  Nextcloud installation complete!"
      echo "  Credentials saved to: $CREDS_FILE"
      echo "══════════════════════════════════════════════"
    '';
  };

  systemd.services.nextcloud-detect-existing = {
    description = "Detect pre-existing Nextcloud installation and populate hub credentials";
    after = [ "postgresql.service" ];
    wants = [ "postgresql.service" ];
    wantedBy = [ "multi-user.target" ];

    unitConfig = {
      ConditionPathExists = [
        "/var/lib/www/nextcloud/config/config.php"
        "!/var/lib/secrets/nextcloud-admin"
      ];
    };

    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };

    path = with pkgs; [ coreutils gnused ];

    script = ''
      set -euo pipefail

      CREDS_FILE="/var/lib/secrets/nextcloud-admin"
      DOMAIN_FILE="/var/lib/domains/nextcloud"
      DOMAIN="your-domain"

      if [ -f "$DOMAIN_FILE" ]; then
        FILE_DOMAIN="$(sed -n '1{s/^[[:space:]]*//;s/[[:space:]]*$//;p;}' "$DOMAIN_FILE")"
        if [ -n "$FILE_DOMAIN" ]; then
          DOMAIN="$FILE_DOMAIN"
        fi
      fi

      mkdir -p /var/lib/secrets

      cat > "$CREDS_FILE" << CREDS
Nextcloud (Pre-existing Installation)
═══════════════════════════════════════
URL:      https://$DOMAIN/
Note:     This Nextcloud was installed before SovranOS.
          Use your existing admin credentials to log in.
Reset:    sudo -u caddy php /var/lib/www/nextcloud/occ user:resetpassword <username>
CREDS
      chmod 600 "$CREDS_FILE"
    '';
  };

  # ── Migrate existing installs to Redis locking ────────────
  # nextcloud-init only runs on fresh installs (ConditionPathExists
  # !config.php), so pre-existing / pre-Sovran installs would keep
  # APCu locking forever. This one-shot is idempotent and safe to
  # re-run on every boot — occ just overwrites the same values.
  systemd.services.nextcloud-redis-migrate = {
    description = "Point existing Nextcloud installs at Redis locking";
    after = [ "postgresql.service" "postgresql-setup.service" "redis-nextcloud.service" "phpfpm-nextcloud.service" ];
    requires = [ "postgresql-setup.service" ];
    partOf = [ "postgresql.service" ];
    wants = [ "redis-nextcloud.service" ];
    wantedBy = [ "multi-user.target" ];
    unitConfig = {
      ConditionPathExists = [
        "/var/lib/www/nextcloud/occ"
        "/var/lib/www/nextcloud/config/config.php"
      ];
    };
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = with pkgs; [ coreutils shadow ];
    script = ''
      set -euo pipefail
      INSTALL_DIR="/var/lib/www/nextcloud"
      # Wait briefly for Redis (TCP localhost:6379).
      for i in $(seq 1 15); do
        if (echo > /dev/tcp/127.0.0.1/6379) >/dev/null 2>&1; then
          break
        fi
        sleep 2
      done
      /run/wrappers/bin/su -s /bin/sh caddy -c "
        php $INSTALL_DIR/occ config:system:set memcache.local --value='\OC\Memcache\APCu'
        php $INSTALL_DIR/occ config:system:set memcache.distributed --value='\OC\Memcache\Redis'
        php $INSTALL_DIR/occ config:system:set memcache.locking --value='\OC\Memcache\Redis'
        php $INSTALL_DIR/occ config:system:set redis host --value='127.0.0.1'
        php $INSTALL_DIR/occ config:system:set redis port --type=integer --value=6379
        php $INSTALL_DIR/occ config:system:set redis timeout --value='1.5'
      "
    '';
  };

  # ── Recurring DB maintenance (Nextcloud 35 checks) ───────────
  # nextcloud-init runs db:add-missing-indices exactly once. Upgrades
  # (e.g. to NC35) and later app installs (Mail, Guests) add tables
  # like oc_mail_tags / oc_guests_users that then seq-scan forever.
  # Weekly: VACUUM ANALYZE (dead tuples) + backfill missing indices.
  # Scoped to nextclouddb only — matrix-synapse is untouched.
  systemd.services.nextcloud-db-maintenance = {
    description = "Nextcloud DB maintenance: VACUUM + missing indices";
    after = [ "postgresql.service" "postgresql-setup.service" "redis-nextcloud.service" "phpfpm-nextcloud.service" ];
    requires = [ "postgresql-setup.service" ];
    partOf = [ "postgresql.service" ];
    wants = [ "postgresql.service" ];
    unitConfig = {
      ConditionPathExists = [
        "/var/lib/www/nextcloud/occ"
        "/var/lib/www/nextcloud/config/config.php"
      ];
    };
    serviceConfig = {
      Type = "oneshot";
    };
    path = [ config.services.postgresql.package config.sovran_systemsOS.phpPackage pkgs.coreutils pkgs.shadow ];
    script = ''
      set -euo pipefail
      INSTALL_DIR="/var/lib/www/nextcloud"
      NC_CONFIG="$INSTALL_DIR/config/config.php"
      DB_NAME="nextclouddb"
      if [ -f "$NC_CONFIG" ]; then
        CFG_DB_NAME=""
        while IFS= read -r -d "" kv; do
          case "$kv" in
            CFG_DB_NAME=*) CFG_DB_NAME="''${kv#CFG_DB_NAME=}" ;;
          esac
        done < <(${config.sovran_systemsOS.phpPackage}/bin/php -r '
          $CONFIG = null;
          $returned = @include $argv[1];
          $cfg = is_array($CONFIG) ? $CONFIG : $returned;
          if (is_array($cfg) && strtolower((string)($cfg["dbtype"] ?? "")) === "pgsql" && !empty($cfg["dbname"])) {
            echo "CFG_DB_NAME=" . (string)$cfg["dbname"] . "\0";
          }
        ' "$NC_CONFIG")
        if [ -n "$CFG_DB_NAME" ]; then
          DB_NAME="$CFG_DB_NAME"
        fi
      fi
      echo "Vacuuming $DB_NAME..."
      psql -U postgres -d "$DB_NAME" -c "VACUUM (ANALYZE);"
      echo "Backfilling Nextcloud indices..."
      /run/wrappers/bin/su -s /bin/sh caddy -c "
        php $INSTALL_DIR/occ db:add-missing-indices
        php $INSTALL_DIR/occ db:add-missing-columns
        php $INSTALL_DIR/occ db:add-missing-primary-keys
      "
      echo "Nextcloud DB maintenance complete."
    '';
  };

  systemd.timers.nextcloud-db-maintenance = {
    description = "Weekly Nextcloud DB maintenance";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "Sun 03:30";
      Persistent = true;
      RandomizedDelaySec = "30m";
    };
  };

  services.cron.systemCronJobs = [
    "*/5 * * * * caddy /run/current-system/sw/bin/php -f /var/lib/www/nextcloud/cron.php"
  ];

  systemd.tmpfiles.rules = [
    "d /var/lib/www 0755 caddy php -"
    "d /var/lib/www/nextcloud 0750 caddy php -"
    "d /var/lib/nextcloud 0770 caddy php -"
  ];

  services.phpfpm.pools.nextcloud = {
    user = "caddy";
    group = "php";
    phpPackage = config.sovran_systemsOS.phpPackage;
    phpOptions = lib.mkAfter ''
      output_buffering = 0
    '';
    settings = {
      "pm" = "dynamic";
      "pm.max_children" = 75;
      "pm.start_servers" = 10;
      "pm.min_spare_servers" = 5;
      "pm.max_spare_servers" = 20;
      "pm.max_requests" = 500;
      "clear_env" = "no";
      "listen" = "/run/phpfpm/nextcloud.sock";
      "listen.owner" = "caddy";
      "listen.group" = "caddy";
      "listen.mode" = "0660";
    };
  };

  # Hold the Nextcloud database client until PostgreSQL's automatic major
  # upgrade, extension updates, credential sync, and initial statistics passes
  # are complete.
  systemd.services.phpfpm-nextcloud = {
    after = [ "postgresql.service" "postgresql-setup.service" "nextcloud-db-init.service" ];
    requires = [ "postgresql-setup.service" ];
    wants = [ "nextcloud-db-init.service" ];
    # Stop/restart the app pool with PostgreSQL so clients cannot reconnect
    # during the migration; After=setup and nextcloud-db-init delay it until
    # maintenance and credential sync succeed.
    partOf = [ "postgresql.service" ];
    restartTriggers = [
      (pkgs.writeText "postgresql-major-trigger" config.services.postgresql.package.psqlSchema)
    ];
  };

  environment.systemPackages = with pkgs; [ unzip ];

  sovran_systemsOS.domainRequirements = [
    { name = "nextcloud"; label = "Nextcloud"; example = "cloud.yourdomain.com"; }
  ];
}
