# Copyright 2025 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the ingress configurator charm."""

import json
import logging
from itertools import combinations
from typing import TYPE_CHECKING
from unittest.mock import ANY, MagicMock

import ops.testing
import pytest
from charms.content_cache.v0.cache_config import decrypt_s3_credentials, encrypt_s3_credentials
from cryptography.fernet import Fernet
from lightkube.models.meta_v1 import ObjectMeta
from lightkube.resources.core_v1 import Service

if TYPE_CHECKING:
    from charm import IngressConfiguratorCharm


def _stale_nodeport_service() -> Service:
    """Build a Service as left behind by the Kubernetes adapter mode of this charm."""
    return Service(
        metadata=ObjectMeta(
            name="stale-service", annotations={"owning-charm": "ingress-configurator"}
        )
    )


def test_block_when_multiple_units(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: prepare a valid state for a charm application with two planned units.
    act: trigger a config changed event.
    assert: status is blocked because multiple units are not supported.
    """
    charm_state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
        planned_units=2,
    )

    out = context_machine.run(context_machine.on.config_changed(), charm_state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "Deploying more than one unit is not supported."
    )


def test_config_changed_invalid_state(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: prepare some state with invalid backend-addresses.
    act: trigger a config changed event.
    assert: status is blocked.
    """
    charm_state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1,invalid", "backend-ports": "8080"},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), charm_state)

    assert isinstance(out.unit_status, ops.testing.BlockedStatus)


def test_invalid_config_sets_blocked_status_and_logs_error(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    caplog: pytest.LogCaptureFixture,
):
    """Block invalid HTTP configuration and log the failure with a traceback."""
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": ""},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("1 validation error; see debug-log")
    assert any(message.startswith("Invalid haproxy-route config:") for message in caplog.messages)
    assert any(record.exc_info is not None for record in caplog.records)


@pytest.mark.parametrize(
    "relation, config",
    [
        (
            "haproxy-route",
            {"backend-ports": "99999,99998"},
        ),
        (
            "haproxy-route-tcp",
            {
                "tcp-backend-addresses": "invalid",
                "tcp-frontend-port": 8443,
                "tcp-backend-port": 443,
                "tcp-hostname": "invalid hostname!",
            },
        ),
    ],
)
def test_multiple_config_errors_are_reported_once(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    caplog: pytest.LogCaptureFixture,
    relation: str,
    config: dict,
):
    """Summarize multiple configuration errors and log the failure once."""
    defaults = (
        {"backend-addresses": "10.0.0.1", "backend-ports": "8080"}
        if relation == "haproxy-route"
        else {}
    )
    state = ops.testing.State(
        config={**defaults, **config},
        relations=[ops.testing.Relation(relation)],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus("2 validation errors; see debug-log")
    assert any(message.startswith(f"Invalid {relation} config:") for message in caplog.messages)
    assert any(record.exc_info is not None for record in caplog.records)
    assert [record.name for record in caplog.records if record.levelno >= logging.ERROR] == [
        "charm"
    ]


def test_config_changed_ingress_relation_not_ready(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: prepare state with haproxy-route and an ingress relation whose requirer
        hasn't populated the databag yet (empty remote app data).
    act: trigger a config-changed event.
    assert: the unit is waiting, not blocked or erroring.
    """
    charm_state = ops.testing.State(
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation("ingress"),
        ],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), charm_state)

    assert out.unit_status == ops.testing.WaitingStatus("Waiting for ingress relation data.")


@pytest.mark.parametrize(
    "context_fixture",
    [
        pytest.param("context_machine", id="machine"),
        pytest.param("context_k8s", id="k8s"),
    ],
)
def test_config_changed_adapter_with_backend_addresses_conflict(
    context_fixture: str,
    request: pytest.FixtureRequest,
):
    """
    arrange: ingress relation is ready (adapter mode trigger) and backend-addresses config is
        also set (integrator mode trigger). Applies to both machine and Kubernetes substrates.
    act: trigger config-changed.
    assert: status is Blocked — no valid mode can be determined.
    """
    context = request.getfixturevalue(context_fixture)
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "ingress",
                remote_app_data={
                    "model": '"test-model"',
                    "name": '"some-app"',
                    "port": "8080",
                },
                remote_units_data={0: {"host": '"host.example"', "ip": '"10.1.0.1"'}},
            ),
        ],
        leader=True,
    )

    out = context.run(context.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "Remove backend config or the ingress relation - only one can be used at a time."
    )


def test_config_changed_no_valid_mode(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: haproxy-route relation exists but neither an ingress relation nor backend-addresses
        and backend-ports config are present (machine substrate).
    act: trigger config-changed.
    assert: status is Blocked — no valid mode can be determined.
    """
    state = ops.testing.State(
        config={},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "Ingress relation or backend config required."
    )


@pytest.mark.usefixtures("mock_lightkube")
def test_config_changed_kubernetes_without_ingress_relation(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: prepare state with haproxy-route but neither an ingress relation nor backend config
        on a Kubernetes substrate.
    act: trigger a config-changed event.
    assert: the unit is blocked because no mode can be determined.
    """
    charm_state = ops.testing.State(
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), charm_state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "Ingress relation or backend config required."
    )


def test_config_changed_kubernetes_without_ingress_relation_removes_nodeports(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    mock_lightkube: MagicMock,
):
    """
    arrange: prepare state with haproxy-route but no ingress relation and no backend config on a
        Kubernetes substrate, with a NodePort Service left over from adapter mode.
    act: trigger a config-changed event.
    assert: the stale Service is deleted and the unit is blocked.
    """
    mock_lightkube.list.return_value = [_stale_nodeport_service()]
    charm_state = ops.testing.State(
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), charm_state)

    mock_lightkube.delete.assert_called_once_with(Service, name="stale-service")
    assert out.unit_status == ops.testing.BlockedStatus(
        "Ingress relation or backend config required."
    )


@pytest.mark.usefixtures("mock_lightkube")
def test_config_changed_kubernetes_integrator_with_cache_config(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: Kubernetes substrate, backend config, haproxy-route and cache-config, no ingress.
    act: trigger a config-changed event.
    assert: the unit is active, the backend is sent to content-cache and the cache address
        is published to haproxy-route.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "443"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    assert haproxy_data["hosts"] == '["10.1.0.5"]'
    assert haproxy_data["ports"] == "[9000]"
    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert json.loads(cache_data["backends"]) == ["http://10.0.0.1:443"]


def test_config_changed_kubernetes_integrator_removes_nodeports(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
    mock_lightkube: MagicMock,
):
    """
    arrange: Kubernetes substrate, backend config and haproxy-route, no ingress relation, with a
        NodePort Service left over from adapter mode.
    act: trigger a config-changed event.
    assert: the stale Service is deleted and the unit is active in integrator mode.
    """
    mock_lightkube.list.return_value = [_stale_nodeport_service()]
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "443"},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_k8s.run(context_k8s.on.config_changed(), state)

    mock_lightkube.delete.assert_called_once_with(Service, name="stale-service")
    assert out.unit_status == ops.testing.ActiveStatus("Ready")


def test_config_changed_integrator(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: prepare some valid state for an integrator.
    act: trigger a config changed event.
    assert: status is active.
    """
    charm_state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1,10.0.0.2", "backend-ports": "8080"},
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), charm_state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")


def test_protocol_propagated_to_haproxy(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """Valid protocol should be copied from config to haproxy-route relation"""
    in_ = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "80",
            "backend-protocol": "https",
        },
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), in_)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    assert out.get_relations("haproxy-route")[0].local_app_data == {
        "service": ANY,
        "ports": "[80]",
        "hosts": '["10.0.0.1"]',
        "protocol": '"https"',
    }


def test_external_grpc_port_propagated_to_haproxy(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """Valid external-grpc-port should be copied from config to haproxy-route relation"""
    in_ = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "80",
            "backend-protocol": "https",
            "external-grpc-port": 50051,
        },
        relations=[ops.testing.Relation("haproxy-route")],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), in_)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    assert out.get_relations("haproxy-route")[0].local_app_data == {
        "service": ANY,
        "ports": "[80]",
        "hosts": '["10.0.0.1"]',
        "protocol": '"https"',
        "external_grpc_port": "50051",
    }


class TestGetProxiedEndpointAction:
    """Test "get-proxied-endpoints" Action"""

    @pytest.mark.parametrize(
        "endpoints",
        [
            pytest.param(
                '["https://fqdn.example/"]',
                id="single_endpoint",
            ),
            pytest.param(
                '["https://fqdn.example/", "https://fqdn2.example/"]',
                id="multiple_endpoints",
            ),
        ],
    )
    def test_nominal(
        self,
        endpoints: str,
        context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    ) -> None:
        """
        arrange: prepare state with haproxy relation
        act: trigger a get-proxied-endpoint action.
        assert: returns endpoint.
        """
        charm_state = ops.testing.State(
            config={"backend-addresses": "10.0.0.1", "backend-ports": "80"},
            relations=[
                ops.testing.Relation(
                    "haproxy-route",
                    remote_app_data={"endpoints": endpoints},
                ),
            ],
            leader=True,
            unit_status=ops.testing.ActiveStatus(),
        )
        context_machine.run(context_machine.on.action("get-proxied-endpoints"), charm_state)

        out = context_machine.action_results

        assert out == {"endpoints": endpoints}, "Unexpected action results."

    def test_no_endpoints(
        self,
        context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    ) -> None:
        """
        arrange: prepare state with haproxy relation
        act: trigger a get-proxied-endpoint action.
        assert: returns endpoint.
        """
        charm_state = ops.testing.State(
            config={"backend-addresses": "10.0.0.1", "backend-ports": "80"},
            relations=[
                ops.testing.Relation(
                    "haproxy-route",
                    remote_app_data={"endpoints": ""},
                ),
            ],
            leader=True,
            unit_status=ops.testing.ActiveStatus(),
        )
        context_machine.run(context_machine.on.action("get-proxied-endpoints"), charm_state)

        out = context_machine.action_results

        assert out == {"endpoints": {}}, "Unexpected action results."

    def test_no_haproxy_route_relation(
        self,
        context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    ) -> None:
        """
        arrange: prepare state with no haproxy relation.
        act: trigger a get-proxied-endpoint action.
        assert: Action returns empty dict.
        """
        charm_state = ops.testing.State(
            config={"backend-addresses": "10.0.0.1", "backend-ports": "80"},
            relations=[],
            leader=True,
            unit_status=ops.testing.ActiveStatus(),
        )
        with pytest.raises(ops.testing.ActionFailed) as excinfo:
            context_machine.run(context_machine.on.action("get-proxied-endpoints"), charm_state)
        assert str(excinfo.value) == "Missing haproxy-route relation."


def test_is_kubernetes_returns_true_when_no_machine_id(
    context_k8s: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: create a context without a machine_id (Kubernetes substrate)
    act: run any event and inspect the charm instance
    assert: is_kubernetes() returns True
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "80"},
        leader=True,
    )

    with context_k8s(context_k8s.on.config_changed(), state) as manager:
        assert manager.charm.is_kubernetes() is True


def test_is_kubernetes_returns_false_when_machine_id_is_set(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: create a context with a machine_id set (machine substrate)
    act: run any event and inspect the charm instance
    assert: is_kubernetes() returns False
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "80"},
        leader=True,
    )

    with context_machine(context_machine.on.config_changed(), state) as manager:
        assert manager.charm.is_kubernetes() is False


def test_haproxy_route(context_machine: ops.testing.Context["IngressConfiguratorCharm"]):
    """Valid protocol should be copied from config to haproxy-route-tcp relation."""
    in_ = ops.testing.State(
        config={
            "tcp-backend-addresses": "10.0.0.1",
            "tcp-frontend-port": 4000,
            "tcp-backend-port": 5000,
            "tcp-tls-terminate": True,
            "tcp-hostname": "example.com",
            "tcp-retry-count": 3,
            "tcp-retry-redispatch": True,
            "tcp-load-balancing-algorithm": "source",
            "tcp-load-balancing-consistent-hashing": True,
        },
        relations=[ops.testing.Relation("haproxy-route-tcp")],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), in_)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    application_data: dict = dict(out.get_relations("haproxy-route-tcp")[0].local_app_data)
    assert application_data["port_mapping"] == '"4000:5000"'
    assert application_data["hosts"] == '["10.0.0.1"]'
    assert application_data["sni"] == '"example.com"'
    assert json.loads(application_data["retry"]) == {"count": 3, "redispatch": True}
    assert json.loads(application_data["load_balancing"]) == {
        "algorithm": "source",
        "consistent_hashing": True,
    }


def test_haproxy_route_tcp_blocked_with_ingress(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: haproxy-route-tcp relation exists with an ingress relation.
    act: trigger config-changed.
    assert: status is Blocked with a message that haproxy-route-tcp cannot be used with ingress.
    """
    state = ops.testing.State(
        config={
            "tcp-backend-addresses": "10.0.0.1",
            "tcp-frontend-port": 4000,
            "tcp-backend-port": 5000,
        },
        relations=[
            ops.testing.Relation("haproxy-route-tcp"),
            ops.testing.Relation("ingress"),
        ],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert isinstance(out.unit_status, ops.testing.BlockedStatus)
    assert (
        out.unit_status.message
        == "haproxy-route-tcp cannot be used with ingress relation. Use integrator mode only."
    )


@pytest.mark.parametrize(
    ("relation1", "relation2"),
    [
        pytest.param(r1, r2, id=f"{r1} and {r2}")
        for r1, r2 in combinations(["haproxy-route", "haproxy-route-tcp", "gateway-route"], 2)
    ],
)
def test_routes_mutual_exclusivity(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    relation1: str,
    relation2: str,
):
    """
    arrange: both multiple relations are present.
    act: trigger config-changed.
    assert: status is Blocked about only one route type supported.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation(relation1),
            ops.testing.Relation(relation2),
        ],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert isinstance(out.unit_status, ops.testing.BlockedStatus)
    assert (
        out.unit_status.message
        == "Only one route relation type should exist (haproxy-route, haproxy-route-tcp, or gateway-route)."
    )


@pytest.mark.parametrize(
    ("context_fixture", "unsupported_relation", "expected_message"),
    [
        pytest.param(
            "context_machine",
            "haproxy-route-tcp",
            "cache-config is not supported for the haproxy-route-tcp relation",
            id="haproxy-route-tcp",
        ),
        pytest.param(
            "context_k8s",
            "gateway-route",
            "cache-config is not supported for the gateway-route relation",
            id="gateway-route",
        ),
    ],
)
def test_cache_config_unsupported_for_route(
    context_fixture: str,
    unsupported_relation: str,
    expected_message: str,
    request: pytest.FixtureRequest,
):
    """
    arrange: cache-config and an unsupported route relation are both present.
    act: trigger config-changed.
    assert: BlockedStatus explaining that cache-config does not support that route.
    """
    context = request.getfixturevalue(context_fixture)
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation(unsupported_relation),
            ops.testing.Relation("cache-config"),
        ],
        leader=True,
    )
    out = context.run(context.on.config_changed(), state)
    assert out.unit_status == ops.testing.BlockedStatus(expected_message)


@pytest.mark.parametrize(
    "cache_backend",
    [
        pytest.param(None, id="missing"),
        pytest.param("not-a-url", id="malformed URL"),
        pytest.param("http://cache.example.com:9000", id="DNS name"),
        pytest.param("http://10.1.0.5:0", id="invalid port"),
    ],
)
def test_cache_config_without_usable_backend_keeps_relation_unpublished(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    cache_backend: str | None,
):
    """
    arrange: cache-config has no usable cache-backend, because it is missing or invalid.
    act: trigger config-changed.
    assert: reconciliation remains active without publishing HAProxy cache data.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={
                    0: {} if cache_backend is None else {"cache-backend": cache_backend}
                },
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)
    assert out.unit_status == ops.testing.WaitingStatus(
        "Waiting for cache backends data from content-cache."
    )
    assert out.get_relations("haproxy-route")[0].local_app_data == {}


def test_cache_config_invalid_fail_timeout_is_blocked(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config relation present with an invalid cache-fail-timeout value.
    act: trigger config-changed.
    assert: BlockedStatus — invalid cache-config configuration.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "cache-fail-timeout": "not-a-time",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation("cache-config"),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)
    assert out.unit_status == ops.testing.BlockedStatus("Invalid cache-config configuration")


def test_cache_config_terabyte_max_size_is_blocked(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config relation present with a cache-max-size using the unsupported
        terabyte unit (nginx's proxy_cache_path max_size only supports k, m or g).
    act: trigger config-changed.
    assert: BlockedStatus — invalid cache-config configuration.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "cache-max-size": "1t",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation("cache-config"),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)
    assert out.unit_status == ops.testing.BlockedStatus("Invalid cache-config configuration")


@pytest.mark.parametrize(
    ("cache_backend", "expected_port", "expected_protocol", "config"),
    [
        pytest.param(
            "http://10.1.0.5:9000",
            9000,
            None,
            {},
            id="http",
        ),
        pytest.param(
            "https://10.1.0.5:9443",
            9443,
            '"https"',
            {"hostname": "myapp.example.com"},
            id="https",
        ),
    ],
)
def test_cache_config_replaces_backends_when_available(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    cache_backend: str,
    expected_port: int,
    expected_protocol: str | None,
    config: dict[str, str],
):
    """
    arrange: cache-config relation present, content-cache has written a cache-backend.
    act: trigger config-changed.
    assert: ActiveStatus, backends replaced with content-cache address and protocol.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            **config,
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": cache_backend}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    assert haproxy_data["hosts"] == '["10.1.0.5"]'
    assert haproxy_data["ports"] == f"[{expected_port}]"
    if expected_protocol is None:
        # Library omits protocol from the databag when it is the default ("http").
        assert "protocol" not in haproxy_data
    else:
        assert haproxy_data["protocol"] == expected_protocol


def test_cache_config_sends_relation_data_to_content_cache(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config relation present with content-cache backends available.
    act: trigger config-changed.
    assert: ingress-configurator wrote backends to the cache-config app databag.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "cache-proxy-cache-valid": "200 1h",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    cache_config_rel = out.get_relations("cache-config")[0]
    local_app_data: dict = dict(cache_config_rel.local_app_data)
    assert json.loads(local_app_data["backends"]) == ["http://10.0.0.1:8080"]
    assert "backend_hostname" not in local_app_data
    assert local_app_data["healthcheck_ssl_verify"] == "true"
    assert json.loads(local_app_data["proxy_cache_valid"]) == ["200 1h"]
    assert local_app_data["cache_inactive"] == "10m"
    assert "cache_max_size" not in local_app_data


def test_cache_config_sends_cache_inactive_and_max_size_to_content_cache(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config relation present with cache-inactive/cache-max-size configured.
    act: trigger config-changed.
    assert: ingress-configurator wrote both values to the cache-config app databag.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "cache-inactive": "1h",
            "cache-max-size": "2g",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    cache_config_rel = out.get_relations("cache-config")[0]
    local_app_data: dict = dict(cache_config_rel.local_app_data)
    assert local_app_data["cache_inactive"] == "1h"
    assert local_app_data["cache_max_size"] == "2g"


def test_cache_config_backend_hostname_config_overrides_frontend_hostname(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: both hostname (frontend/SNI) and cache-backend-hostname (origin backend) are
             configured with different values.
    act: trigger config-changed.
    assert: the cache-config relation carries cache-backend-hostname, not hostname, so
            content-cache uses the origin's own hostname for backend TLS verification.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "hostname": "blog.ubuntu.com",
            "cache-backend-hostname": "blog.ubuntu.internal",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    cache_config_rel = out.get_relations("cache-config")[0]
    local_app_data: dict = dict(cache_config_rel.local_app_data)
    assert local_app_data["backend_hostname"] == "blog.ubuntu.internal"


def test_cache_config_backend_hostname_unset_when_cache_backend_hostname_not_configured(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: hostname (frontend/SNI) is configured but cache-backend-hostname is unset;
             backend-protocol is http, so backend_hostname is not required.
    act: trigger config-changed.
    assert: backend_hostname is omitted from the cache-config relation -- it no longer falls
            back to hostname, since hostname is a distinct, unrelated concept (frontend/SNI
            hostname for haproxy, not the origin backend's hostname).
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "hostname": "myapp.example.com",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    cache_config_rel = out.get_relations("cache-config")[0]
    local_app_data: dict = dict(cache_config_rel.local_app_data)
    assert "backend_hostname" not in local_app_data


def test_cache_config_https_backend_requires_cache_backend_hostname(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: backend-protocol is https but cache-backend-hostname is unset (hostname is set,
             but must not be used as a fallback).
    act: trigger config-changed.
    assert: BlockedStatus, since content-cache needs an explicit backend hostname to verify
            the origin's TLS certificate and set the Host header over HTTPS.
    """
    state = ops.testing.State(
        config={
            "backend-addresses": "10.0.0.1",
            "backend-ports": "8080",
            "backend-protocol": "https",
            "hostname": "myapp.example.com",
        },
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "cache-backend-hostname config required when backend-protocol is https "
        "(content-cache needs it for backend TLS verification and Host header)"
    )


def test_cache_config_derives_hosts_and_ports_from_every_cache_backend(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config with two content-cache units, both sharing the same port
             (as guaranteed by content-cache's peer-coordinated port allocation).
    act: trigger config-changed.
    assert: every cache-backend URL contributes its host and its port, with no address
            or port dropped and none invented.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={
                    0: {"cache-backend": "http://10.1.0.5:9000"},
                    1: {"cache-backend": "http://10.1.0.6:9000"},
                },
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    # Each cache-backend URL maps to exactly one haproxy server entry.
    # The correct result is 2 backends, not a 2x2 Cartesian product of 4.
    assert sorted(json.loads(haproxy_data["hosts"])) == ["10.1.0.5", "10.1.0.6"]
    assert json.loads(haproxy_data["ports"]) == [9000]


def test_cache_config_mismatched_unit_ports_is_blocked(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config with two content-cache units reporting different ports for the
             same relation (violates the invariant that all units share one port per relation,
             e.g. a content-cache revision without the peer-coordinated port allocation).
    act: trigger config-changed.
    assert: BlockedStatus, since haproxy cannot route to a single backend across mismatched
            ports and mixing ports would silently produce an invalid Cartesian-like config.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={
                    0: {"cache-backend": "http://10.1.0.5:9000"},
                    1: {"cache-backend": "http://10.1.0.6:9001"},
                },
            ),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "content-cache units reported mismatched ports for the cache-config relation "
        "(expected a single shared port across all units): [9000, 9001]"
    )


def test_cache_config_removed_reverts_to_original_backends(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: no cache-config relation (simulates relation-broken completing).
    act: trigger config-changed.
    assert: ActiveStatus and haproxy-route uses the original backend address.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
        ],
        leader=True,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    assert haproxy_data["hosts"] == '["10.0.0.1"]'
    assert haproxy_data["ports"] == "[8080]"


def test_cache_config_non_leader_does_not_write_app_databag(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: cache-config relation present with cache-backend available, leader=False.
    act: trigger config-changed.
    assert: charm does not crash; cache-config app databag is not written by non-leader.
    """
    state = ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080"},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
            ),
        ],
        leader=False,
    )
    out = context_machine.run(context_machine.on.config_changed(), state)

    # Non-leader still gets WaitingStatus (it read the cache-backend, but haproxy-route
    # app databag is also leader-only — non-leader reaches ActiveStatus only if the
    # haproxy-route write is also guarded; here we assert it does not crash).
    cache_rel = out.get_relations("cache-config")[0]
    assert dict(cache_rel.local_app_data) == {}, "non-leader must not write app databag"


def _cache_backend_state(
    cache_backend: str,
    config: dict[str, str | int | float | bool] | None = None,
    leader: bool = True,
) -> ops.testing.State:
    """Build a state with haproxy-route and a content-cache unit publishing cache_backend.

    Args:
        cache_backend: The URL the content-cache unit publishes.
        config: Extra charm config entries merged over the integrator-mode defaults.
        leader: Whether this unit is the Juju leader.

    Returns:
        The ops.testing.State to run against.
    """
    return ops.testing.State(
        config={"backend-addresses": "10.0.0.1", "backend-ports": "8080", **(config or {})},
        relations=[
            ops.testing.Relation("haproxy-route"),
            ops.testing.Relation(
                "cache-config",
                remote_units_data={0: {"cache-backend": cache_backend}},
            ),
        ],
        leader=leader,
    )


@pytest.mark.parametrize(
    "cache_backend, expected_port",
    [
        pytest.param("http://[fd00::5]:9000", 9000, id="ipv6 with port"),
        pytest.param("http://[fd00::5]", 80, id="ipv6 without port"),
    ],
)
def test_cache_config_ipv6_cache_backend_is_unbracketed(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    cache_backend: str,
    expected_port: int,
):
    """
    arrange: content-cache publishes an IPv6 cache-backend, with and without a port.
    act: trigger config-changed.
    assert: ActiveStatus and the address reaches haproxy-route unbracketed, since
            HaproxyRouteState.backend_addresses only accepts the bare IPvAnyAddress form.
    """
    out = context_machine.run(
        context_machine.on.config_changed(), _cache_backend_state(cache_backend)
    )

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    assert json.loads(haproxy_data["hosts"]) == ["fd00::5"]
    assert json.loads(haproxy_data["ports"]) == [expected_port]


def test_cache_config_wildcard_hostname_with_http_origin_is_active(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: a wildcard hostname, which haproxy-route accepts, with an http origin.
    act: trigger config-changed.
    assert: ActiveStatus and no backend_hostname in the databag. backend_hostname is only
            for origin TLS verification, so sending a wildcard content-cache would reject
            for a plaintext origin would block on a value that is never used.
    """
    out = context_machine.run(
        context_machine.on.config_changed(),
        _cache_backend_state("http://10.1.0.5:9000", {"hostname": "*.example.com"}),
    )

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert "backend_hostname" not in cache_data


def test_cache_config_https_cache_backend_without_port_uses_443(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: content-cache publishes an https cache-backend with no explicit port.
    act: trigger config-changed.
    assert: ActiveStatus with port 443 and the https protocol, covering the portless
            path for https as the IPv6 cases cover it for http.
    """
    out = context_machine.run(
        context_machine.on.config_changed(),
        _cache_backend_state("https://10.1.0.5", {"hostname": "myapp.example.com"}),
    )

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    haproxy_data: dict = dict(out.get_relations("haproxy-route")[0].local_app_data)
    assert json.loads(haproxy_data["hosts"]) == ["10.1.0.5"]
    assert json.loads(haproxy_data["ports"]) == [443]
    assert haproxy_data["protocol"] == '"https"'


def test_cache_config_https_origin_sends_backend_hostname(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: an https origin with a non-wildcard hostname.
    act: trigger config-changed.
    assert: the databag carries backend_hostname, since content-cache needs it as
            proxy_ssl_name to verify the origin's certificate. This is the counterpart
            to the http case, where the key is deliberately omitted.
    """
    out = context_machine.run(
        context_machine.on.config_changed(),
        _cache_backend_state(
            "http://10.1.0.5:9000",
            {
                "hostname": "myapp.example.com",
                "backend-protocol": "https",
                "cache-backend-hostname": "origin.example.com",
            },
        ),
    )

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert cache_data["backend_hostname"] == "origin.example.com"


S3_BACKEND_CONFIG = {
    "backend-addresses": "10.0.0.1",
    "backend-ports": "443",
    "backend-protocol": "https",
    "cache-backend-hostname": "radosgw.example.com",
}


def _s3_relations(
    *,
    s3_info: dict | None = None,
    share_key: bool = True,
    cache_local_app_data: dict | None = None,
) -> tuple[list, list, str]:
    """Build s3-credentials and cache-config relations with their secrets.

    Args:
        s3_info: Non-secret connection info published by s3-integrator.
        share_key: Whether content-cache has shared its S3 encryption key.
        cache_local_app_data: Data this charm already published on cache-config.

    Returns:
        The relations, the secrets and the shared Fernet key.
    """
    s3_secret = ops.testing.Secret(tracked_content={"access-key": "AKID", "secret-key": "s3cr3t"})
    key = Fernet.generate_key().decode()
    key_secret = ops.testing.Secret(tracked_content={"encryption-key": key})
    requested = {"requested-secrets": json.dumps(["access-key", "secret-key"])}
    s3_relation = ops.testing.Relation(
        "s3-credentials",
        remote_app_name="s3-integrator",
        remote_app_data={
            "version": "1",
            "bucket": "example-cache-site",
            "region": "default",
            "endpoint": "https://radosgw.example.com",
            "secret-extra": s3_secret.id,
            **(s3_info or {}),
        },
        local_app_data=requested,
        local_unit_data=requested,
    )
    cache_relation = ops.testing.Relation(
        "cache-config",
        remote_app_data={"s3_encryption_secret": key_secret.id} if share_key else {},
        remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
        local_app_data=cache_local_app_data or {},
    )
    return [s3_relation, cache_relation], [s3_secret, key_secret], key


def test_s3_credentials_are_sent_encrypted_to_content_cache(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: s3-credentials with a bucket and keys, and content-cache sharing its key.
    act: trigger a config-changed event.
    assert: the bucket, region and credentials encrypted with the shared key are sent to
        content-cache, the keys are not in plain text, and the unit is active.
    """
    relations, secrets, key = _s3_relations()
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), *relations],
        secrets=secrets,
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert cache_data["s3_bucket"] == "example-cache-site"
    assert cache_data["s3_endpoint"] == "https://radosgw.example.com"
    assert cache_data["s3_region"] == "default"
    assert "s3cr3t" not in json.dumps(cache_data)
    assert decrypt_s3_credentials(key, cache_data["s3_credentials_encrypted"]) == (
        "example-cache-site",
        "AKID",
        "s3cr3t",
    )


def test_s3_encrypted_credentials_are_stable_across_reconciles(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: encrypted credentials already published for the current bucket and keys.
    act: trigger another config-changed event.
    assert: the published value is kept, so content-cache does not reload for nothing.
    """
    relations, secrets, _ = _s3_relations()
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), *relations],
        secrets=secrets,
        leader=True,
    )
    first = context_machine.run(context_machine.on.config_changed(), state)
    first_data: dict = dict(first.get_relations("cache-config")[0].local_app_data)
    published = first_data["s3_credentials_encrypted"]

    second = context_machine.run(context_machine.on.config_changed(), first)

    second_data: dict = dict(second.get_relations("cache-config")[0].local_app_data)
    assert second_data["s3_credentials_encrypted"] == published


def test_s3_credentials_are_re_encrypted_after_key_change(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: credentials published encrypted with a key content-cache no longer shares.
    act: trigger a config-changed event.
    assert: the credentials are encrypted again with the current key.
    """
    old_key = Fernet.generate_key().decode()
    stale = encrypt_s3_credentials(old_key, "example-cache-site", "AKID", "s3cr3t")
    relations, secrets, key = _s3_relations(
        cache_local_app_data={"s3_credentials_encrypted": stale}
    )
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), *relations],
        secrets=secrets,
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert cache_data["s3_credentials_encrypted"] != stale
    assert decrypt_s3_credentials(key, cache_data["s3_credentials_encrypted"]) == (
        "example-cache-site",
        "AKID",
        "s3cr3t",
    )


@pytest.mark.parametrize(
    "s3_remote_app_data, share_key",
    [
        pytest.param({"version": "1"}, True, id="s3-integrator sent nothing"),
        pytest.param({"bucket": ""}, True, id="no bucket"),
        pytest.param({"endpoint": ""}, True, id="no endpoint"),
        pytest.param({}, False, id="content-cache key not shared yet"),
    ],
)
def test_s3_not_ready_serves_without_s3(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    s3_remote_app_data: dict,
    share_key: bool,
):
    """
    arrange: s3-credentials related, but s3-integrator has not sent everything yet or
        content-cache has not shared its key; S3 fields were published earlier.
    act: trigger a config-changed event.
    assert: nothing is blocked: the cache-config is published without S3 fields (the earlier
        ones are erased), haproxy-route is published and the unit is ready.
    """
    relations, secrets, _ = _s3_relations(
        share_key=share_key,
        cache_local_app_data={"s3_bucket": "example-cache-site", "s3_credentials_encrypted": "x"},
    )
    s3_relation, cache_relation = relations
    if s3_remote_app_data.get("version"):
        s3_relation = ops.testing.Relation(
            "s3-credentials", remote_app_name="s3-integrator", remote_app_data=s3_remote_app_data
        )
    elif s3_remote_app_data:
        s3_relation = ops.testing.Relation(
            "s3-credentials",
            remote_app_name="s3-integrator",
            remote_app_data={**s3_relation.remote_app_data, **s3_remote_app_data},
            local_app_data=s3_relation.local_app_data,
            local_unit_data=s3_relation.local_unit_data,
        )
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), s3_relation, cache_relation],
        secrets=secrets,
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.ActiveStatus("Ready")
    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert cache_data["backends"]
    assert not {key for key in cache_data if key.startswith("s3_")}
    assert out.get_relations("haproxy-route")[0].local_app_data


@pytest.mark.parametrize(
    "s3_info, config, message",
    [
        pytest.param(
            {"endpoint": "https://s3.example.com"},
            {},
            "s3 endpoint host 's3.example.com' does not match cache-backend-hostname "
            "'radosgw.example.com'",
            id="endpoint hostname mismatch",
        ),
        pytest.param(
            {"endpoint": "http://radosgw.example.com"},
            {},
            "s3 endpoint scheme 'http' does not match backend-protocol 'https'",
            id="endpoint scheme mismatch",
        ),
        pytest.param(
            {"endpoint": "https://radosgw.example.com:8443"},
            {},
            "s3 endpoint port 8443 does not match backend-ports [443]",
            id="endpoint port mismatch",
        ),
        pytest.param(
            {"s3-uri-style": "host"},
            {},
            "s3-uri-style 'host' not supported, content-cache only supports 'path'",
            id="virtual-host style",
        ),
        pytest.param(
            {"endpoint": "http://radosgw.example.com"},
            {"cache-backend-hostname": "", "backend-protocol": "http", "backend-ports": "80"},
            "cache-backend-hostname config required with the s3-credentials relation "
            "(it is part of the S3 request signature)",
            id="no cache-backend-hostname",
        ),
    ],
)
def test_s3_blocked_on_unusable_configuration(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
    s3_info: dict,
    config: dict,
    message: str,
):
    """
    arrange: s3-credentials or backend configuration content-cache cannot use.
    act: trigger a config-changed event.
    assert: the unit is blocked with an explicit message.
    """
    relations, secrets, _ = _s3_relations(s3_info=s3_info)
    state = ops.testing.State(
        config={**S3_BACKEND_CONFIG, **config},
        relations=[ops.testing.Relation("haproxy-route"), *relations],
        secrets=secrets,
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(message)


def test_s3_requires_cache_config(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: s3-credentials related without cache-config.
    act: trigger a config-changed event.
    assert: the unit is blocked, as only content-cache uses the S3 credentials.
    """
    relations, secrets, _ = _s3_relations()
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), relations[0]],
        secrets=secrets,
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    assert out.unit_status == ops.testing.BlockedStatus(
        "s3-credentials relation requires the cache-config relation"
    )


def test_s3_fields_removed_without_s3_relation(
    context_machine: ops.testing.Context["IngressConfiguratorCharm"],
):
    """
    arrange: S3 fields published earlier on cache-config, and no s3-credentials relation.
    act: trigger a config-changed event.
    assert: the S3 fields are removed from the cache-config data.
    """
    cache_relation = ops.testing.Relation(
        "cache-config",
        remote_units_data={0: {"cache-backend": "http://10.1.0.5:9000"}},
        local_app_data={
            "s3_bucket": "example-cache-site",
            "s3_region": "default",
            "s3_credentials_encrypted": "token",
        },
    )
    state = ops.testing.State(
        config=S3_BACKEND_CONFIG,
        relations=[ops.testing.Relation("haproxy-route"), cache_relation],
        leader=True,
    )

    out = context_machine.run(context_machine.on.config_changed(), state)

    cache_data: dict = dict(out.get_relations("cache-config")[0].local_app_data)
    assert not {"s3_bucket", "s3_region", "s3_credentials_encrypted"} & set(cache_data)
