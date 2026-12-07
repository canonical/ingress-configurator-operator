# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the TCPRoute and UDPRoute manager."""

from unittest.mock import MagicMock

import httpx
import pytest
from lightkube import ApiError
from lightkube.types import PatchType

from http_route import MANAGED_BY_LABEL
from kubernetes import InvalidKubernetesPermissionError
from l4_route import (
    L4_ROUTE_KIND_LABEL,
    L4RouteCRDMissingError,
    L4RouteManager,
    build_l4_route_spec,
)
from state.l4_routes import parse_l4_routes

ROUTES = parse_l4_routes(
    '[{"name": "mqtts", "protocol": "tls-terminate", "port": 8883,'
    ' "hostname": "mqtt.example.com", "service": "emqx", "service_port": 1883},'
    ' {"name": "tunnel", "protocol": "tcp", "port": 4433,'
    ' "service": "tunnel-gateway", "service_port": 4433},'
    ' {"name": "quic", "protocol": "udp", "port": 14567,'
    ' "service": "emqx", "service_port": 14567}]'
)


def _api_error(code: int) -> ApiError:
    return ApiError(status={"code": code, "message": str(code), "status": "Failure"})


def _not_served() -> httpx.HTTPStatusError:
    """The error lightkube raises for a kind the cluster does not serve (plain-text 404)."""
    request = httpx.Request(
        "GET", "https://k8s.example/apis/gateway.networking.k8s.io/v1/tcproutes"
    )
    response = httpx.Response(404, text="404 page not found", request=request)
    return httpx.HTTPStatusError("404 Not Found", request=request, response=response)


def _named(name: str) -> MagicMock:
    resource = MagicMock()
    resource.metadata.name = name
    return resource


def _client(
    served: dict[str, str] | None = None, existing: dict[str, list[str]] | None = None
) -> MagicMock:
    """Create a client serving the given kind -> version and listing the existing names."""
    served = served if served is not None else {"TCPRoute": "v1", "UDPRoute": "v1"}
    existing = existing or {}
    client = MagicMock()

    def _list(resource_class, **_kwargs):
        resource = resource_class._api_info.resource
        if served.get(resource.kind) != resource.version:
            raise _not_served()
        return [_named(name) for name in existing.get(resource.kind, [])]

    client.list.side_effect = _list
    return client


def test_build_l4_route_spec():
    """
    arrange: a tls-terminate route.
    act: build its spec.
    assert: it attaches to the listener of the route and forwards to the service.
    """
    assert build_l4_route_spec(ROUTES[0], "gw", "gw-model") == {
        "parentRefs": [
            {"name": "gw", "namespace": "gw-model", "sectionName": "tls-terminate-8883"}
        ],
        "rules": [{"backendRefs": [{"name": "emqx", "port": 1883}]}],
    }


def test_reconcile_applies_tcp_and_udp_routes():
    """
    arrange: a cluster serving TCPRoute and UDPRoute v1.
    act: reconcile two TCP-based routes and one UDP route.
    assert: each is server-side applied as the matching kind with the managed labels.
    """
    client = _client()

    L4RouteManager(client, "ns", "ic").reconcile(ROUTES, "gw", "gw-model")

    applied: dict[str, list[str]] = {}
    for call in client.patch.call_args_list:
        applied.setdefault(call.args[0]._api_info.resource.kind, []).append(call.args[1])
        assert call.kwargs["patch_type"] == PatchType.APPLY
        assert call.kwargs["force"] is True
        assert call.args[2].metadata.labels == {
            MANAGED_BY_LABEL: "ic",
            L4_ROUTE_KIND_LABEL: "true",
        }
    assert applied == {
        "TCPRoute": ["ic-l4-mqtts", "ic-l4-tunnel"],
        "UDPRoute": ["ic-l4-quic"],
    }


def test_reconcile_deletes_stale_routes():
    """
    arrange: managed TCPRoutes of which one is no longer wanted.
    act: reconcile.
    assert: only the unwanted one is deleted.
    """
    client = _client(existing={"TCPRoute": ["ic-l4-tunnel", "ic-l4-gone"]})

    L4RouteManager(client, "ns", "ic").reconcile(ROUTES[1:2], "gw", "gw-model")

    client.delete.assert_called_once()
    assert client.delete.call_args.kwargs == {"name": "ic-l4-gone", "namespace": "ns"}


def test_reconcile_falls_back_to_v1alpha2():
    """
    arrange: a cluster serving only the v1alpha2 version of both kinds.
    act: reconcile.
    assert: routes are applied with the v1alpha2 apiVersion.
    """
    client = _client(served={"TCPRoute": "v1alpha2", "UDPRoute": "v1alpha2"})

    L4RouteManager(client, "ns", "ic").reconcile(ROUTES, "gw", "gw-model")

    versions = {call.args[2].apiVersion for call in client.patch.call_args_list}
    assert versions == {"gateway.networking.k8s.io/v1alpha2"}


def test_reconcile_reports_missing_crd():
    """
    arrange: a cluster that serves no UDPRoute.
    act: reconcile routes including a UDP one.
    assert: L4RouteCRDMissingError names UDPRoute and the TCP routes are still applied.
    """
    client = _client(served={"TCPRoute": "v1"})

    with pytest.raises(L4RouteCRDMissingError, match="UDPRoute"):
        L4RouteManager(client, "ns", "ic").reconcile(ROUTES, "gw", "gw-model")

    assert client.patch.call_count == 2


def test_cleanup_without_crds_is_a_noop():
    """
    arrange: a cluster serving neither kind.
    act: clean up.
    assert: nothing is raised, applied or deleted.
    """
    client = _client(served={})

    L4RouteManager(client, "ns", "ic").cleanup()

    client.patch.assert_not_called()
    client.delete.assert_not_called()


def test_reconcile_maps_forbidden_to_permission_error():
    """
    arrange: a client whose list is forbidden.
    act: reconcile.
    assert: InvalidKubernetesPermissionError is raised.
    """
    client = MagicMock()
    client.list.side_effect = _api_error(403)

    with pytest.raises(InvalidKubernetesPermissionError):
        L4RouteManager(client, "ns", "ic").reconcile(ROUTES, "gw", "gw-model")
