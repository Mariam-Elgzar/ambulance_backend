from __future__ import annotations

from typing import Any
import httpx
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..logging_config import logger
from .traffic_service import _get_or_create_intersection_for_light, haversine_meters


def _build_overpass_query(
    south: float, west: float, north: float, east: float, limit: int = 100
) -> str:
    return (
        f"[out:json][timeout:{settings.OVERPASS_TIMEOUT_SECONDS}];"
        f'node["highway"="traffic_signals"]({south},{west},{north},{east});'
        f"out body {limit};"
    )


async def fetch_overpass_signals(
    south: float, west: float, north: float, east: float, limit: int = 100
) -> list[dict[str, Any]]:
    """Query OpenStreetMap Overpass API for highway=traffic_signals nodes in the bounding box."""
    if south >= north or west >= east:
        raise ValueError("Invalid bounding box: south < north and west < east required")
    if (north - south) > 0.5 or (east - west) > 0.5:
        raise ValueError("Bounding box span must not exceed 0.5 degrees")

    query = _build_overpass_query(south, west, north, east, limit=limit)
    headers = {"User-Agent": "EgyTrafficAI/2.1 (traffic-management-prototype)"}
    async with httpx.AsyncClient(
        timeout=float(settings.OVERPASS_TIMEOUT_SECONDS) + 5.0,
        headers=headers,
    ) as client:
        resp = await client.get(settings.OVERPASS_API_URL, params={"data": query})
        resp.raise_for_status()
        try:
            data = resp.json()
        except Exception as exc:
            snippet = resp.text[:200].strip()
            raise RuntimeError(f"Overpass returned non-JSON response: {snippet}") from exc

    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(str(data["error"]))

    elements = data.get("elements") or []
    results = []
    for el in elements:
        if el.get("type") != "node":
            continue
        lat = el.get("lat")
        lon = el.get("lon")
        node_id = el.get("id")
        if lat is None or lon is None or node_id is None:
            continue
        tags = el.get("tags") or {}
        name = (
            tags.get("name")
            or tags.get("name:en")
            or tags.get("name:ar")
            or tags.get("ref")
            or f"OSM Signal #{node_id}"
        )
        direction = tags.get("traffic_signals:direction") or tags.get("direction")
        results.append(
            {
                "osm_node_id": str(node_id),
                "name": str(name)[:120],
                "latitude": float(lat),
                "longitude": float(lon),
                "direction_label": str(direction)[:32] if direction else None,
            }
        )
    return results


def upsert_overpass_signals(
    nodes: list[dict[str, Any]], db: Session
) -> dict[str, int]:
    """
    Insert new Overpass traffic lights without duplicating existing OSM nodes
    or lights already within 15m, and link them into Intersections.
    """
    existing_lights = db.query(models.TrafficLight).all()
    by_osm_id = {l.osm_node_id: l for l in existing_lights if l.osm_node_id}
    existing_names = {l.name for l in existing_lights}

    added = 0
    existing = 0
    newly_added: list[models.TrafficLight] = []

    for node in nodes:
        osm_id = node["osm_node_id"]
        lat = node["latitude"]
        lng = node["longitude"]

        if osm_id in by_osm_id:
            existing += 1
            continue

        near_existing = any(
            haversine_meters(lat, lng, l.latitude, l.longitude) < 15.0
            for l in existing_lights
        )
        if near_existing:
            existing += 1
            continue

        base_name = node["name"]
        unique_name = base_name
        if unique_name in existing_names:
            unique_name = f"{base_name} ({osm_id})"
        suffix = 1
        while unique_name in existing_names:
            suffix += 1
            unique_name = f"{base_name} ({osm_id}-{suffix})"

        light = models.TrafficLight(
            osm_node_id=osm_id,
            name=unique_name,
            latitude=lat,
            longitude=lng,
            direction_label=node.get("direction_label"),
            current_state="red",
            default_green_seconds=60,
            current_green_seconds=60,
            state_entered_at=models.utcnow(),
        )
        db.add(light)
        existing_lights.append(light)
        existing_names.add(unique_name)
        by_osm_id[osm_id] = light
        newly_added.append(light)
        added += 1

    db.flush()

    # Cluster any new lights into Intersections safely
    for light in newly_added:
        _get_or_create_intersection_for_light(light, db)

    db.flush()
    logger.info("Overpass sync completed: added=%d existing=%d total=%d", added, existing, len(nodes))
    return {
        "added_count": added,
        "existing_count": existing,
        "total_in_bounds": len(nodes),
    }
