# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""State of the ``l4-routes`` configuration option."""

import json
import re
import typing
from dataclasses import dataclass

from charms.gateway_api_integrator.v1.gateway_route import (
    GatewayRouteL4Listener,
    L4Protocol,
    valid_fqdn,
)

_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,40}[a-z0-9])?$")
RESERVED_TCP_PORTS = (80, 443)


class InvalidL4RoutesError(Exception):
    """Exception raised when the ``l4-routes`` option is invalid.

    Attributes:
        juju_status_msg: Concise message for the unit's Juju status.
    """

    def __init__(self, message: str) -> None:
        """Initialize the error.

        Args:
            message: Explanation of what is wrong with the option.
        """
        super().__init__(message)
        self.juju_status_msg = f"Invalid l4-routes: {message}"


@dataclass(frozen=True)
class L4Route:
    """A TCP, TLS or UDP route from a Gateway listener to a Service in the model.

    Attributes:
        name: DNS label identifying the route.
        protocol: Route protocol.
        port: Port of the Gateway listener.
        service: Name of the backing Service in the charm's model.
        service_port: Port of the backing Service.
        hostname: Hostname of the certificate served by a tls-terminate listener.
    """

    name: str
    protocol: L4Protocol
    port: int
    service: str
    service_port: int
    hostname: str | None = None

    @property
    def listener(self) -> GatewayRouteL4Listener:
        """The Gateway listener the route needs."""
        return GatewayRouteL4Listener(
            protocol=self.protocol,
            port=self.port,
            hostname=self.hostname if self.protocol == L4Protocol.TLS_TERMINATE else None,
        )

    @property
    def listener_name(self) -> str:
        """Name of the Gateway listener, used as the route ``sectionName``."""
        return self.listener.name


def _build_route(index: int, item: typing.Any) -> L4Route:
    """Build and validate a single route entry."""
    prefix = f"l4-routes[{index}]"
    if not isinstance(item, dict):
        raise InvalidL4RoutesError(f"{prefix} must be an object")
    try:
        hostname = item.get("hostname")
        route = L4Route(
            name=str(item["name"]),
            protocol=L4Protocol(str(item["protocol"])),
            port=int(item["port"]),
            service=str(item["service"]),
            service_port=int(item["service_port"]),
            hostname=valid_fqdn(str(hostname)) if hostname else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidL4RoutesError(f"{prefix} is incomplete or malformed: {exc!r}") from exc

    if not _NAME_RE.match(route.name):
        raise InvalidL4RoutesError(f"{prefix}.name must be a DNS label of at most 42 characters")
    if not 1 <= route.port <= 65535 or not 1 <= route.service_port <= 65535:
        raise InvalidL4RoutesError(f"{prefix} has a port out of range")
    if route.protocol != L4Protocol.UDP and route.port in RESERVED_TCP_PORTS:
        raise InvalidL4RoutesError(f"{prefix}.port {route.port} is reserved for HTTP(S)")
    if route.protocol == L4Protocol.TLS_TERMINATE and not route.hostname:
        raise InvalidL4RoutesError(f"{prefix}.hostname is required for tls-terminate routes")
    return route


def parse_l4_routes(value: str | None) -> tuple[L4Route, ...]:
    """Parse and validate the JSON ``l4-routes`` option.

    Args:
        value: The raw config value.

    Raises:
        InvalidL4RoutesError: When the value is malformed.

    Returns:
        The validated routes.
    """
    if not value or not value.strip():
        return ()
    try:
        raw = json.loads(value)
    except json.JSONDecodeError as exc:
        raise InvalidL4RoutesError(f"not valid JSON: {exc}") from exc
    if not isinstance(raw, list):
        raise InvalidL4RoutesError("must be a JSON list")

    routes = tuple(_build_route(index, item) for index, item in enumerate(raw))
    names: set[str] = set()
    listeners: dict[tuple[bool, int], str] = {}
    for route in routes:
        if route.name in names:
            raise InvalidL4RoutesError(f"duplicate route name {route.name!r}")
        names.add(route.name)
        key = (route.protocol == L4Protocol.UDP, route.port)
        if key in listeners:
            raise InvalidL4RoutesError(
                f"route {route.name!r} reuses {route.listener_name} of {listeners[key]!r}"
            )
        listeners[key] = route.name
    return routes
