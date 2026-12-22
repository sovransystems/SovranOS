"""Network, local port-status, aggregate port-health & ping router."""

from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import APIRouter
from pydantic import BaseModel

from ..config import load_config


class PortCheckRequest(BaseModel):
    ports: list[dict]


def create_router(
    *,
    get_internal_ip: Callable[[], str],
    get_external_ip: Callable[[], str],
    save_internal_ip: Callable[[str], None],
    set_cached_external_ip: Callable[[str], None],
    get_listening_ports: Callable[[], dict],
    get_firewall_allowed_ports: Callable[[], dict],
    check_port_status: Callable[[str, str, dict, dict], str],
    read_hub_overrides: Callable[[], tuple],
    feature_service_map: dict,
    feature_icon_map: dict,
    router_forward_only_units: frozenset,
    service_port_requirements: dict,
) -> APIRouter:
    """Create the Network, Ports & Health APIRouter."""
    router = APIRouter()

    @router.get("/api/network")
    async def api_network():
        loop = asyncio.get_event_loop()
        internal, external = await asyncio.gather(
            loop.run_in_executor(None, get_internal_ip),
            loop.run_in_executor(None, get_external_ip),
        )
        # Talks to the privilege helper: keep it off the event loop.
        await loop.run_in_executor(None, save_internal_ip, internal)
        set_cached_external_ip(external)
        return {"internal_ip": internal, "external_ip": external}

    @router.post("/api/ports/status")
    async def api_ports_status(req: PortCheckRequest):
        """Check port status locally using ss and firewall rules — no external calls."""
        loop = asyncio.get_event_loop()
        internal_ip, listening, allowed = await asyncio.gather(
            loop.run_in_executor(None, get_internal_ip),
            loop.run_in_executor(None, get_listening_ports),
            loop.run_in_executor(None, get_firewall_allowed_ports),
        )

        port_results = []
        for p in req.ports:
            port_str = str(p.get("port", ""))
            protocol = str(p.get("protocol", "TCP"))
            status = check_port_status(port_str, protocol, listening, allowed)
            port_results.append({
                "port": port_str,
                "protocol": protocol,
                "status": status,
            })

        return {"internal_ip": internal_ip, "ports": port_results}

    @router.get("/api/ports/health")
    async def api_ports_health():
        """Aggregate port health across all enabled services."""
        cfg = load_config()
        services = cfg.get("services", [])

        unit_to_feature = {
            unit: feat_id
            for feat_id, unit in feature_service_map.items()
            if unit is not None
        }

        loop = asyncio.get_event_loop()
        overrides, *_ = await loop.run_in_executor(None, read_hub_overrides)

        enabled_port_requirements: list[tuple[str, str, list[dict]]] = []
        for entry in services:
            unit = entry.get("unit", "")
            icon = entry.get("icon", "")
            enabled = entry.get("enabled", True)

            feat_id = unit_to_feature.get(unit)
            if feat_id is None:
                feat_id = feature_icon_map.get(icon)
            if feat_id is not None and feat_id in overrides:
                enabled = overrides[feat_id]

            if not enabled:
                continue

            if unit in router_forward_only_units:
                continue

            ports = service_port_requirements.get(unit, [])
            if ports:
                enabled_port_requirements.append((entry.get("name", unit), unit, ports))

        if not enabled_port_requirements:
            return {
                "total_ports": 0,
                "open_ports": 0,
                "closed_ports": 0,
                "status": "ok",
                "affected_services": [],
            }

        listening, allowed = await asyncio.gather(
            loop.run_in_executor(None, get_listening_ports),
            loop.run_in_executor(None, get_firewall_allowed_ports),
        )

        total_ports = 0
        open_ports = 0
        affected_services = []

        for name, unit, ports in enabled_port_requirements:
            closed = []
            for p in ports:
                port_str = str(p.get("port", ""))
                protocol = str(p.get("protocol", "TCP"))
                status = check_port_status(port_str, protocol, listening, allowed)
                total_ports += 1
                if status in ("listening", "firewall_open"):
                    open_ports += 1
                else:
                    closed.append({
                        "port": port_str,
                        "protocol": protocol,
                        "description": p.get("description", ""),
                    })
            if closed:
                affected_services.append({
                    "name": name,
                    "unit": unit,
                    "closed_ports": closed,
                })

        closed_ports = total_ports - open_ports

        if closed_ports == 0:
            health_status = "ok"
        elif open_ports == 0:
            health_status = "critical"
        else:
            health_status = "partial"

        return {
            "total_ports": total_ports,
            "open_ports": open_ports,
            "closed_ports": closed_ports,
            "status": health_status,
            "affected_services": affected_services,
        }

    @router.get("/api/ping")
    async def api_ping():
        return {"ok": True}

    return router
