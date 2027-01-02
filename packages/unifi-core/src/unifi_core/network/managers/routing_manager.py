"""Routing Manager for UniFi Network MCP server.

Manages static route operations for advanced routing configuration.
"""

import logging
from typing import Any, Dict, List, Optional

from aiounifi.models.api import ApiRequest, ApiRequestV2

from unifi_core.exceptions import UniFiNotFoundError, UniFiValidationError
from unifi_core.network.managers.connection_manager import ConnectionManager
from unifi_core.network.managers.event_manager import _legacy_rows
from unifi_core.network.models.route import next_hop_refusal
from unifi_core.network.operator_path import local_subnets, parse_network, route_path_refusal
from unifi_core.request_paths import object_id

logger = logging.getLogger("unifi-network-mcp")

CACHE_PREFIX_ROUTES = "routes"


def _legacy_active_route(route: Dict[str, Any]) -> Dict[str, Any]:
    """Express a V2 ``/routes`` row in the ``/stat/routing`` row shape.

    V2 names the outbound interface by network ID, not by interface name, and
    lists every candidate next hop; only the ones in use are kept, so a route
    with no hop in use has an empty ``nh``. ``table`` is present only on
    rows outside the main routing table (policy-based routing tables).
    """
    nexthops = [hop for hop in route.get("nexthops") or [] if isinstance(hop, dict)]
    in_use = [hop for hop in nexthops if hop.get("in_use")]
    row: Dict[str, Any] = {
        "pfx": route.get("destination"),
        "nh": [{"via": hop.get("gateway"), "intf": hop.get("interface")} for hop in in_use],
        "metric": route.get("distance"),
    }
    for source, target in (("origin", "origin"), ("type", "route_type"), ("table", "table")):
        if route.get(source) is not None:
            row[target] = route[source]
    return row


class RoutingManager:
    """Manages static route operations on the UniFi Controller."""

    def __init__(self, connection_manager: ConnectionManager):
        """Initialize the Routing Manager.

        Args:
            connection_manager: The shared ConnectionManager instance.
        """
        self._connection = connection_manager

    async def get_routes(self) -> List[Dict[str, Any]]:
        """Get all user-defined static routes for the current site.

        Uses GET /rest/routing endpoint.

        Returns:
            List of route objects containing network, nexthop, and settings.
        """
        cache_key = f"{CACHE_PREFIX_ROUTES}_{self._connection.site}"
        cached_data = self._connection.get_cached(cache_key)
        if cached_data is not None:
            return cached_data

        try:
            api_request = ApiRequest(method="get", path="/rest/routing")
            response = await self._connection.request(api_request)

            routes = _legacy_rows(response, "/rest/routing")

            self._connection._update_cache(cache_key, routes)
            return routes
        except Exception as e:
            logger.error("Error getting routes: %s", e)
            raise

    async def get_active_routes(self) -> List[Dict[str, Any]]:
        """Get all active routes (including system routes) from the device.

        Reads the undocumented ``/stat/routing`` endpoint first. Newer
        controllers still answer it, with an empty list, and serve the table
        from the V2 ``/routes`` endpoint instead, so that is read when the
        legacy endpoint has no rows or is missing. V2 rows are returned in the
        legacy row shape (``pfx``, ``nh``, ``metric``).

        Returns:
            List of active route objects from the routing table; empty when
            neither endpoint reports any.
        """
        legacy_error: Optional[Exception] = None
        routes: List[Dict[str, Any]] = []
        try:
            response = await self._connection.request(ApiRequest(method="get", path="/stat/routing"))
            # An unreadable legacy reply is not "no routes": it is recorded like
            # any other legacy failure, so the V2 table still gets its turn.
            routes = _legacy_rows(response, "/stat/routing")
        except Exception as e:
            legacy_error = e
            # This endpoint may not exist on all controllers
            if "404" in str(e) or "Not Found" in str(e):
                logger.debug("Active routes endpoint /stat/routing not available on this controller")
        if routes:
            return routes

        try:
            response = await self._connection.request(ApiRequestV2(method="get", path="/routes"))
        except Exception as e:
            logger.debug("V2 routing table /routes not available (%s)", type(e).__name__)
            if legacy_error is not None:
                logger.error("Error getting active routes: %s", legacy_error)
                raise legacy_error
            return routes
        # The table arrives as {"items": [...], "truncated": ...}; the
        # connection layer can hand that object back wrapped in a list.
        if isinstance(response, list) and len(response) == 1 and isinstance(response[0], dict):
            if "items" in response[0]:
                response = response[0]
        items = response.get("items", []) if isinstance(response, dict) else response
        return [_legacy_active_route(item) for item in items or [] if isinstance(item, dict)]

    async def get_route_details(self, route_id: str) -> Dict[str, Any]:
        """Get details for a specific route by ID.

        Raises:
            UniFiNotFoundError: If the route does not exist.
        """
        all_routes = await self.get_routes()
        route = next((r for r in all_routes if r.get("_id") == route_id), None)
        if route is None:
            raise UniFiNotFoundError("route", route_id)
        return route

    async def check_route_destination(self, static_route_network: Any) -> None:
        """Refuse a static route whose destination lies inside a local network.

        Such a route is more specific than the connected route, so it takes that
        network's traffic (the controller and this server's, when they are on it)
        away. A wider destination loses to the connected route and passes.

        Raises:
            UniFiValidationError: The destination lies inside a local network.
        """
        destination = parse_network(static_route_network)
        if destination is None:
            return
        response = await self._connection.request(ApiRequest(method="get", path="/rest/networkconf"))
        rows = response.get("data", []) if isinstance(response, dict) else response
        subnets = local_subnets(rows if isinstance(rows, list) else [])
        reason = route_path_refusal([destination], subnets, "static route", within_only=True)
        if reason:
            raise UniFiValidationError(reason)

    async def create_route(
        self,
        name: str,
        static_route_network: str,
        static_route_nexthop: str,
        static_route_distance: int = 1,
        enabled: bool = True,
        route_type: str = "nexthop-route",
    ) -> Optional[Dict[str, Any]]:
        """Create a new static route.

        Uses POST to /rest/routing endpoint.

        Args:
            name: Name/description for the route.
            static_route_network: Destination network in CIDR format (e.g., "10.0.0.0/24").
            static_route_nexthop: Next-hop IP address or interface.
            static_route_distance: Administrative distance (default 1).
            enabled: Whether the route is enabled (default True).
            route_type: Static route type, sent as ``static-route_type``
                (default "nexthop-route").

        Returns:
            Created route object, or None on failure.

        Raises:
            UniFiValidationError: An enabled route's destination lies inside a
                local network (:meth:`check_route_destination`).
        """
        if enabled:
            await self.check_route_destination(static_route_network)
        try:
            payload: Dict[str, Any] = {
                "name": name,
                "static-route_network": static_route_network,
                "static-route_nexthop": static_route_nexthop,
                "static-route_distance": static_route_distance,
                "enabled": enabled,
                # The controller rejects any ``type`` other than "static-route"
                # (api.err.InvalidPayload); the route kind goes in static-route_type.
                "type": "static-route",
                "static-route_type": route_type,
                "gateway_type": "default",
            }

            api_request = ApiRequest(
                method="post",
                path="/rest/routing",
                data=payload,
            )
            response = await self._connection.request(api_request)

            logger.info("Created route: %s -> %s via %s", name, static_route_network, static_route_nexthop)

            # Invalidate cache
            self._connection._invalidate_cache(f"{CACHE_PREFIX_ROUTES}_{self._connection.site}")

            # Return the created route
            if isinstance(response, list) and len(response) > 0:
                return response[0]
            elif isinstance(response, dict):
                return response.get("data", [response])[0] if response else None

            return None

        except Exception as e:
            logger.error("Error creating route: %s", e, exc_info=True)
            raise

    async def update_route(
        self,
        route_id: str,
        name: Optional[str] = None,
        static_route_network: Optional[str] = None,
        static_route_nexthop: Optional[str] = None,
        static_route_distance: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> bool:
        """Update an existing static route.

        Uses PUT to /rest/routing/{route_id} endpoint.
        Sends the full merged object (not partial updates) as required by the API.

        Args:
            route_id: The _id of the route to update.
            name: Optional new name for the route.
            static_route_network: Optional new destination network.
            static_route_nexthop: Optional new next-hop address.
            static_route_distance: Optional new administrative distance.
            enabled: Optional enable/disable setting.

        Returns:
            True if successful, False otherwise.
        """
        try:
            # Existence check; raises UniFiNotFoundError on miss.
            current = await self.get_route_details(route_id)
            if static_route_nexthop is not None and (refusal := next_hop_refusal(current)):
                raise UniFiValidationError(refusal)

            # Start with the full existing route and apply updates
            payload: Dict[str, Any] = current.copy()

            # Apply updates to the full object
            if name is not None:
                payload["name"] = name
            if static_route_network is not None:
                payload["static-route_network"] = static_route_network
            if static_route_nexthop is not None:
                payload["static-route_nexthop"] = static_route_nexthop
            if static_route_distance is not None:
                payload["static-route_distance"] = static_route_distance
            if enabled is not None:
                payload["enabled"] = enabled

            if payload.get("enabled", True) is not False and (static_route_network is not None or enabled):
                await self.check_route_destination(payload.get("static-route_network"))

            api_request = ApiRequest(
                method="put",
                path=f"/rest/routing/{object_id(route_id, 'static route')}",
                data=payload,
            )
            await self._connection.request(api_request)

            logger.info("Updated route %s", route_id)

            # Invalidate cache
            self._connection._invalidate_cache(f"{CACHE_PREFIX_ROUTES}_{self._connection.site}")

            return True

        except Exception as e:
            logger.error("Error updating route %s: %s", route_id, e, exc_info=True)
            raise
