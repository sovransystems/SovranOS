"""Services dashboard, service detail, credentials, Bitcoin sync & restart router."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from .. import systemctl as sysctl
from ..security_helpers import _hex_to_npub

logger = logging.getLogger(__name__)
router = APIRouter()

_srv: Any = None


def bind(server_module: Any) -> APIRouter:
    """Bind the router to the owning server module and return the router."""
    global _srv
    _srv = server_module
    return router


@router.get("/api/bitcoin/sync")
async def api_bitcoin_sync():
    """Return Bitcoin blockchain sync status directly from bitcoin-cli."""
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(None, _srv._get_bitcoin_sync_info)
    if info is None:
        return JSONResponse(
            status_code=503,
            content={"error": "bitcoin-cli unavailable or bitcoind not running"},
        )
    return {
        "blocks": info.get("blocks", 0),
        "headers": info.get("headers", 0),
        "verificationprogress": info.get("verificationprogress", 0),
        "initialblockdownload": info.get("initialblockdownload", False),
    }


@router.get("/api/bitcoin/version")
async def api_bitcoin_version():
    """Return the version string of the active bitcoind implementation."""
    loop = asyncio.get_event_loop()
    raw_ver = await loop.run_in_executor(None, _srv._get_bitcoind_version)
    if raw_ver is None:
        return JSONResponse(
            status_code=503,
            content={"error": "bitcoind --version failed or bitcoind not on PATH"},
        )
    return {
        "version": _srv._format_bitcoin_version(raw_ver),
        "raw_version": raw_ver,
    }


# A busy Bitcoin node or a slow DNS server can take seconds to answer. The
# dashboard must not wait for them: it shows the last known answer, and the
# next refresh (every 5 seconds) picks up the new one.
_SLOW_PROBE_WAIT = 0.4  # seconds
_running_probes: dict[Any, asyncio.Future] = {}


async def _quick_answer(key: Any, last_known: Any, func, *args) -> Any:
    """Return func(*args) if it is quick, otherwise *last_known*.

    A slow call keeps running and fills its own cache. While it runs, later
    requests join it instead of tying up another worker thread.
    """
    loop = asyncio.get_running_loop()
    probe = _running_probes.get(key)
    if probe is None or probe.done() or probe.get_loop() is not loop:
        probe = loop.run_in_executor(None, func, *args)
        probe.add_done_callback(lambda p: p.cancelled() or p.exception())
        _running_probes[key] = probe
    await asyncio.wait({probe}, timeout=_SLOW_PROBE_WAIT)
    if probe.done() and not probe.cancelled() and probe.exception() is None:
        return probe.result()
    return last_known


@router.get("/api/services")
async def api_services():
    started_at = time.monotonic()
    cfg = _srv.load_config()
    services = cfg.get("services", [])

    unit_to_feature = {
        unit: feat_id
        for feat_id, unit in _srv.FEATURE_SERVICE_MAP.items()
        if unit is not None
    }

    loop = asyncio.get_event_loop()
    overrides, *_ = await loop.run_in_executor(None, _srv._read_hub_overrides)
    effective_entries: list[tuple[dict, bool]] = []
    active_units_by_scope: dict[str, list[str]] = {}
    domain_names: set[str] = set()
    for entry in services:
        unit = entry.get("unit", "")
        scope = entry.get("type", "system")
        icon = entry.get("icon", "")
        enabled = entry.get("enabled", True)

        feat_id = unit_to_feature.get(unit)
        if feat_id is None:
            feat_id = _srv.FEATURE_ICON_MAP.get(icon)
        if feat_id is not None and feat_id in overrides:
            enabled = overrides[feat_id]

        effective_entries.append((entry, enabled))
        if enabled and unit:
            active_units_by_scope.setdefault(scope, []).append(unit)

        if enabled:
            domain_key = _srv.SERVICE_DOMAIN_MAP.get(unit)
            if domain_key:
                domain_path = os.path.join(_srv.DOMAINS_DIR, domain_key)
                try:
                    with open(domain_path, "r") as f:
                        domain = f.read(512).strip()
                    if domain:
                        domain_names.add(domain)
                except OSError:
                    pass

    async def resolve_domain(domain: str) -> tuple[str, list[str] | None]:
        last_known = _srv._domain_dns_cache.get(domain, (0.0, None))[1]
        return domain, await _quick_answer(
            ("dns", domain), last_known, _srv._resolve_all_addresses_cached, domain
        )

    active_states_future = loop.run_in_executor(
        None, sysctl.active_states, active_units_by_scope
    )
    port_states_future = asyncio.gather(
        loop.run_in_executor(None, _srv._get_listening_ports_cached),
        loop.run_in_executor(None, _srv._get_firewall_allowed_ports_cached),
    )
    dns_states_future = asyncio.gather(
        *(resolve_domain(domain) for domain in sorted(domain_names))
    )
    has_enabled_bitcoin = any(
        entry.get("unit") == "bitcoind.service" and enabled
        for entry, enabled in effective_entries
    )
    bitcoin_sync_future = (
        _quick_answer(
            "bitcoin-sync", _srv._btc_sync_cache[1], _srv._get_bitcoin_sync_info
        )
        if has_enabled_bitcoin
        else asyncio.sleep(0, result=None)
    )
    (
        active_states,
        port_states,
        dns_states,
        bitcoin_sync_info,
    ) = await asyncio.gather(
        active_states_future,
        port_states_future,
        dns_states_future,
        bitcoin_sync_future,
    )
    listening_ports, firewall_ports = port_states
    resolved_domains = dict(dns_states)

    async def get_status(item: tuple[dict, bool]):
        entry, enabled = item
        unit = entry.get("unit", "")
        scope = entry.get("type", "system")
        icon = entry.get("icon", "")

        status = active_states.get((scope, unit), "unknown") if enabled else "disabled"
        creds = entry.get("credentials", [])
        has_credentials = len(creds) > 0
        port_requirements = _srv.SERVICE_PORT_REQUIREMENTS.get(unit, [])

        domain_key = _srv.SERVICE_DOMAIN_MAP.get(unit)
        needs_domain = domain_key is not None
        domain: str | None = None
        if domain_key:
            domain_path = os.path.join(_srv.DOMAINS_DIR, domain_key)
            try:
                with open(domain_path, "r") as f:
                    val = f.read(512).strip()
                    domain = val if val else None
            except OSError:
                domain = None
        cached_reachable: bool | None = None
        domain_reachability = None
        if needs_domain and domain and enabled:
            cached_reachable = _srv._is_domain_reachable_cached(domain)
            if cached_reachable is None:
                domain_reachability = "checking"
            elif cached_reachable:
                domain_reachability = "reachable"
            else:
                domain_reachability = "unreachable"

        health_port_requirements = (
            [] if unit in _srv.ROUTER_FORWARD_ONLY_UNITS else list(port_requirements)
        )
        if needs_domain:
            health_port_requirements = [
                {"port": "80", "protocol": "TCP"},
                {"port": "443", "protocol": "TCP"},
                *health_port_requirements,
            ]
        has_port_issues = False
        if health_port_requirements:
            for p in health_port_requirements:
                ps = _srv._check_port_status(
                    str(p.get("port", "")),
                    str(p.get("protocol", "TCP")),
                    listening_ports,
                    firewall_ports,
                )
                if ps == "closed":
                    has_port_issues = True
                    break
        has_domain_issues = False
        if needs_domain and domain and enabled:
            addrs = resolved_domains.get(domain)
            dns_ok = True
            if addrs is not None:
                if not addrs:
                    dns_ok = False
                elif all(_srv._is_loopback_address(a) for a in addrs):
                    dns_ok = True
                elif (
                    _srv._cached_external_ip != "unavailable"
                    and not any(a == _srv._cached_external_ip for a in addrs)
                ):
                    dns_ok = False

            if not dns_ok or cached_reachable is False:
                has_domain_issues = True

        sync_progress: float | None = None
        sync_blocks: int | None = None
        sync_headers: int | None = None
        sync_ibd: bool | None = None
        if not enabled:
            health = "disabled"
        elif status == "active":
            if has_port_issues or has_domain_issues:
                health = "needs_attention"
            else:
                if needs_domain and domain:
                    health = "checking_reachability" if cached_reachable is None else "healthy"
                else:
                    health = "healthy"
            if unit == "bitcoind.service" and enabled:
                if bitcoin_sync_info and bitcoin_sync_info.get("initialblockdownload"):
                    health = "syncing"
                    sync_progress = bitcoin_sync_info.get("verificationprogress", 0)
                    sync_blocks = bitcoin_sync_info.get("blocks", 0)
                    sync_headers = bitcoin_sync_info.get("headers", 0)
                    sync_ibd = True
        elif status == "inactive":
            if has_port_issues or has_domain_issues:
                health = "needs_attention"
            elif needs_domain and domain:
                health = "checking_reachability" if cached_reachable is None else "inactive"
            else:
                health = "inactive"
        elif status == "failed":
            health = "failed"
        else:
            health = status

        service_data: dict = {
            "name": entry.get("name", ""),
            "unit": unit,
            "type": scope,
            "icon": icon,
            "enabled": enabled,
            "category": entry.get("category", "other"),
            "status": status,
            "health": health,
            "has_credentials": has_credentials,
            "port_requirements": port_requirements,
            "needs_domain": needs_domain,
            "domain": domain,
            "domain_reachability": domain_reachability,
        }
        if sync_ibd is not None:
            service_data["sync_ibd"] = sync_ibd
            service_data["sync_progress"] = sync_progress
            service_data["sync_blocks"] = sync_blocks
            service_data["sync_headers"] = sync_headers
        if unit == "bitcoind.service" and enabled:
            raw_ver = await loop.run_in_executor(None, _srv._get_bitcoind_version)
            if raw_ver is not None:
                btc_ver = _srv._format_bitcoin_version(raw_ver)
                service_data["bitcoin_version"] = btc_ver
                service_data["version"] = btc_ver
        if enabled and unit and "version" not in service_data:
            ver = await loop.run_in_executor(None, _srv._get_service_version, unit)
            if ver is not None:
                service_data["version"] = ver
        return service_data

    results = await asyncio.gather(*[get_status(item) for item in effective_entries])
    elapsed = time.monotonic() - started_at
    logger.info("/api/services: %d services in %.3fs", len(results), elapsed)
    return list(results)


@router.get("/api/credentials/{unit}")
async def api_credentials(unit: str):
    """Return resolved credentials for a given service unit."""
    cfg = _srv.load_config()
    services = cfg.get("services", [])

    entry = None
    for s in services:
        if s.get("unit") == unit:
            creds = s.get("credentials", [])
            if creds:
                entry = s
                break

    if not entry:
        raise HTTPException(status_code=404, detail="No credentials for this service")

    loop = asyncio.get_event_loop()
    resolved = []
    for cred in entry.get("credentials", []):
        result = await loop.run_in_executor(None, _srv._resolve_credential, cred)
        if result:
            resolved.append(result)

    return {
        "name": entry.get("name", ""),
        "credentials": resolved,
    }


@router.get("/api/service-detail/{unit}")
async def api_service_detail(unit: str, icon: str | None = None):
    """Return comprehensive details for a single service in one API call."""
    cfg = _srv.load_config()
    services = cfg.get("services", [])

    unit_to_feature = {
        u: feat_id
        for feat_id, u in _srv.FEATURE_SERVICE_MAP.items()
        if u is not None
    }

    loop = asyncio.get_event_loop()
    overrides, nostr_pubkey, *_ = await loop.run_in_executor(None, _srv._read_hub_overrides)

    entry = None
    if icon:
        entry = next((s for s in services if s.get("unit") == unit and s.get("icon") == icon), None)
    if entry is None:
        entry = next((s for s in services if s.get("unit") == unit), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="Service not found")

    icon = entry.get("icon", "")
    enabled = entry.get("enabled", True)

    feat_id = unit_to_feature.get(unit)
    if feat_id is None:
        feat_id = _srv.FEATURE_ICON_MAP.get(icon)
    if feat_id is not None and feat_id in overrides:
        enabled = overrides[feat_id]

    if enabled:
        status = await loop.run_in_executor(
            None, lambda: sysctl.is_active(unit, entry.get("type", "system"))
        )
    else:
        status = "disabled"

    creds_list = entry.get("credentials", [])
    has_credentials = len(creds_list) > 0
    resolved_creds: list[dict] = []
    if has_credentials:
        for cred in creds_list:
            result = await loop.run_in_executor(None, _srv._resolve_credential, cred)
            if result:
                resolved_creds.append(result)

    domain_key = _srv.SERVICE_DOMAIN_MAP.get(unit)
    needs_domain = domain_key is not None
    domain: str | None = None
    if domain_key:
        domain_path = os.path.join(_srv.DOMAINS_DIR, domain_key)
        try:
            with open(domain_path, "r") as f:
                val = f.read(512).strip()
                domain = val if val else None
        except OSError:
            domain = None

    internal_ip = await loop.run_in_executor(None, _srv._get_internal_ip)
    external_ip = _srv._cached_external_ip
    _srv._save_internal_ip(internal_ip)

    domain_status: dict | None = None
    domain_reachable: dict | None = None
    domain_check_steps: list[dict] = []
    has_domain_issues = False
    if needs_domain:
        cached_domain_reachability = (
            _srv._get_domain_reachability_cached(domain) if domain else None
        )
        domain_eval = await loop.run_in_executor(
            None,
            _srv._evaluate_domain_checklist,
            domain,
            external_ip,
            internal_ip,
            cached_domain_reachability,
            True,
        )
        domain_status = domain_eval.get("domain_status")
        domain_reachable = domain_eval.get("domain_reachable")
        domain_check_steps = domain_eval.get("domain_check_steps", [])
        has_domain_issues = bool(domain_eval.get("has_issues"))

    port_requirements = _srv.SERVICE_PORT_REQUIREMENTS.get(unit, [])
    router_forward_only = unit in _srv.ROUTER_FORWARD_ONLY_UNITS
    port_statuses: list[dict] = []
    if port_requirements and not router_forward_only:
        listening, allowed = await asyncio.gather(
            loop.run_in_executor(None, _srv._get_listening_ports),
            loop.run_in_executor(None, _srv._get_firewall_allowed_ports),
        )
        for p in port_requirements:
            port_str = str(p.get("port", ""))
            protocol = str(p.get("protocol", "TCP"))
            ps = _srv._check_port_status(port_str, protocol, listening, allowed)
            port_statuses.append({
                "port": port_str,
                "protocol": protocol,
                "status": ps,
                "description": p.get("description", ""),
            })
    router_ports = (
        [
            {
                "port": str(p.get("port", "")),
                "protocol": str(p.get("protocol", "TCP")),
                "description": p.get("description", ""),
            }
            for p in port_requirements
        ]
        if router_forward_only
        else []
    )

    sync_progress: float | None = None
    sync_blocks: int | None = None
    sync_headers: int | None = None
    sync_ibd: bool | None = None
    if not enabled:
        health = "disabled"
    elif status == "active":
        has_port_issues = any(p["status"] == "closed" for p in port_statuses)
        health = "needs_attention" if (has_port_issues or has_domain_issues) else "healthy"
        if unit == "bitcoind.service" and enabled:
            sync = await loop.run_in_executor(None, _srv._get_bitcoin_sync_info)
            if sync and sync.get("initialblockdownload"):
                health = "syncing"
                sync_progress = sync.get("verificationprogress", 0)
                sync_blocks = sync.get("blocks", 0)
                sync_headers = sync.get("headers", 0)
                sync_ibd = True
    elif status == "inactive":
        has_port_issues = any(p["status"] == "closed" for p in port_statuses) if port_statuses else False
        health = "needs_attention" if (has_domain_issues or has_port_issues) else "inactive"
    elif status == "failed":
        health = "failed"
    else:
        health = status

    feature_entry: dict | None = None
    if feat_id is not None:
        feat_meta = next((f for f in _srv.FEATURE_REGISTRY if f["id"] == feat_id), None)
        if feat_meta is not None:
            domain_name_feat = feat_meta.get("domain_name")
            domain_configured = True
            if domain_name_feat:
                domain_path_feat = os.path.join(_srv.DOMAINS_DIR, domain_name_feat)
                try:
                    with open(domain_path_feat, "r") as f:
                        domain_configured = bool(f.read(256).strip())
                except OSError:
                    domain_configured = False
            extra_fields = []
            for ef in feat_meta.get("extra_fields", []):
                ef_copy = dict(ef)
                if ef["id"] == "nostr_pubkey":
                    ef_copy["current_value"] = _hex_to_npub(nostr_pubkey or "") or nostr_pubkey or ""
                extra_fields.append(ef_copy)
            feature_entry = {
                "id": feat_id,
                "name": feat_meta["name"],
                "description": feat_meta["description"],
                "category": feat_meta["category"],
                "enabled": enabled,
                "needs_domain": feat_meta.get("needs_domain", False),
                "domain_configured": domain_configured,
                "domain_name": domain_name_feat,
                "needs_ddns": feat_meta.get("needs_ddns", False),
                "extra_fields": extra_fields,
                "conflicts_with": feat_meta.get("conflicts_with", []),
                "port_requirements": feat_meta.get("port_requirements", []),
            }

    related_features: list[dict] = []
    if icon == "bitcoin-core":
        related_id = "bitcoin-tor-gossip"
        related_meta = next((f for f in _srv.FEATURE_REGISTRY if f["id"] == related_id), None)
        if related_meta is not None:
            if related_id in overrides:
                related_enabled = bool(overrides[related_id])
            else:
                config_state = _srv._is_feature_enabled_in_config(related_id)
                related_enabled = bool(config_state) if config_state is not None else False
            related_features.append({
                "id": related_id,
                "name": related_meta["name"],
                "description": related_meta["description"],
                "details": related_meta.get("details", []),
                "category": related_meta["category"],
                "enabled": related_enabled,
                "available": bool(enabled),
                "needs_domain": False,
                "domain_configured": True,
                "domain_name": None,
                "needs_ddns": False,
                "extra_fields": [],
                "conflicts_with": related_meta.get("conflicts_with", []),
                "requires": related_meta.get("requires", []),
                "port_requirements": [],
            })

    service_detail: dict = {
        "name": entry.get("name", ""),
        "unit": unit,
        "icon": icon,
        "status": status,
        "health": health,
        "enabled": enabled,
        "description": _srv.SERVICE_DESCRIPTIONS.get(unit, ""),
        "has_credentials": has_credentials and bool(resolved_creds),
        "credentials": resolved_creds,
        "needs_domain": needs_domain,
        "domain": domain,
        "domain_name": domain_key,
        "domain_status": domain_status,
        "domain_reachable": domain_reachable,
        "domain_check_steps": domain_check_steps,
        "port_requirements": port_requirements,
        "port_statuses": port_statuses,
        "router_ports": router_ports,
        "external_ip": external_ip,
        "internal_ip": internal_ip,
        "feature": feature_entry,
        "related_features": related_features,
    }
    if sync_ibd is not None:
        service_detail["sync_ibd"] = sync_ibd
        service_detail["sync_progress"] = sync_progress
        service_detail["sync_blocks"] = sync_blocks
        service_detail["sync_headers"] = sync_headers
    if unit == "bitcoind.service" and enabled:
        raw_ver = await loop.run_in_executor(None, _srv._get_bitcoind_version)
        if raw_ver is not None:
            btc_ver = _srv._format_bitcoin_version(raw_ver)
            service_detail["bitcoin_version"] = btc_ver
            service_detail["version"] = btc_ver
    if enabled and unit and "version" not in service_detail:
        ver = await loop.run_in_executor(None, _srv._get_service_version, unit)
        if ver is not None:
            service_detail["version"] = ver
    return service_detail


@router.post("/api/service/{unit}/restart")
async def api_service_restart(unit: str):
    cfg = _srv.load_config()
    services = cfg.get("services", [])
    allowed_units = {
        str(s.get("unit", "")).strip()
        for s in services
        if s.get("unit")
    }
    if unit not in allowed_units:
        raise HTTPException(status_code=404, detail="Service not found")

    from .. import priv_helper

    client = priv_helper.get_client()
    if client is not None and unit in priv_helper.ALLOWED_SYSTEMD_UNITS:
        loop = asyncio.get_event_loop()
        try:
            ok = await loop.run_in_executor(
                None, lambda: client.systemctl_action("restart", unit)
            )
        except priv_helper.PrivHelperError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=500, detail="systemctl restart failed")
        return {"ok": True}

    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "restart", unit,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to restart service: {exc}")

    if proc.returncode != 0:
        detail = stderr.decode(errors="ignore").strip() or "systemctl restart failed"
        raise HTTPException(status_code=500, detail=detail)

    return {"ok": True}
