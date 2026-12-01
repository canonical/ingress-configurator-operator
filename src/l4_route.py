# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""TCPRoute and UDPRoute resource management for the ``l4-routes`` option."""

import logging
import typing

import httpx
from lightkube import ApiError, Client
from lightkube.core.client import LabelSelector
from lightkube.generic_resource import GenericNamespacedResource, create_namespaced_resource
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.types import PatchType

from helpers import truncate_k8s_resource_name
from http_route import CUSTOM_RESOURCE_GROUP_NAME, MANAGED_BY_LABEL
from kubernetes import InvalidKubernetesPermissionError
from state.l4_routes import L4Route

logger = logging.getLogger(__name__)

# TCPRoute and UDPRoute graduated to v1 in Gateway API v1.6, older clusters serve v1alpha2.
L4_ROUTE_API_VERSIONS = ("v1", "v1alpha2")
L4_ROUTE_KIND_LABEL = "ingress-configurator.charm.juju.is/l4-route"
_KINDS = (("TCPRoute", "tcproutes", False), ("UDPRoute", "udproutes", True))


class L4RouteCRDMissingError(Exception):
    """Exception raised when TCPRoute/UDPRoute are needed but the cluster does not serve them."""


def _status_code(exc: httpx.HTTPStatusError) -> int | None:
    """Return the HTTP status code of a Kubernetes API error."""
    if isinstance(exc, ApiError):
        return exc.status.code
    return exc.response.status_code


def l4_route_resource_name(app_name: str, route: L4Route) -> str:
    """Return the name of the resource backing a route.

    Args:
        app_name: Name of the charm application.
        route: The route.

    Returns:
        The Kubernetes resource name.
    """
    return truncate_k8s_resource_name(f"{app_name}-l4-{route.name}")


def build_l4_route_spec(
    route: L4Route, gateway_name: str, gateway_namespace: str
) -> dict[str, typing.Any]:
    """Build the TCPRoute/UDPRoute spec of a route.

    Args:
        route: The route.
        gateway_name: Name of the Gateway to attach to.
        gateway_namespace: Namespace of the Gateway.

    Returns:
        The route spec.
    """
    return {
        "parentRefs": [
            {
                "name": gateway_name,
                "namespace": gateway_namespace,
                "sectionName": route.listener_name,
            }
        ],
        "rules": [{"backendRefs": [{"name": route.service, "port": route.service_port}]}],
    }


class L4RouteManager:
    """Manages the TCPRoute and UDPRoute resources of one application in a namespace."""

    def __init__(self, client: Client, namespace: str, app_name: str) -> None:
        """Initialise the manager.

        Args:
            client: The lightkube client.
            namespace: The Kubernetes namespace to manage resources in.
            app_name: Name of the charm application, used in resource names and labels.
        """
        self._client = client
        self._namespace = namespace
        self._app_name = app_name
        self._labels: LabelSelector = {MANAGED_BY_LABEL: app_name, L4_ROUTE_KIND_LABEL: "true"}

    def reconcile(
        self, routes: typing.Iterable[L4Route], gateway_name: str, gateway_namespace: str
    ) -> None:
        """Apply the routes and delete the managed ones that are no longer wanted.

        Args:
            routes: The routes to apply.
            gateway_name: Name of the Gateway to attach to.
            gateway_namespace: Namespace of the Gateway.

        Raises:
            InvalidKubernetesPermissionError: When the charm lacks RBAC permissions.
            L4RouteCRDMissingError: When routes are wanted but the cluster serves no matching
                CRD.
        """
        routes = tuple(routes)
        missing: list[str] = []
        try:
            for kind, plural, udp in _KINDS:
                specs = {
                    l4_route_resource_name(self._app_name, route): build_l4_route_spec(
                        route, gateway_name, gateway_namespace
                    )
                    for route in routes
                    if (route.protocol.value == "udp") == udp
                }
                if not self._sync(kind, plural, specs) and specs:
                    missing.append(kind)
        except ApiError as exc:
            if exc.status.code == 403:
                raise InvalidKubernetesPermissionError(
                    "This charm needs `juju trust` to manage TCPRoute and UDPRoute resources"
                ) from exc
            raise
        if missing:
            raise L4RouteCRDMissingError(
                f"{' and '.join(missing)} not served by the cluster; "
                "upgrade the Gateway API CRDs or the gateway class controller"
            )

    def cleanup(self) -> None:
        """Delete all the managed TCPRoute and UDPRoute resources."""
        self.reconcile((), "", "")

    def _sync(self, kind: str, plural: str, specs: dict[str, dict[str, typing.Any]]) -> bool:
        """Apply the desired resources of a kind and delete the stale ones.

        Returns:
            False when no version of the kind is served by the cluster, True otherwise.
        """
        for version in L4_ROUTE_API_VERSIONS:
            resource_class = create_namespaced_resource(
                CUSTOM_RESOURCE_GROUP_NAME, version, kind, plural
            )
            try:
                existing = list(
                    self._client.list(
                        resource_class, namespace=self._namespace, labels=self._labels
                    )
                )
            except httpx.HTTPStatusError as exc:
                # A kind the cluster does not serve answers 404 with a plain-text body, which
                # lightkube surfaces as the raw httpx error rather than an ApiError.
                if _status_code(exc) == 404:
                    continue
                raise
            self._apply(resource_class, version, kind, specs)
            for resource in existing:
                name = typing.cast(ObjectMeta, resource.metadata).name
                if name and name not in specs:
                    self._client.delete(resource_class, name=name, namespace=self._namespace)
                    logger.info("Deleted stale %s %s", kind, name)
            return True
        return False

    def _apply(
        self,
        resource_class: type[GenericNamespacedResource],
        version: str,
        kind: str,
        specs: dict[str, dict[str, typing.Any]],
    ) -> None:
        """Server-side apply the desired resources of a kind."""
        for name, spec in specs.items():
            resource = resource_class(
                apiVersion=f"{CUSTOM_RESOURCE_GROUP_NAME}/{version}",
                kind=kind,
                metadata=ObjectMeta(name=name, namespace=self._namespace, labels=self._labels),
                spec=spec,
            )
            # force=True keeps the charm in control of the resource.
            self._client.patch(  # type: ignore[type-var]
                resource_class,
                name,
                resource,
                namespace=self._namespace,
                patch_type=PatchType.APPLY,
                force=True,
            )
            logger.info("Applied %s %s", kind, name)
