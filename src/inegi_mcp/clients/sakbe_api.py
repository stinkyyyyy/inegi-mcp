"""INEGI SAKBÉ v3.1 road routing client with zero-token Haversine distance fallback."""

from __future__ import annotations

import math
from typing import Any, Literal

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.config import InegiConfig
from inegi_mcp.http_client import InegiHttpClient

SAKBE_BASE = "https://gaia.inegi.org.mx/sakbe_v3.1"

VEHICLE_TYPES: dict[int, str] = {
    1: "Motocicleta",
    2: "Automóvil",
    3: "Autobús 2 ejes",
    4: "Autobús 3 ejes",
    5: "Autobús 4 ejes",
    6: "Camión 2 ejes",
    7: "Camión 3 ejes",
    8: "Camión 4 ejes",
    9: "Camión 5+ ejes",
}


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r_km * math.asin(min(1.0, math.sqrt(a)))


class SakbeClient:
    """Calculates highway routes, travel time, and toll booth fees across Mexico."""

    def __init__(self, *, config: InegiConfig, http: InegiHttpClient, geo: GeoCatalog) -> None:
        self.config = config
        self.http = http
        self.geo = geo

    async def route(
        self,
        origin: str,
        destination: str,
        *,
        route_preference: Literal["optima", "cuota", "libre", "compare"] = "compare",
        vehicle_type: int = 2,
    ) -> dict[str, Any]:
        orig_geo = await self.geo.resolve(origin)
        dest_geo = await self.geo.resolve(destination)

        token = self.config.effective_sakbe_token
        if not token:
            return self._zero_token_estimate(
                origin=origin,
                destination=destination,
                orig_match=(orig_geo.get("matches") or [None])[0],
                dest_match=(dest_geo.get("matches") or [None])[0],
                vehicle_type=vehicle_type,
            )

        orig_dest = await self.http.post_form_json(
            f"{SAKBE_BASE}/buscadestino",
            data={"buscar": origin, "type": "json", "key": token, "num": 5},
        )
        dest_dest = await self.http.post_form_json(
            f"{SAKBE_BASE}/buscadestino",
            data={"buscar": destination, "type": "json", "key": token, "num": 5},
        )
        orig_hits = orig_dest.get("data") or []
        dest_hits = dest_dest.get("data") or []
        if not orig_hits or not dest_hits:
            return {
                "ok": False,
                "error": "SAKBÉ could not match origin or destination node.",
                "origin_candidates": orig_hits[:3],
                "destination_candidates": dest_hits[:3],
            }

        dest_i = orig_hits[0].get("id_dest")
        dest_f = dest_hits[0].get("id_dest")
        prefs = ["optima", "cuota", "libre"] if route_preference == "compare" else [route_preference]

        routes: dict[str, Any] = {}
        for pref in prefs:
            res = await self.http.post_form_json(
                f"{SAKBE_BASE}/{pref}",
                data={
                    "dest_i": dest_i,
                    "dest_f": dest_f,
                    "v": vehicle_type,
                    "type": "json",
                    "key": token,
                },
            )
            data = res.get("data") or res
            routes[pref] = {
                "distance_km": data.get("long_km"),
                "duration_min": data.get("tiempo_min"),
                "toll_cost_mxn": data.get("peaje"),
                "has_tolls": data.get("eje_excedente") or (float(data.get("peaje") or 0) > 0),
                "raw_summary": data,
            }

        return {
            "mode": "live_sakbe_v3_1",
            "vehicle_type": VEHICLE_TYPES.get(vehicle_type, str(vehicle_type)),
            "origin": orig_hits[0],
            "destination": dest_hits[0],
            "routes": routes,
        }

    def _zero_token_estimate(
        self,
        *,
        origin: str,
        destination: str,
        orig_match: dict[str, Any] | None,
        dest_match: dict[str, Any] | None,
        vehicle_type: int,
    ) -> dict[str, Any]:
        straight_km: float | None = None
        est_road_km: float | None = None
        if (
            orig_match
            and dest_match
            and orig_match.get("latitud") is not None
            and dest_match.get("latitud") is not None
        ):
            straight_km = round(
                _haversine_km(
                    float(orig_match["latitud"]),
                    float(orig_match["longitud"]),
                    float(dest_match["latitud"]),
                    float(dest_match["longitud"]),
                ),
                2,
            )
            est_road_km = round(straight_km * 1.28, 2)

        return {
            "mode": "zero_token_haversine_estimate",
            "estimated_without_sakbe_token": True,
            "vehicle_type": VEHICLE_TYPES.get(vehicle_type, str(vehicle_type)),
            "origin_resolved": orig_match,
            "destination_resolved": dest_match,
            "straight_line_km": straight_km,
            "estimated_road_km": est_road_km,
            "message": (
                "INEGI_SAKBE_TOKEN is not set; returning exact great-circle distance and a ~1.28x road estimate. "
                "Register a free SAKBÉ key at https://www.inegi.org.mx/servicios/api_ruteo.html for turn-by-turn "
                "optima/cuota/libre routing and exact caseta toll costs."
            ),
        }
