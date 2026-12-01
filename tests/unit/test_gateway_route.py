# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for gateway-route support in the ingress configurator charm."""

import json
import logging
from typing import TYPE_CHECKING
from unittest.mock import ANY, MagicMock

import ops.testing
import pytest
from lightkube.resources.core_v1 import Service
from lightkube.resources.discovery_v1 import EndpointSlice

from http_route import MANAGED_BY_LABEL

if TYPE_CHECKING:
    from lightkube import Client as LightkubeClient

    from charm import IngressConfiguratorCharm

INGRESS_REMOTE_APP_DATA = {
    "model": '"testing-model"',
    "name": '"testing-app"',
    "port": "8080",
    "is_port_open": "true",
}
INGRESS_REMOTE_UNITS_DATA = {0: {"host": '"test.local"', "ip": '"10.0.0.1"'}}

GATEWAY_ROUTE_PROVIDER_DATA = {
    "gateway_name": '"my-gateway"',
    "gateway_model": '"gateway-model"',
    "https_mode": '"enforced"',
    "endpoints": json.dumps(["https://example.com/app1"]),
}


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_multiple_validation_errors(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    caplog: pytest.LogCaptureFixture,
):
    """Summarize multiple gateway configuration errors and log the failure once."""
    state = ops.testing.State(
        config={"hostname": "invalid hostname!", "backend-protocol": "https"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("2 validation errors; see debug-log")
    assert any(message.startswith("Invalid gateway-route config:") for message in caplog.messages)
    assert any(record.exc_info is not None for record in caplog.records)
    assert [record.name for record in caplog.records if record.levelno >= logging.ERROR] == [
        "charm"
    ]


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_happy_path(context_k8s: ops.testing.Context["IngressConfiguratorCharm"]):
    """
    arrange: both ingress and gateway-route relations with valid provider data.
    act: trigger config-changed.
    assert: status is Active("Ready"), requirer data written to gateway-route databag.
    """
    state = ops.testing.State(
        config={
            "hostname": "example.com",
            "paths": "/app1,/app2",
        },
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    gateway_rel_app_data: dict[str, str] = out.get_relations("gateway-route")[0].local_app_data
    assert gateway_rel_app_data["hostname"] == '"example.com"'
    assert "name" not in gateway_rel_app_data
    assert "model" not in gateway_rel_app_data
    assert "paths" not in gateway_rel_app_data
    assert "port" not in gateway_rel_app_data


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_no_hostname(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: gateway-route with no hostname configured.
    act: trigger config-changed.
    assert: status is Active — hostname is optional so routing uses additional-hostnames only.
    """
    state = ops.testing.State(
        config={"paths": "/"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_additional_hostnames_only(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: gateway-route with no primary hostname but with additional hostnames.
    act: trigger config-changed.
    assert: status is Active — routes are created using additional hostnames only.
    """
    state = ops.testing.State(
        config={"additional-hostnames": "app.example.com,api.example.com", "paths": "/"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_invalid_hostname(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: invalid hostname in config.
    act: trigger config-changed.
    assert: status is Blocked and reports one validation error.
    """
    state = ops.testing.State(
        config={"hostname": "not a valid hostname!"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("1 validation error; see debug-log")


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_https_backend_protocol_blocked(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: backend-protocol set to https in gateway-route mode.
    act: trigger config-changed.
    assert: status is Blocked and reports one validation error.
    """
    state = ops.testing.State(
        config={"hostname": "example.com", "backend-protocol": "https"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("1 validation error; see debug-log")


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_no_gateway_route_relation(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: only ingress relation (no gateway-route, no haproxy-route).
    act: trigger config-changed.
    assert: existing blocked status ("No valid mode detected.") is returned.
    """
    state = ops.testing.State(
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert isinstance(out.unit_status, ops.testing.BlockedStatus)
    assert "Route relation required." in out.unit_status.message


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_blocked_no_ingress_relation(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: gateway-route relation present but ingress relation missing.
    act: trigger config-changed.
    assert: status is Blocked("Ingress relation required.").
    """
    state = ops.testing.State(
        relations=[
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("Ingress relation required.")


def test_gateway_route_https_mode_enforced(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: provider publishes https_mode="enforced" with an hsts_max_age.
    act: trigger config-changed.
    assert: two HTTPRoute apply calls — HTTP route with 301 redirect, HTTPS route with backendRef
        and a Strict-Transport-Security response header filter.
    """
    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"enforced"',
                    "hsts_max_age": "31536000",
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    context_k8s.run(context_k8s.on.config_changed(), state)

    assert mock_lightkube.apply.call_count == 2  # type: ignore[attr-defined]
    http_call, https_call = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    http_resource = http_call.args[0]
    https_resource = https_call.args[0]

    # HTTP route: 301 redirect to HTTPS, per-hostname http-listener
    assert http_resource.metadata.name == "ingress-configurator-testing-app-http"
    assert http_resource.spec["parentRefs"][0]["sectionName"] == "my-gateway-http-example-com"
    http_rule = http_resource.spec["rules"][0]
    assert http_rule["filters"][0]["type"] == "RequestRedirect"
    assert http_rule["filters"][0]["requestRedirect"]["scheme"] == "https"
    assert http_rule["filters"][0]["requestRedirect"]["statusCode"] == 301
    assert "backendRefs" not in http_rule

    # HTTPS route: forwards to backend, per-hostname https-listener
    assert https_resource.metadata.name == "ingress-configurator-testing-app-https"
    assert https_resource.spec["parentRefs"][0]["sectionName"] == "my-gateway-https-example-com"
    https_rule = https_resource.spec["rules"][0]
    assert https_rule["backendRefs"][0]["port"] == 8080
    hsts_filter = next(f for f in https_rule["filters"] if f["type"] == "ResponseHeaderModifier")
    assert hsts_filter["responseHeaderModifier"]["set"][0]["name"] == "Strict-Transport-Security"
    assert hsts_filter["responseHeaderModifier"]["set"][0]["value"] == "max-age=31536000"


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_wildcard_hostname_blocked(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: wildcard hostname in config.
    act: trigger config-changed.
    assert: status is Blocked and reports one validation error.
    """
    state = ops.testing.State(
        config={"hostname": "*.example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("1 validation error; see debug-log")


def test_gateway_route_https_mode_disabled(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: provider publishes https_mode="disabled".
    act: trigger config-changed.
    assert: one HTTPRoute apply call with HTTP-only backendRef, no redirect.
    """
    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"disabled"',
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    context_k8s.run(context_k8s.on.config_changed(), state)

    assert mock_lightkube.apply.call_count == 1  # type: ignore[attr-defined]
    (single_call,) = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    resource = single_call.args[0]

    assert resource.metadata.name == "ingress-configurator-testing-app-http"
    assert resource.spec["parentRefs"][0]["sectionName"] == "my-gateway-http-example-com"
    rule = resource.spec["rules"][0]
    assert rule["backendRefs"][0]["port"] == 8080
    assert "filters" not in rule
    assert resource.spec.get("hostnames") == ["example.com"]


def test_gateway_route_https_mode_enabled(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: provider publishes https_mode="enabled".
    act: trigger config-changed.
    assert: two HTTPRoute apply calls, both forwarding to backend (no redirect), on their
        respective listeners. No HSTS filter is present because the provider only sends
        hsts_max_age when HTTPS is enforced.
    """
    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"enabled"',
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    context_k8s.run(context_k8s.on.config_changed(), state)

    assert mock_lightkube.apply.call_count == 2  # type: ignore[attr-defined]
    http_call, https_call = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    http_resource = http_call.args[0]
    https_resource = https_call.args[0]

    # Both routes forward to the backend
    assert http_resource.metadata.name == "ingress-configurator-testing-app-http"
    assert http_resource.spec["parentRefs"][0]["sectionName"] == "my-gateway-http-example-com"
    http_rule = http_resource.spec["rules"][0]
    assert http_rule["backendRefs"][0]["port"] == 8080
    assert "filters" not in http_rule

    assert https_resource.metadata.name == "ingress-configurator-testing-app-https"
    assert https_resource.spec["parentRefs"][0]["sectionName"] == "my-gateway-https-example-com"
    https_rule = https_resource.spec["rules"][0]
    assert https_rule["backendRefs"][0]["port"] == 8080
    assert "filters" not in https_rule


def test_gateway_route_blocked_on_machine_substrate(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: create a context with a machine_id set (non-Kubernetes substrate)
        and a gateway-route relation.
    act: trigger a config-changed event.
    assert: unit status is blocked with the appropriate message.
    """
    state = ops.testing.State(
        relations=[ops.testing.Relation("gateway-route")],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "ingress-configurator can only be deployed on Kubernetes when integrated with gateway-route."
    )


@pytest.mark.usefixtures("mock_lightkube")
@pytest.mark.parametrize(
    "provider_app_data",
    [
        pytest.param({}, id="empty-databag"),
        pytest.param(
            {
                "gateway_name": '"my-gateway"',
                "gateway_model": '"gateway-model"',
                "https_mode": '"not-a-valid-mode"',
            },
            id="invalid-https-mode",
        ),
    ],
)
def test_gateway_route_waiting_for_invalid_provider_data(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    provider_app_data: dict,
):
    """
    arrange: gateway-route relation present with an empty or invalid provider databag.
    act: trigger config-changed.
    assert: status is Waiting("Invalid gateway-route provider data").
    """
    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=provider_app_data,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.WaitingStatus("Invalid gateway-route provider data")


# ---------------------------------------------------------------------------
# Adapter mode: port closed blocks
# ---------------------------------------------------------------------------

INGRESS_PORT_CLOSED_APP_DATA = {
    "model": '"testing-model"',
    "name": '"testing-app"',
    "port": "8080",
    "is_port_open": "false",
}
INGRESS_PORT_CLOSED_UNITS_DATA = {0: {"host": '"test.local"', "ip": '"10.0.0.1"'}}


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_adapter_port_closed_creates_selector_service(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    mock_lightkube: "LightkubeClient",
) -> None:
    """
    arrange: ingress relation with is_port_open=False.
    act: trigger config-changed.
    assert: status is Active("Ready"); a selector Service is created with the
        target app's pod selector and the backend port; the HTTPRoute backendRef
        uses the selector Service name, not the requirer app name.
    """
    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_PORT_CLOSED_APP_DATA,
                remote_units_data=INGRESS_PORT_CLOSED_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")

    apply_calls = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    svc_calls = [c for c in apply_calls if isinstance(c.args[0], Service)]
    assert len(svc_calls) == 1
    svc: Service = svc_calls[0].args[0]
    assert svc.metadata is not None
    assert svc.metadata.name == "ingress-configurator-testing-app"
    assert svc.metadata.labels is not None
    assert svc.metadata.labels.get(MANAGED_BY_LABEL) == "ingress-configurator"
    assert svc.spec is not None
    assert svc.spec.selector == {"app.kubernetes.io/name": "testing-app"}
    assert svc.spec.ports is not None
    assert svc.spec.ports[0].port == 8080

    http_route_calls = [c for c in apply_calls if not isinstance(c.args[0], Service)]
    assert http_route_calls, "no HTTPRoute was applied"
    for call in http_route_calls:
        resource = call.args[0]
        backend_ref = resource.spec["rules"][0].get("backendRefs")
        if backend_ref is not None:
            assert backend_ref[0]["name"] == "ingress-configurator-testing-app"


def test_gateway_route_adapter_second_reconcile_preserves_endpoint_slice(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    mock_lightkube: "LightkubeClient",
) -> None:
    """
    arrange: a closed-port ingress backend and a Kubernetes-managed EndpointSlice
        carrying the Service's propagated managed-by label.
    act: reconcile once with config-changed and again with update-status.
    assert: both reconciliations are Active, the selector Service is reapplied,
        and the charm never lists or deletes the EndpointSlice.
    """
    endpoint_slice = MagicMock()
    endpoint_slice.metadata.name = "ingress-configurator-testing-app-randomhash"
    endpoint_slice.metadata.labels = {
        MANAGED_BY_LABEL: "ingress-configurator",
        "kubernetes.io/service-name": "ingress-configurator-testing-app",
        "endpointslice.kubernetes.io/managed-by": "endpointslice-controller.k8s.io",
    }

    def list_side_effect(resource_type: type, **_: object) -> list:
        if resource_type is EndpointSlice:
            return [endpoint_slice]
        return []

    mock_lightkube.list.side_effect = list_side_effect  # type: ignore[attr-defined]

    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_PORT_CLOSED_APP_DATA,
                remote_units_data=INGRESS_PORT_CLOSED_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    first_out = context_k8s.run(context_k8s.on.config_changed(), state)
    second_out = context_k8s.run(context_k8s.on.update_status(), first_out)

    assert first_out.unit_status == ops.testing.ActiveStatus("Ready")
    assert second_out.unit_status == ops.testing.ActiveStatus("Ready")
    selector_service_calls = [
        call
        for call in mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
        if isinstance(call.args[0], Service)
    ]
    assert len(selector_service_calls) == 2
    assert all(
        call.args[0].metadata.name == "ingress-configurator-testing-app"
        for call in selector_service_calls
    )
    assert all(call.args[0] is not EndpointSlice for call in mock_lightkube.list.call_args_list)  # type: ignore[attr-defined]
    assert all(call.args[0] is not EndpointSlice for call in mock_lightkube.delete.call_args_list)  # type: ignore[attr-defined]


def test_gateway_route_port_open_cleans_up_stale_headless_resources(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    mock_lightkube: "LightkubeClient",
) -> None:
    """
    arrange: ingress relation with is_port_open=True; mock client.list returns a
        stale headless Service left over from a previous integrator mode run.
    act: trigger config-changed.
    assert: status is Active; the stale headless Service is deleted.
    """
    stale_svc = MagicMock()
    stale_svc.metadata.name = "ingress-configurator-headless"

    def list_side_effect(resource_type: type, labels: dict | None = None, **_: object) -> list:
        if (
            resource_type is Service
            and labels
            and labels.get(MANAGED_BY_LABEL) == "ingress-configurator"
        ):
            return [stale_svc]
        return []

    mock_lightkube.list.side_effect = list_side_effect  # type: ignore[attr-defined]

    state = ops.testing.State(
        config={"hostname": "example.com"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    mock_lightkube.delete.assert_called_once_with(  # type: ignore[attr-defined]
        Service, name="ingress-configurator-headless", namespace=ANY
    )


# ---------------------------------------------------------------------------
# Integrator mode tests
# ---------------------------------------------------------------------------

GATEWAY_ROUTE_INTEGRATOR_CONFIG: dict[str, str | int | float | bool] = {
    "hostname": "example.com",
    "backend-addresses": "10.0.0.1,10.0.0.2",
    "backend-ports": "8080",
}


@pytest.mark.usefixtures("mock_lightkube")
@pytest.mark.parametrize(
    "relations",
    [
        pytest.param(
            [
                ops.testing.Relation(
                    endpoint="gateway-route",
                    remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
                ),
            ],
            id="backend-config-only",
        ),
        pytest.param(
            [
                ops.testing.Relation(
                    endpoint="ingress",
                    remote_app_data=INGRESS_REMOTE_APP_DATA,
                    remote_units_data=INGRESS_REMOTE_UNITS_DATA,
                ),
                ops.testing.Relation(
                    endpoint="gateway-route",
                    remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
                ),
            ],
            id="backend-config-with-ingress",
        ),
    ],
)
def test_gateway_route_backend_config_blocked(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    relations: list,
) -> None:
    """
    arrange: backend config set (with or without an ingress relation) alongside gateway-route.
    act: trigger config-changed.
    assert: status is Blocked with the message indicating backend config is unsupported.
    """
    state = ops.testing.State(
        config=GATEWAY_ROUTE_INTEGRATOR_CONFIG,
        relations=relations,
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "Backend config not supported with gateway-route; use an ingress relation."
    )


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_publishes_url_using_gateway_address_when_no_hostname(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: no hostname in config; provider data includes gateway_address.
    act: trigger config-changed.
    assert: the ingress URL is published using the gateway_address.
    """
    state = ops.testing.State(
        config={"paths": "/app"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"disabled"',
                    "gateway_address": '"10.0.0.100"',
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    ingress_app_data: dict[str, str] = out.get_relations("ingress")[0].local_app_data
    published = json.loads(ingress_app_data["ingress"])
    assert published["url"] == "http://10.0.0.100/app"


STRIP_PREFIX_FILTER = {
    "type": "URLRewrite",
    "urlRewrite": {"path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}},
}


def test_ingress_requirer_strip_prefix_adds_url_rewrite_filter(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: ingress requirer publishes strip-prefix=true, https disabled, paths=/app1.
    act: trigger config-changed.
    assert: the single HTTPRoute rule carries the URLRewrite/ReplacePrefixMatch filter.
    """
    state = ops.testing.State(
        config={"hostname": "example.com", "paths": "/app1"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data={**INGRESS_REMOTE_APP_DATA, "strip-prefix": "true"},
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"disabled"',
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    (single_call,) = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    rule = single_call.args[0].spec["rules"][0]
    assert rule["matches"][0]["path"]["value"] == "/app1"
    assert STRIP_PREFIX_FILTER in rule["filters"]


def test_gateway_route_requirer_strip_prefix_applies_to_https_route(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: ingress requirer publishes strip-prefix=true and https_mode is "enabled".
    act: trigger config-changed.
    assert: both the HTTP and HTTPS forwarding routes carry the URLRewrite filter.
    """
    state = ops.testing.State(
        config={"hostname": "example.com", "paths": "/app1"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data={**INGRESS_REMOTE_APP_DATA, "strip-prefix": "true"},
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data={
                    "gateway_name": '"my-gateway"',
                    "gateway_model": '"gateway-model"',
                    "https_mode": '"enabled"',
                    "endpoints": json.dumps([]),
                },
            ),
        ],
        leader=True,
    )

    context_k8s.run(context_k8s.on.config_changed(), state)

    http_call, https_call = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    assert STRIP_PREFIX_FILTER in http_call.args[0].spec["rules"][0]["filters"]
    assert STRIP_PREFIX_FILTER in https_call.args[0].spec["rules"][0]["filters"]


def test_gateway_route_requirer_strip_prefix_not_applied_to_redirect_rule(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: ingress requirer publishes strip-prefix=true and https_mode is "enforced".
    act: trigger config-changed.
    assert: the HTTP route only redirects (no URLRewrite), the HTTPS route strips the prefix.
    """
    state = ops.testing.State(
        config={"hostname": "example.com", "paths": "/app1"},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data={**INGRESS_REMOTE_APP_DATA, "strip-prefix": "true"},
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA,
            ),
        ],
        leader=True,
    )

    context_k8s.run(context_k8s.on.config_changed(), state)

    http_call, https_call = mock_lightkube.apply.call_args_list  # type: ignore[attr-defined]
    http_rule = http_call.args[0].spec["rules"][0]
    assert STRIP_PREFIX_FILTER not in http_rule["filters"]
    assert any(f["type"] == "RequestRedirect" for f in http_rule["filters"])
    https_rule = https_call.args[0].spec["rules"][0]
    assert STRIP_PREFIX_FILTER in https_rule["filters"]


L4_ROUTES = json.dumps(
    [
        {
            "name": "mqtts",
            "protocol": "tls-terminate",
            "port": 8883,
            "hostname": "mqtt.example.com",
            "service": "emqx",
            "service_port": 1883,
        },
        {
            "name": "quic",
            "protocol": "udp",
            "port": 14567,
            "service": "emqx",
            "service_port": 14567,
        },
    ]
)


def _provider_data(accepted: list[str]) -> dict[str, str]:
    return {**GATEWAY_ROUTE_PROVIDER_DATA, "l4_listeners": json.dumps(accepted)}


def _patched_names(client: "LightkubeClient") -> list[str]:
    return [call.args[1] for call in client.patch.call_args_list]  # type: ignore[attr-defined]


def test_gateway_route_l4_only_mode(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: l4-routes set, no ingress relation, provider accepting both listeners.
    act: trigger config-changed.
    assert: the listeners are requested without a hostname, both routes are applied and the
        status is Active.
    """
    state = ops.testing.State(
        config={"l4-routes": L4_ROUTES},
        relations=[
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=_provider_data(["tls-terminate-8883", "udp-14567"]),
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    app_data: dict[str, str] = out.get_relations("gateway-route")[0].local_app_data
    assert json.loads(app_data["hostname"]) is None
    assert [item["port"] for item in json.loads(app_data["l4_listeners"])] == [8883, 14567]
    assert sorted(_patched_names(mock_lightkube)) == [
        "ingress-configurator-l4-mqtts",
        "ingress-configurator-l4-quic",
    ]
    mock_lightkube.apply.assert_not_called()  # type: ignore[attr-defined]


def test_gateway_route_l4_only_waits_for_rejected_listener(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: l4-routes set and a provider that only accepted the UDP listener.
    act: trigger config-changed.
    assert: only the accepted route is applied and the status names the missing listener.
    """
    state = ops.testing.State(
        config={"l4-routes": L4_ROUTES},
        relations=[
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=_provider_data(["udp-14567"]),
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.WaitingStatus(
        "Waiting for the gateway to accept: tls-terminate-8883"
    )
    assert _patched_names(mock_lightkube) == ["ingress-configurator-l4-quic"]


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_l4_only_waits_for_provider_data(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: l4-routes set and a gateway-route relation without provider data.
    act: trigger config-changed.
    assert: the listeners are published and the charm waits.
    """
    state = ops.testing.State(
        config={"l4-routes": L4_ROUTES},
        relations=[ops.testing.Relation(endpoint="gateway-route")],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert isinstance(out.unit_status, ops.testing.WaitingStatus)
    app_data: dict[str, str] = out.get_relations("gateway-route")[0].local_app_data
    assert "l4_listeners" in app_data


@pytest.mark.usefixtures("mock_lightkube")
def test_gateway_route_invalid_l4_routes(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: l4-routes that is not valid JSON.
    act: trigger config-changed.
    assert: the unit is blocked with the reason.
    """
    state = ops.testing.State(
        config={"l4-routes": "{oops"},
        relations=[
            ops.testing.Relation(
                endpoint="gateway-route", remote_app_data=GATEWAY_ROUTE_PROVIDER_DATA
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert isinstance(out.unit_status, ops.testing.BlockedStatus)
    assert out.unit_status.message.startswith("Invalid l4-routes:")


def test_gateway_route_adapter_mode_with_l4_routes(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"], mock_lightkube: "LightkubeClient"
):
    """
    arrange: an ingress relation, a hostname and l4-routes.
    act: trigger config-changed.
    assert: the HTTPRoutes and the accepted L4 routes are applied and the requirer data carries
        both the hostname and the listeners.
    """
    state = ops.testing.State(
        config={"hostname": "example.com", "l4-routes": L4_ROUTES},
        relations=[
            ops.testing.Relation(
                endpoint="ingress",
                remote_app_data=INGRESS_REMOTE_APP_DATA,
                remote_units_data=INGRESS_REMOTE_UNITS_DATA,
            ),
            ops.testing.Relation(
                endpoint="gateway-route",
                remote_app_data=_provider_data(["tls-terminate-8883", "udp-14567"]),
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    app_data: dict[str, str] = out.get_relations("gateway-route")[0].local_app_data
    assert app_data["hostname"] == '"example.com"'
    assert len(json.loads(app_data["l4_listeners"])) == 2
    assert mock_lightkube.apply.call_count == 2  # type: ignore[attr-defined]
    assert len(_patched_names(mock_lightkube)) == 2
