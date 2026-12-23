"use strict";

// ── Tech Support modal ────────────────────────────────────────────

async function openSupportModal() {
  // Tech Support does not exist on Desktop Only: no tile, no window, no API.
  if (typeof _currentRole !== "undefined" && _currentRole === "desktop") return;
  if (!$supportModal) return;
  stopSshdPoll();
  $supportModal.classList.add("open");
  // The dialog is shared with Security — always restore its identity
  var title = document.getElementById("support-modal-title");
  if (title) title.textContent = "Tech Support";
  var chip = document.getElementById("support-modal-chip");
  if (chip) {
    var use = chip.querySelector("use");
    if (use) use.setAttribute("href", "#g-lifebuoy");
  }
  $supportBody.innerHTML = '<p class="creds-loading">Checking support status…</p>';
  try {
    var status = await apiFetch("/api/support/status");
    _supportStatus = status;
    if (status.active) { _supportEnabledAt = status.enabled_at; renderSupportActive(status); }
    else if (!status.sshd_enabled) { renderSupportSshdOff(); }
    else { renderSupportInactive(); }
  } catch (err) {
    $supportBody.innerHTML = '<p class="creds-empty">Could not check support status.</p>';
  }
}

function renderSupportSshdOff() {
  stopSupportTimer();
  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big">🛟</div>',
    '<h3 class="support-heading">Need help from Sovran Systems?</h3>',
    '<p class="support-desc">To get Tech Support, SSH must be enabled first. SSH is <strong>off by default</strong> for maximum security — it only needs to be on during a support session.</p>',
    '<div class="support-wallet-box support-wallet-protected">',
      '<div class="support-wallet-header"><span class="support-wallet-icon">🔐</span><span class="support-wallet-title">SSH is Off</span></div>',
      '<p class="support-wallet-desc">SSH (remote login) is <strong>disabled by default</strong> on your Sovran Pro. Clicking the button below will enable SSH and trigger a system rebuild. Once complete, you can then grant support access.</p>',
      '<p class="support-wallet-desc">When you end the support session, you\'ll be able to disable SSH to return to the default secure state.</p>',
    '</div>',
    '<div class="support-steps"><div class="support-steps-title">Steps:</div><ol>',
      '<li>Enable SSH (triggers a system rebuild — takes a few minutes)</li>',
      '<li>Grant Sovran Systems temporary support access</li>',
      '<li>End the session when done — you\'ll be prompted to disable SSH</li>',
    '</ol></div>',
    '<button class="btn support-btn-enable" id="btn-sshd-enable">Enable SSH</button>',
    '<p class="support-fine-print">This will trigger a NixOS rebuild. Your machine will remain operational during the rebuild.</p>',
    '</div>',
  ].join("");
  document.getElementById("btn-sshd-enable").addEventListener("click", enableSshd);
}

async function enableSshd() {
  if (typeof _currentRole !== "undefined" && _currentRole === "desktop") return;
  var btn = document.getElementById("btn-sshd-enable");
  if (btn) { btn.disabled = true; btn.textContent = "Enabling SSH…"; }
  try {
    await apiFetch("/api/features/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "sshd", enabled: true }),
    });
    // Poll until rebuild completes and sshd_enabled is true
    $supportBody.innerHTML = [
      '<div class="support-section">',
      '<div class="support-icon-big">⚙️</div>',
      '<h3 class="support-heading">Enabling SSH…</h3>',
      '<p class="support-desc">A system rebuild is in progress. This may take a few minutes. The page will update automatically when SSH is ready.</p>',
      '<p class="creds-loading" id="sshd-rebuild-status">Rebuilding system…</p>',
      '</div>',
    ].join("");
    pollForSshdReady();
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "Enable SSH"; }
    alert("Failed to enable SSH. Please try again.");
  }
}

function pollForSshdReady() {
  stopSshdPoll();
  var attempts = 0;
  var maxAttempts = 60; // 5 minutes (5s interval)
  _sshdPollTimer = setInterval(async function() {
    attempts++;
    try {
      var status = await apiFetch("/api/support/status");
      var el = document.getElementById("sshd-rebuild-status");
      if (status.sshd_enabled) {
        stopSshdPoll();
        _supportStatus = status;
        renderSupportInactive();
      } else if (attempts >= maxAttempts) {
        stopSshdPoll();
        if (el) el.textContent = "Rebuild is taking longer than expected. Please close this dialog and try again.";
      } else {
        if (el) el.textContent = "Rebuilding system… (" + attempts * 5 + "s)";
      }
    } catch (_) {}
  }, 5000);
}

// Stop any in-flight SSH enable/disable rebuild poll. Tracked globally so that
// closing (or re-opening) the modal cancels it instead of leaving a stray
// interval that keeps re-rendering the body in the background.
function stopSshdPoll() {
  if (_sshdPollTimer) { clearInterval(_sshdPollTimer); _sshdPollTimer = null; }
}

function renderSupportInactive() {
  stopSupportTimer();
  var ip = _cachedExternalIp || "loading…";
  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big">🛟</div>',
    '<h3 class="support-heading">Need help from Sovran Systems?</h3>',
    '<p class="support-desc">This will temporarily grant our support team SSH access to your machine so we can help diagnose and fix issues.</p>',
    '<div class="support-wallet-box support-wallet-protected">',
      '<div class="support-wallet-header"><span class="support-wallet-icon">✅</span><span class="support-wallet-title">SSH is On</span></div>',
      '<p class="support-wallet-desc">SSH remote access is enabled. No support session is active right now — Sovran Systems cannot connect unless you grant access below.</p>',
    '</div>',
    '<div class="support-wallet-box support-wallet-protected">',
      '<div class="support-wallet-header"><span class="support-wallet-icon">🔐</span><span class="support-wallet-title">Turn Off SSH</span></div>',
      '<p class="support-wallet-desc">You can turn SSH off at any time — you do not need an active support session to do so. This returns your machine to its default secure state.</p>',
      '<button class="btn support-btn-disable" id="btn-sshd-disable">Disable SSH</button>',
    '</div>',
    '<div class="support-info-box">',
      '<div class="support-info-row"><span class="support-info-label">Your IP</span><span class="support-info-value">' + escHtml(ip) + '</span></div>',
      '<div class="support-info-hint">This IP will be shared with Sovran Systems support</div>',
    '</div>',
    '<div class="support-wallet-box support-wallet-protected">',
      '<div class="support-wallet-header"><span class="support-wallet-icon">🔒</span><span class="support-wallet-title">Wallet Protection</span></div>',
      '<p class="support-wallet-desc">Wallet files (LND, Sparrow, Bisq) are <strong>protected by default</strong>. Support staff cannot access your private keys unless you explicitly grant access.</p>',
    '</div>',
    '<div class="support-steps"><div class="support-steps-title">What happens:</div><ol>',
      '<li>A restricted <code>sovran-support</code> user is created with limited access</li>',
      '<li>Support\'s SSH key is added only to that restricted account — not to root</li>',
      '<li>Wallet files are locked via access controls — not visible to support</li>',
      '<li>You control if and when wallet access is granted (time-limited)</li>',
      '<li>All session events are logged for your audit</li>',
      '<li>Access expires automatically after 24 hours</li>',
    '</ol></div>',
    '<div class="support-key-section">',
      '<label class="support-key-label" for="support-ssh-pubkey">',
        '<strong>Paste the support SSH public key provided by Sovran Systems:</strong>',
      '</label>',
      '<textarea id="support-ssh-pubkey" class="support-key-input" rows="3" ',
        'placeholder="ssh-ed25519 AAAA… support-session" ',
        'spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="off"></textarea>',
      '<p class="support-key-hint">',
        'The key must start with <code>ssh-ed25519</code> or <code>ecdsa-sha2-nistp256</code>. ',
        'Do not paste your own private key — only paste the one-time public key sent by Sovran Systems support.',
      '</p>',
    '</div>',
    '<button class="btn support-btn-enable" id="btn-support-enable">Enable Support Access</button>',
    '<p id="support-key-error" class="support-key-error" style="display:none;color:#c0392b;margin-top:8px;"></p>',
    '<p class="support-fine-print">You can revoke access at any time, and you can disable SSH above whenever you are done — no support session is required to turn SSH off.</p>',
    '</div>',
  ].join("");
  document.getElementById("btn-support-enable").addEventListener("click", enableSupport);
  document.getElementById("btn-sshd-disable").addEventListener("click", function() { disableSshd(); });
}

function renderSupportActive(status) {
  var ip = _cachedExternalIp || "loading…";
  var walletProtected = status && status.wallet_protected;
  var walletUnlocked  = status && status.wallet_unlocked;
  var unlockUntil     = status && status.wallet_unlocked_until_human ? status.wallet_unlocked_until_human : "";
  var protectedPaths  = (status && status.protected_paths && status.protected_paths.length)
    ? status.protected_paths : [];

  var walletSection;
  if (walletProtected) {
    if (walletUnlocked) {
      walletSection = [
        '<div class="support-wallet-box support-wallet-unlocked">',
          '<div class="support-wallet-header"><span class="support-wallet-icon">🔓</span><span class="support-wallet-title">Wallet Access: UNLOCKED</span></div>',
          status.wallet_relock_failed
            ? '<p class="support-wallet-desc">The wallet files could not be locked again. The Hub keeps trying. If this does not clear, end the support session.</p>'
            : '<p class="support-wallet-desc">You have granted support temporary access to wallet files' + (unlockUntil ? ' until <strong>' + escHtml(unlockUntil) + '</strong>' : '') + '.</p>',
          '<button class="btn support-btn-wallet-lock" id="btn-wallet-lock">Re-lock Wallet Now</button>',
        '</div>',
      ].join("");
    } else {
      var pathList = protectedPaths.length
        ? '<ul class="support-wallet-paths">' + protectedPaths.map(function(p){ return '<li>' + escHtml(p) + '</li>'; }).join("") + '</ul>'
        : '';
      walletSection = [
        '<div class="support-wallet-box support-wallet-protected">',
          '<div class="support-wallet-header"><span class="support-wallet-icon">🔒</span><span class="support-wallet-title">Wallet Files: Protected</span></div>',
          '<p class="support-wallet-desc">Support cannot access your wallet files. Grant temporary access only if needed for wallet troubleshooting.</p>',
          pathList,
          '<div class="support-wallet-unlock-row">',
            '<select id="wallet-unlock-duration" class="support-unlock-select">',
              '<option value="3600">1 hour</option>',
              '<option value="1800">30 minutes</option>',
              '<option value="7200">2 hours</option>',
            '</select>',
            '<button class="btn support-btn-wallet-unlock" id="btn-wallet-unlock">Grant Wallet Access</button>',
          '</div>',
        '</div>',
      ].join("");
    }
  } else {
    walletSection = [
      '<div class="support-wallet-box support-wallet-warning">',
        '<div class="support-wallet-header"><span class="support-wallet-icon">⚠️</span><span class="support-wallet-title">Wallet Protection Unavailable</span></div>',
        '<p class="support-wallet-desc">The restricted support user could not be created. Support is running with root access — wallet files may be accessible. End the session if you are concerned.</p>',
      '</div>',
    ].join("");
  }

  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big support-active-icon">🔓</div>',
    '<h3 class="support-heading support-active-heading">Support Access is Active</h3>',
    '<p class="support-active-note">Sovran Systems can currently connect to your machine via SSH.</p>',
    '<div class="support-info-box support-active-box">',
      '<div class="support-info-row"><span class="support-info-label">Your IP</span><span class="support-info-value">' + escHtml(ip) + '</span></div>',
      '<div class="support-info-row"><span class="support-info-label">Duration</span><span class="support-info-value" id="support-timer">…</span></div>',
    '</div>',
    walletSection,
    '<button class="btn support-btn-disable" id="btn-support-disable-sshd">End Session &amp; Disable SSH</button>',
    '<p class="support-fine-print">Disconnects support, removes the support key, re-locks wallet access, and turns SSH off — a full return to the default secure state.</p>',
    '<button class="btn support-btn-auditlog" id="btn-support-disable">End Support Session only (keep SSH on)</button>',
    '<p class="support-fine-print">Disconnects support, removes the support key and re-locks wallet access, but leaves SSH enabled so you can keep using it yourself.</p>',
    '<button class="btn support-btn-auditlog" id="btn-support-audit">View Audit Log</button>',
    '</div>',
    '<div id="support-audit-container" class="support-audit-container" style="display:none;"></div>',
  ].join("");

  document.getElementById("btn-support-disable-sshd").addEventListener("click", function() { disableSshd("btn-support-disable-sshd"); });
  document.getElementById("btn-support-disable").addEventListener("click", disableSupport);
  document.getElementById("btn-support-audit").addEventListener("click", toggleAuditLog);
  if (walletProtected && !walletUnlocked) {
    document.getElementById("btn-wallet-unlock").addEventListener("click", walletUnlock);
  }
  if (walletProtected && walletUnlocked) {
    document.getElementById("btn-wallet-lock").addEventListener("click", walletLock);
  }
  startSupportTimer();
  if (walletUnlocked) {
    startWalletUnlockTimer(status.wallet_unlocked_until || 0);
  }
}

function renderSupportRemoved(verified) {
  stopSupportTimer();
  stopWalletUnlockTimer();
  var icon = verified ? "✅" : "⚠️";
  var msg = verified ? "Support has been disconnected and the Sovran Systems SSH key has been completely removed from your machine. We no longer have any access." : "We could not confirm that support access has fully ended. To be sure, click Disable SSH below, then restart your computer.";
  var vclass = verified ? "verified-gone" : "verify-warning";
  var vlabel = verified ? "✓ Removed — No access" : "⚠ Not confirmed";
  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big">' + icon + '</div>',
    '<h3 class="support-heading">Support Session Ended</h3>',
    '<p class="support-desc">' + escHtml(msg) + '</p>',
    '<div class="support-verify-box"><span class="support-verify-label">SSH Key Status:</span><span class="support-verify-value ' + vclass + '">' + vlabel + '</span></div>',
    '<div class="support-wallet-box support-wallet-protected" style="margin-top:12px;">',
      '<div class="support-wallet-header"><span class="support-wallet-icon">🔐</span><span class="support-wallet-title">Disable SSH When Done</span></div>',
      '<p class="support-wallet-desc">SSH is still enabled on your machine. Click below to turn it off and return to the default secure state.</p>',
      '<button class="btn support-btn-disable" id="btn-sshd-disable">Disable SSH</button>',
    '</div>',
    '<button class="btn support-btn-done" id="btn-support-done">Done</button>',
    '</div>',
  ].join("");
  document.getElementById("btn-support-done").addEventListener("click", closeSupportModal);
  document.getElementById("btn-sshd-disable").addEventListener("click", function() { disableSshd(); });
}

async function enableSupport() {
  var btn = document.getElementById("btn-support-enable");
  var errEl = document.getElementById("support-key-error");
  var textarea = document.getElementById("support-ssh-pubkey");
  if (errEl) { errEl.style.display = "none"; errEl.textContent = ""; }

  var sshKey = textarea ? textarea.value.trim() : "";
  if (!sshKey) {
    if (errEl) { errEl.textContent = "Please paste the SSH public key provided by Sovran Systems support."; errEl.style.display = "block"; }
    return;
  }
  // Client-side pre-validation: key must start with a known algorithm prefix
  var validPrefixes = ["ssh-ed25519 ", "ecdsa-sha2-nistp256 ", "ecdsa-sha2-nistp384 ", "ecdsa-sha2-nistp521 ", "sk-ssh-ed25519@openssh.com "];
  var hasValidPrefix = validPrefixes.some(function(p) { return sshKey.startsWith(p); });
  if (!hasValidPrefix) {
    if (errEl) { errEl.textContent = "Invalid key format. The key must start with ssh-ed25519 or ecdsa-sha2-nistp256. Do not paste a private key."; errEl.style.display = "block"; }
    return;
  }
  if (sshKey.indexOf("\n") !== -1) {
    if (errEl) { errEl.textContent = "The key must be a single line. Please check the pasted value."; errEl.style.display = "block"; }
    return;
  }

  if (btn) { btn.disabled = true; btn.textContent = "Enabling…"; }
  try {
    await apiFetch("/api/support/enable", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ssh_public_key: sshKey }),
    });
    var status = await apiFetch("/api/support/status");
    _supportStatus = status;
    _supportEnabledAt = status.enabled_at;
    renderSupportActive(status);
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "Enable Support Access"; }
    var detail = (err && err.detail) ? err.detail : "Failed to enable support access. Please check the key and try again.";
    if (errEl) { errEl.textContent = detail; errEl.style.display = "block"; }
    else { alert(detail); }
  }
}

async function disableSupport() {
  var btn = document.getElementById("btn-support-disable");
  if (btn) { btn.disabled = true; btn.textContent = "Removing key…"; }
  try {
    var result = await apiFetch("/api/support/disable", { method: "POST" });
    renderSupportRemoved(result.verified);
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "End Support Session only (keep SSH on)"; }
    alert("Failed to disable support access. Please try again.");
  }
}

// Turn SSH off. This works from any screen where SSH is on, whether or not a
// support session is active — the user never needs to grant support access
// just to reach this control. The backend also revokes any active support
// session when sshd is disabled, so this is a complete return to the secure
// default. ``btnId`` is the id of the button that triggered the action.
async function disableSshd(btnId) {
  if (typeof _currentRole !== "undefined" && _currentRole === "desktop") return;
  var id = btnId || "btn-sshd-disable";
  var btn = document.getElementById(id);
  var originalLabel = btn ? btn.textContent : "Disable SSH";
  if (btn) { btn.disabled = true; btn.textContent = "Disabling SSH…"; }
  // Stop the session timers now: any active support session is being revoked
  // server-side, so the UI must not keep counting it down.
  stopSupportTimer();
  stopWalletUnlockTimer();
  try {
    await apiFetch("/api/features/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ feature: "sshd", enabled: false }),
    });
    _supportStatus = null;
    $supportBody.innerHTML = [
      '<div class="support-section">',
      '<div class="support-icon-big">⚙️</div>',
      '<h3 class="support-heading">Disabling SSH…</h3>',
      '<p class="support-desc">A system rebuild is in progress to turn off SSH. Any active support session is being ended. This may take a few minutes.</p>',
      '<p class="creds-loading" id="sshd-disable-status">Rebuilding system…</p>',
      '</div>',
    ].join("");
    pollForSshdDisabled();
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = originalLabel; }
    alert("Failed to disable SSH. Please try again.");
  }
}

function pollForSshdDisabled() {
  stopSshdPoll();
  var attempts = 0;
  var maxAttempts = 60; // 5 minutes (5s interval)
  _sshdPollTimer = setInterval(async function() {
    attempts++;
    try {
      var status = await apiFetch("/api/support/status");
      var el = document.getElementById("sshd-disable-status");
      if (!status.sshd_enabled) {
        stopSshdPoll();
        _supportStatus = status;
        $supportBody.innerHTML = [
          '<div class="support-section">',
          '<div class="support-icon-big">🔐</div>',
          '<h3 class="support-heading">SSH is Off</h3>',
          '<p class="support-desc">SSH has been disabled and any support access has been removed. Your machine is back to its default secure state.</p>',
          '<button class="btn support-btn-done" id="btn-support-done">Done</button>',
          '</div>',
        ].join("");
        document.getElementById("btn-support-done").addEventListener("click", closeSupportModal);
      } else if (attempts >= maxAttempts) {
        stopSshdPoll();
        if (el) el.textContent = "Rebuild is taking longer than expected. Please close this dialog and try again.";
      } else {
        if (el) el.textContent = "Rebuilding system… (" + attempts * 5 + "s)";
      }
    } catch (_) {}
  }, 5000);
}

async function walletUnlock() {
  var btn = document.getElementById("btn-wallet-unlock");
  var sel = document.getElementById("wallet-unlock-duration");
  var duration = sel ? parseInt(sel.value, 10) : 3600;
  if (btn) { btn.disabled = true; btn.textContent = "Unlocking…"; }
  try {
    var result = await apiFetch("/api/support/wallet-unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ duration: duration }),
    });
    var status = await apiFetch("/api/support/status");
    _supportStatus = status;
    renderSupportActive(status);
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "Grant Wallet Access"; }
    alert("Failed to unlock wallet access: " + (err.message || "Unknown error"));
  }
}

async function walletLock() {
  var btn = document.getElementById("btn-wallet-lock");
  if (btn) { btn.disabled = true; btn.textContent = "Locking…"; }
  try {
    await apiFetch("/api/support/wallet-lock", { method: "POST" });
    var status = await apiFetch("/api/support/status");
    _supportStatus = status;
    renderSupportActive(status);
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "Re-lock Wallet Now"; }
    alert("Failed to re-lock wallet: " + (err.message || "Unknown error"));
  }
}

async function toggleAuditLog() {
  var container = document.getElementById("support-audit-container");
  if (!container) return;
  if (container.style.display !== "none") {
    container.style.display = "none";
    return;
  }
  container.style.display = "block";
  container.innerHTML = '<p class="creds-loading">Loading audit log…</p>';
  try {
    var data = await apiFetch("/api/support/audit-log");
    if (!data.entries || data.entries.length === 0) {
      container.innerHTML = '<p class="support-audit-empty">No audit events recorded yet.</p>';
    } else {
      container.innerHTML = '<div class="support-audit-log">' +
        data.entries.map(function(e) { return '<div class="support-audit-entry">' + escHtml(e) + '</div>'; }).join("") +
        '</div>';
    }
  } catch (err) {
    container.innerHTML = '<p class="creds-empty">Could not load audit log.</p>';
  }
}

function startSupportTimer() {
  stopSupportTimer();
  updateSupportTimer();
  _supportTimerInt = setInterval(updateSupportTimer, SUPPORT_TIMER_INTERVAL);
}

function stopSupportTimer() {
  if (_supportTimerInt) { clearInterval(_supportTimerInt); _supportTimerInt = null; }
}

function updateSupportTimer() {
  var el = document.getElementById("support-timer");
  if (!el || !_supportEnabledAt) return;
  var elapsed = (Date.now() / 1000) - _supportEnabledAt;
  el.textContent = formatDuration(Math.max(0, elapsed));
}

function startWalletUnlockTimer(expiresAt) {
  stopWalletUnlockTimer();
  _walletUnlockTimerInt = setInterval(function() {
    if (Date.now() / 1000 >= expiresAt) {
      stopWalletUnlockTimer();
      // Refresh the support modal to show re-locked state
      apiFetch("/api/support/status").then(function(status) {
        _supportStatus = status;
        renderSupportActive(status);
      }).catch(function() {});
    }
  }, 10000);
}

function stopWalletUnlockTimer() {
  if (_walletUnlockTimerInt) { clearInterval(_walletUnlockTimerInt); _walletUnlockTimerInt = null; }
}

function closeSupportModal() {
  if ($supportModal) $supportModal.classList.remove("open");
  stopSupportTimer();
  stopWalletUnlockTimer();
  stopSshdPoll();
}

// ── Manual Backup modal ───────────────────────────────────────────

var _backupPollTimer = null;
var _backupLogOffset = 0;
var _selectedBackupTarget = "";
var _backupAccumulatedLog = "";
var _backupPendingCompletion = null;
var _detectedBackupDrives = [];

function isBackupModalActive() {
  if (!$supportModal || !$supportModal.classList.contains("open")) return false;
  var title = document.getElementById("support-modal-title");
  return !!(title && title.textContent === "Manual Backup");
}

function openBackupModal() {
  if (!$supportModal) return;
  $supportModal.classList.add("open");
  // This dialog is shared with Tech Support and Security, so reset its
  // heading and icon whenever Manual Backup opens.
  var title = document.getElementById("support-modal-title");
  if (title) title.textContent = "Manual Backup";
  var chip = document.getElementById("support-modal-chip");
  if (chip) {
    var use = chip.querySelector("use");
    if (use) use.setAttribute("href", "#g-box");
  }
  if (_backupPendingCompletion !== null) {
    var completedState = _backupPendingCompletion;
    _backupPendingCompletion = null;
    renderBackupDone(completedState === "success");
    return;
  }
  $supportBody.innerHTML = '<p class="creds-loading">Detecting external drives\u2026</p>';
  detectDrivesAndRender();
}

async function detectDrivesAndRender() {
  try {
    // Check whether a backup is already in progress
    var status = await apiFetch("/api/backup/status?offset=0");
    if (status.target) {
      _selectedBackupTarget = status.target;
    }
    if (status.running) {
      _backupLogOffset = status.offset || 0;
      _backupAccumulatedLog = status.log || "";
      if (!isBackupModalActive()) return;
      renderBackupRunning();
      if (_backupAccumulatedLog) {
        var logDiv = document.getElementById("backup-log");
        if (logDiv) { logDiv.textContent = _backupAccumulatedLog; logDiv.scrollTop = logDiv.scrollHeight; }
      }
      startBackupPoll();
      return;
    }
  } catch (_) {}

  try {
    var data = await apiFetch("/api/backup/drives");
    if (!isBackupModalActive()) return;
    renderBackupReady(data.drives || []);
  } catch (err) {
    if (!isBackupModalActive()) return;
    $supportBody.innerHTML = '<p class="creds-empty">Could not detect drives. Please try again.</p>';
  }
}

function updateDriveSelectionState() {
  var sel = document.getElementById("backup-drive-select");
  var btn = document.getElementById("btn-start-backup");
  var warnBox = document.getElementById("backup-fstype-warning");
  var warnText = document.getElementById("backup-fstype-warning-text");
  if (!sel || !btn) return;

  var selectedPath = sel.value || "";
  _selectedBackupTarget = selectedPath;
  var driveObj = null;
  for (var i = 0; i < _detectedBackupDrives.length; i++) {
    if (_detectedBackupDrives[i].path === selectedPath) {
      driveObj = _detectedBackupDrives[i];
      break;
    }
  }

  var fstype = driveObj && driveObj.fstype ? String(driveObj.fstype).toLowerCase() : "";
  var unsupported = (fstype !== "" && fstype !== "ext4");
  btn.disabled = unsupported;
  if (warnBox) {
    warnBox.style.display = unsupported ? "" : "none";
    if (unsupported && warnText) {
      warnText.textContent =
        "'" + (driveObj.name || selectedPath) + "' is formatted as " + fstype + ". " +
        "Manual Backup requires an ext4-formatted Linux drive so file permissions, ACLs, and links are preserved.";
    }
  }
}

function renderBackupReady(drives) {
  _detectedBackupDrives = drives || [];
  var driveSelector = "";
  if (drives.length > 0) {
    driveSelector = [
      '<label class="support-info-label" style="display:block;margin-bottom:6px;">Select drive:</label>',
      '<div style="display:flex;gap:8px;align-items:center;margin-bottom:14px;">',
        '<select id="backup-drive-select" class="support-unlock-select" style="flex:1;">',
    ].join("");
    for (var i = 0; i < drives.length; i++) {
      var d = drives[i];
      var fsTag = d.fstype ? " (" + escHtml(d.fstype) + ")" : "";
      driveSelector += '<option value="' + escHtml(d.path) + '">' +
        escHtml(d.name) + ' \u2014 ' + d.free_gb + ' GB free / ' + d.total_gb + ' GB total' + fsTag +
        '</option>';
    }
    driveSelector += '</select>';
    driveSelector += '<button class="btn support-btn-auditlog" id="btn-backup-refresh" style="white-space:nowrap;">&#x21bb; Refresh</button>';
    driveSelector += '</div>';
    driveSelector += [
      '<div class="support-wallet-box support-wallet-warning" id="backup-fstype-warning" style="display:none;margin-bottom:14px;">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon">\u26a0\ufe0f</span>',
          '<span class="support-wallet-title">Unsupported Drive Format</span>',
        '</div>',
        '<p class="support-wallet-desc" id="backup-fstype-warning-text"></p>',
      '</div>',
    ].join("");
    driveSelector += '<button class="btn support-btn-enable" id="btn-start-backup">Start Backup</button>';
  } else {
    driveSelector = [
      '<div class="support-wallet-box support-wallet-warning">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon">\u26a0\ufe0f</span>',
          '<span class="support-wallet-title">No External Drive Detected</span>',
        '</div>',
        '<p class="support-wallet-desc">',
          'No USB drive was found under /run/media/. ',
          'Make sure the drive is plugged in and mounted, then click Refresh.',
        '</p>',
      '</div>',
      '<button class="btn support-btn-auditlog" id="btn-backup-refresh">&#x21bb; Refresh</button>',
    ].join("");
  }

  // ── Role-aware backup description ─────────────────────────────
  // Desktop Only systems run no server or Bitcoin services and have no
  // internal second drive, so the backup mirrors only the NixOS configuration
  // and home directory. nix-bitcoin secrets, database dumps, and /var/lib
  // service data apply only to the Node and Server + Desktop roles.
  var isDesktopOnly = (_currentRole === "desktop");

  var introHtml;
  if (isDesktopOnly) {
    introHtml = [
      '<div class="support-wallet-box support-wallet-protected" style="margin-bottom:16px;">',
        '<p class="support-wallet-desc">',
          'This manual backup lets you create a copy of your system on an external USB drive \u2014 ',
          'storing your data in a second location, outside the computer, for maximum protection ',
          'against hardware failure or physical damage.',
        '</p>',
      '</div>',
    ].join("");
  } else {
    introHtml = [
      '<div class="support-wallet-box support-wallet-protected" style="margin-bottom:16px;">',
        '<p class="support-wallet-desc">',
          'Your Sovran Pro already backs up your data automatically to its internal second drive. ',
          'This manual backup lets you create an additional copy on an external USB drive \u2014 ',
          'storing your data in a third location, outside the computer, for maximum protection ',
          'against hardware failure or physical damage.',
        '</p>',
      '</div>',
    ].join("");
  }

  var backupItemsHtml;
  if (isDesktopOnly) {
    backupItemsHtml = [
      '<li>NixOS configuration (<code>/etc/nixos</code>)</li>',
      '<li>Home directory (<code>/home</code>)</li>',
    ].join("");
  } else {
    backupItemsHtml = [
      '<li>NixOS configuration (<code>/etc/nixos</code>)</li>',
      '<li>nix-bitcoin secrets (<code>/etc/nix-bitcoin-secrets</code>)</li>',
      '<li>Application databases \u2014 PostgreSQL &amp; MariaDB SQL dumps (<code>databases/</code>, when active)</li>',
      '<li>Home directory (<code>/home</code>)</li>',
      '<li>System service data (<code>/var/lib</code>) \u2014 excluding raw database files and blockchain data</li>',
    ].join("");
  }

  var dbNoteHtml = "";
  if (!isDesktopOnly) {
    dbNoteHtml = [
      '<div class="support-wallet-box support-wallet-warning">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon">\u2139\ufe0f</span>',
          '<span class="support-wallet-title">Databases &amp; Blockchain Data</span>',
        '</div>',
        '<p class="support-wallet-desc">Active PostgreSQL and MariaDB databases (Nextcloud, Matrix, BTCPay Server, WordPress) are exported automatically as SQL dumps under <code>current/databases/</code>. Bitcoin blockchain and Electrs index data are excluded because they already live on the internal second drive and can be reconstructed.</p>',
      '</div>',
    ].join("");
  }

  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big">\ud83d\udcbe</div>',
    '<h3 class="support-heading">Manual Backup</h3>',

    introHtml,

    '<div class="support-steps">',
      '<div class="support-steps-title">Requirements</div>',
      '<ol class="support-backup-steps">',
        '<li>USB hard drive plugged into one of the open USB ports on your Sovran Pro</li>',
        '<li>Enough free space for your data (the backup checks this before starting)</li>',
        '<li>Drive must be formatted as <strong>ext4</strong> (a Linux filesystem). Drives with exFAT, FAT32, or NTFS are not supported. To format a drive as ext4, use a Linux tool such as GParted or <code>mkfs.ext4</code> \u2014 note that formatting erases all data on the drive.</li>',
        '<li>The drive is intended for Linux/Sovran recovery. It may not be directly readable by Windows or macOS without additional software.</li>',
      '</ol>',
    '</div>',

    '<div class="support-steps">',
      '<div class="support-steps-title">What gets backed up</div>',
      '<ol class="support-backup-steps">',
        backupItemsHtml,
      '</ol>',
    '</div>',

    dbNoteHtml,

    '<div class="support-wallet-box support-wallet-protected">',
      '<div class="support-wallet-header">',
        '<span class="support-wallet-icon">\u23f1\ufe0f</span>',
        '<span class="support-wallet-title">Time Estimate</span>',
      '</div>',
      '<p class="support-wallet-desc">The first backup may take a while depending on how much data you have. Later backups are much faster because only changed or new files are copied. Files are stored directly on the drive and can be browsed without any special software.</p>',
    '</div>',

    driveSelector,
    '</div>',
  ].join("");

  if (drives.length > 0) {
    var selectEl = document.getElementById("backup-drive-select");
    if (selectEl) {
      selectEl.addEventListener("change", updateDriveSelectionState);
    }
    updateDriveSelectionState();
    document.getElementById("btn-start-backup").addEventListener("click", startBackup);
    document.getElementById("btn-backup-refresh").addEventListener("click", function() {
      $supportBody.innerHTML = '<p class="creds-loading">Scanning for external drives\u2026</p>';
      detectDrivesAndRender();
    });
  } else {
    document.getElementById("btn-backup-refresh").addEventListener("click", function() {
      $supportBody.innerHTML = '<p class="creds-loading">Scanning for external drives\u2026</p>';
      detectDrivesAndRender();
    });
  }
}

async function startBackup() {
  var btn = document.getElementById("btn-start-backup");
  if (btn) { btn.disabled = true; btn.textContent = "Starting\u2026"; }
  var sel = document.getElementById("backup-drive-select");
  var target = sel ? sel.value : "";
  try {
    _backupLogOffset = 0;
    _backupAccumulatedLog = "";
    _backupPendingCompletion = null;
    var res = await apiFetch("/api/backup/run" + (target ? "?target=" + encodeURIComponent(target) : ""), { method: "POST" });
    _selectedBackupTarget = (res && res.target) ? res.target : target;
    renderBackupRunning();
    startBackupPoll();
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = "Start Backup"; }
    alert("Failed to start backup: " + (err.message || "Unknown error"));
  }
}

function renderBackupRunning() {
  $supportBody.innerHTML = [
    '<div class="support-section">',
    '<div class="support-icon-big support-active-icon">\ud83d\udcbe</div>',
    '<h3 class="support-heading support-active-heading">Backup In Progress</h3>',
    '<div class="support-wallet-box support-wallet-warning">',
      '<div class="support-wallet-header">',
        '<span class="support-wallet-icon">\u26a0\ufe0f</span>',
        '<span class="support-wallet-title">Do Not Unplug</span>',
      '</div>',
      '<p class="support-wallet-desc">Do not remove the USB drive while the backup is running. This could corrupt the backup and your drive.</p>',
    '</div>',
    '<div class="modal-log" id="backup-log" style="text-align:left;"></div>',
    '</div>',
  ].join("");
}

function startBackupPoll() {
  stopBackupPoll();
  _backupPollTimer = setInterval(pollBackupStatus, 2000);
  pollBackupStatus();
}

function stopBackupPoll() {
  if (_backupPollTimer) { clearInterval(_backupPollTimer); _backupPollTimer = null; }
}

async function pollBackupStatus() {
  try {
    var data = await apiFetch("/api/backup/status?offset=" + _backupLogOffset);
    if (data.target) {
      _selectedBackupTarget = data.target;
    }
    if (data.log) {
      _backupAccumulatedLog += data.log;
      if (isBackupModalActive()) {
        var logDiv = document.getElementById("backup-log");
        if (logDiv) {
          logDiv.insertAdjacentText("beforeend", data.log);
          logDiv.scrollTop = logDiv.scrollHeight;
        }
      }
    }
    _backupLogOffset = data.offset;
    const result = (data.result || "").toLowerCase();
    if (result === "success" || result === "failed") {
      stopBackupPoll();
      if (isBackupModalActive()) {
        _backupPendingCompletion = null;
        renderBackupDone(result === "success");
      } else {
        _backupPendingCompletion = result;
      }
    }
  } catch (_) {}
}

async function ejectBackupDrive() {
  var btn = document.getElementById("btn-eject-backup-drive");
  var ejectBox = document.getElementById("backup-eject-box");
  var ejectIcon = document.getElementById("backup-eject-icon");
  var ejectTitle = document.getElementById("backup-eject-title");
  var ejectDesc = document.getElementById("backup-eject-desc");
  var feedbackBox = document.getElementById("backup-eject-feedback");
  var feedbackText = document.getElementById("backup-eject-feedback-text");

  if (btn) {
    btn.disabled = true;
    btn.textContent = "Flushing & Ejecting\u2026";
  }
  if (feedbackBox) feedbackBox.style.display = "none";

  try {
    var res = await apiFetch("/api/backup/eject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: _selectedBackupTarget || "" }),
    });
    if (ejectBox) {
      ejectBox.classList.remove("support-wallet-warning");
      ejectBox.classList.add("support-wallet-protected");
    }
    if (ejectIcon) ejectIcon.textContent = "\u2705";
    if (ejectTitle) ejectTitle.textContent = "Safe to Unplug";
    if (ejectDesc) {
      ejectDesc.textContent = (res && res.message)
        ? res.message
        : "Drive safely unmounted. You can unplug it now.";
    }
    if (btn) {
      btn.disabled = true;
      btn.textContent = "\u2713 Drive Safely Ejected";
    }
  } catch (err) {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "\u23cf Safely Eject Drive";
    }
    if (feedbackBox && feedbackText) {
      feedbackText.textContent = err.message || "Could not eject drive. Make sure no Files window is open on the drive and try again.";
      feedbackBox.style.display = "";
    }
  }
}

function renderBackupDone(success) {
  var logDiv = document.getElementById("backup-log");
  var logContent = _backupAccumulatedLog || (logDiv ? logDiv.textContent : "");

  if (success) {
    $supportBody.innerHTML = [
      '<div class="support-section">',
      '<div class="support-icon-big">\u2705</div>',
      '<h3 class="support-heading">All Finished!</h3>',
      '<div class="support-wallet-box support-wallet-protected" id="backup-eject-box">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon" id="backup-eject-icon">\u23cf\ufe0f</span>',
          '<span class="support-wallet-title" id="backup-eject-title">Safely Eject Your Drive</span>',
        '</div>',
        '<p class="support-wallet-desc" id="backup-eject-desc">Click <strong>Safely Eject Drive</strong> below and wait for confirmation before unplugging the USB cable from your Sovran Pro.</p>',
      '</div>',
      '<div class="support-wallet-box support-wallet-warning" id="backup-eject-feedback" style="display:none;margin-bottom:12px;">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon">\u26a0\ufe0f</span>',
          '<span class="support-wallet-title">Drive Busy</span>',
        '</div>',
        '<p class="support-wallet-desc" id="backup-eject-feedback-text"></p>',
      '</div>',
      '<button class="btn support-btn-enable" id="btn-eject-backup-drive" style="margin-bottom:12px;">\u23cf Safely Eject Drive</button>',
      '<div class="modal-log" id="backup-log-done" style="text-align:left;"></div>',
      '<button class="btn support-btn-done" id="btn-backup-close">Close</button>',
      '</div>',
    ].join("");
    var doneLog = document.getElementById("backup-log-done");
    if (doneLog) { doneLog.textContent = logContent; doneLog.scrollTop = doneLog.scrollHeight; }
    var ejectBtn = document.getElementById("btn-eject-backup-drive");
    if (ejectBtn) ejectBtn.addEventListener("click", ejectBackupDrive);
  } else {
    $supportBody.innerHTML = [
      '<div class="support-section">',
      '<div class="support-icon-big">\u26a0\ufe0f</div>',
      '<h3 class="support-heading">Backup Failed</h3>',
      '<p class="support-desc">The backup did not complete successfully. Please check that the USB drive is still connected, has enough free space, and is formatted as ext4. Then try again.</p>',
      '<div class="support-wallet-box support-wallet-warning" id="backup-eject-feedback" style="display:none;margin-bottom:12px;">',
        '<div class="support-wallet-header">',
          '<span class="support-wallet-icon">\u26a0\ufe0f</span>',
          '<span class="support-wallet-title">Drive Busy</span>',
        '</div>',
        '<p class="support-wallet-desc" id="backup-eject-feedback-text"></p>',
      '</div>',
      '<div class="modal-log" id="backup-log-fail" style="text-align:left;"></div>',
      '<div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;">',
        '<button class="btn support-btn-auditlog" id="btn-eject-backup-drive">\u23cf Safely Eject Drive</button>',
        '<button class="btn support-btn-done" id="btn-backup-close">Close</button>',
      '</div>',
      '</div>',
    ].join("");
    var failLog = document.getElementById("backup-log-fail");
    if (failLog) { failLog.textContent = logContent; failLog.scrollTop = failLog.scrollHeight; }
    var failEjectBtn = document.getElementById("btn-eject-backup-drive");
    if (failEjectBtn) failEjectBtn.addEventListener("click", ejectBackupDrive);
  }
  document.getElementById("btn-backup-close").addEventListener("click", closeSupportModal);
}
