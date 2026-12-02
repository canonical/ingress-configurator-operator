# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the l4-routes option parser."""

import json

import pytest

from state.l4_routes import InvalidL4RoutesError, parse_l4_routes

MQTTS = {
    "name": "mqtts",
    "protocol": "tls-terminate",
    "port": 8883,
    "hostname": "mqtt.example.com",
    "service": "emqx",
    "service_port": 1883,
}
QUIC = {"name": "quic", "protocol": "udp", "port": 14567, "service": "emqx", "service_port": 14567}


def test_parse_l4_routes_empty():
    """
    arrange: unset and blank option values.
    act: parse them.
    assert: no routes.
    """
    assert parse_l4_routes(None) == ()
    assert parse_l4_routes("  ") == ()


def test_parse_l4_routes_builds_listeners():
    """
    arrange: a tls-terminate and a udp route.
    act: parse them.
    assert: listener names follow the gateway-route convention and tcp/udp listeners are built.
    """
    routes = parse_l4_routes(json.dumps([MQTTS, QUIC]))

    assert [route.listener_name for route in routes] == ["tls-terminate-8883", "udp-14567"]
    assert routes[0].listener.hostname == "mqtt.example.com"
    assert routes[1].listener.hostname is None


def test_parse_l4_routes_same_port_for_tcp_and_udp():
    """
    arrange: a tcp and a udp route on the same port.
    act: parse them.
    assert: both are accepted, the protocols do not share ports.
    """
    tunnel_tcp = {**QUIC, "name": "tunnel-tcp", "protocol": "tcp", "port": 4433}
    tunnel_udp = {**QUIC, "name": "tunnel-udp", "port": 4433}

    routes = parse_l4_routes(json.dumps([tunnel_tcp, tunnel_udp]))

    assert [route.listener_name for route in routes] == ["tcp-4433", "udp-4433"]


@pytest.mark.parametrize(
    "value, message",
    [
        pytest.param("{not json", "not valid JSON", id="malformed-json"),
        pytest.param('{"name": "x"}', "must be a JSON list", id="not-a-list"),
        pytest.param('["x"]', "must be an object", id="entry-not-an-object"),
        pytest.param(
            json.dumps([{k: v for k, v in QUIC.items() if k != "service"}]),
            "incomplete or malformed",
            id="missing-service",
        ),
        pytest.param(json.dumps([{**QUIC, "protocol": "sctp"}]), "malformed", id="bad-protocol"),
        pytest.param(json.dumps([{**QUIC, "name": "Not_A_Label"}]), "DNS label", id="bad-name"),
        pytest.param(json.dumps([{**QUIC, "port": 70000}]), "out of range", id="port-range"),
        pytest.param(
            json.dumps([{**QUIC, "protocol": "tcp", "port": 443}]), "reserved", id="reserved-port"
        ),
        pytest.param(
            json.dumps([{k: v for k, v in MQTTS.items() if k != "hostname"}]),
            "hostname is required",
            id="tls-without-hostname",
        ),
        pytest.param(json.dumps([QUIC, QUIC]), "duplicate route name", id="duplicate-name"),
        pytest.param(
            json.dumps([QUIC, {**QUIC, "name": "other"}]), "reuses udp-14567", id="duplicate-port"
        ),
    ],
)
def test_parse_l4_routes_rejects_invalid_values(value: str, message: str):
    """
    arrange: an invalid option value.
    act: parse it.
    assert: InvalidL4RoutesError is raised and the status message carries the reason.
    """
    with pytest.raises(InvalidL4RoutesError, match=message) as exc_info:
        parse_l4_routes(value)

    assert exc_info.value.juju_status_msg.startswith("Invalid l4-routes: ")
