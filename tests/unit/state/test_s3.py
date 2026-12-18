# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the S3 state."""

import pytest

from state.s3 import InvalidS3StateError, S3State

INFO = {
    "bucket": "example-cache-site",
    "region": "default",
    "endpoint": "https://radosgw.example.com",
    "access-key": "AKID",
    "secret-key": "secret",
}


def _build(info: dict, protocol: str = "https", ports=(443,), hostname="radosgw.example.com"):
    """Build the S3 state from connection info and a backend configuration."""
    return S3State.from_connection_info(
        info, backend_protocol=protocol, backend_ports=list(ports), backend_hostname=hostname
    )


def test_from_connection_info():
    """
    arrange: complete connection info whose endpoint matches the backend configuration.
    act: build the S3 state.
    assert: the bucket, region and keys are kept, and the secret key is not in its repr.
    """
    s3_state = _build(INFO)

    assert s3_state == S3State(
        bucket="example-cache-site",
        endpoint="https://radosgw.example.com",
        region="default",
        access_key="AKID",
        secret_key="secret",  # nosec: B106 - test value
    )
    assert "secret" not in repr(s3_state)


@pytest.mark.parametrize("missing", ["access-key", "secret-key"])
def test_from_connection_info_without_credentials_returns_none(missing: str):
    """
    arrange: connection info without one of the keys, as before s3-integrator shares them.
    act: build the S3 state.
    assert: None is returned, so the charm waits for the credentials.
    """
    info = {key: value for key, value in INFO.items() if key != missing}

    assert _build(info) is None


def test_from_connection_info_without_optional_fields():
    """
    arrange: connection info with only the bucket, endpoint and keys.
    act: build the S3 state.
    assert: the region is left to content-cache's default.
    """
    info = {
        "bucket": "assets",
        "endpoint": "http://radosgw.example.com",
        "access-key": "AKID",
        "secret-key": "secret",
    }

    s3_state = _build(info, protocol="http", ports=(80,))

    assert s3_state is not None
    assert s3_state.region is None


def test_from_connection_info_without_endpoint():
    """
    arrange: connection info without an endpoint.
    act: build the S3 state.
    assert: InvalidS3StateError is raised, since the endpoint cannot be checked against the
        backend configuration.
    """
    info = {key: value for key, value in INFO.items() if key != "endpoint"}

    with pytest.raises(InvalidS3StateError, match="must provide an endpoint"):
        _build(info)


@pytest.mark.parametrize(
    "endpoint, protocol, ports, hostname",
    [
        pytest.param(
            "https://radosgw.example.com",
            "https",
            (443,),
            "radosgw.example.com",
            id="default https port",
        ),
        pytest.param(
            "http://radosgw.example.com",
            "http",
            (80,),
            "radosgw.example.com",
            id="default http port",
        ),
        pytest.param(
            "https://RadosGW.example.com:8443/",
            "https",
            (8443,),
            "radosgw.example.com",
            id="explicit port, case",
        ),
    ],
)
def test_from_connection_info_endpoint_matching_backend(endpoint, protocol, ports, hostname):
    """
    arrange: connection info whose endpoint matches the backend configuration.
    act: build the S3 state.
    assert: the state is built.
    """
    assert _build({**INFO, "endpoint": endpoint}, protocol, ports, hostname) is not None


@pytest.mark.parametrize(
    "endpoint, protocol, ports, hostname, message",
    [
        pytest.param(
            "http://radosgw.example.com",
            "https",
            (443,),
            "radosgw.example.com",
            "backend-protocol",
            id="scheme",
        ),
        pytest.param(
            "https://s3.example.com",
            "https",
            (443,),
            "radosgw.example.com",
            "cache-backend-hostname",
            id="hostname",
        ),
        pytest.param(
            "https://radosgw.example.com:8443",
            "https",
            (443,),
            "radosgw.example.com",
            "backend-ports",
            id="port",
        ),
        pytest.param(
            "https://radosgw.example.com",
            "https",
            (443, 8443),
            "radosgw.example.com",
            r"backend-ports \[443, 8443\]",
            id="other backend port",
        ),
        pytest.param(
            "https://radosgw.example.com",
            "https",
            (8443,),
            "radosgw.example.com",
            "backend-ports",
            id="default port",
        ),
        pytest.param(
            "https://radosgw.example.com:notaport",
            "https",
            (443,),
            "radosgw.example.com",
            "invalid port",
            id="invalid port",
        ),
    ],
)
def test_from_connection_info_endpoint_mismatch(endpoint, protocol, ports, hostname, message):
    """
    arrange: connection info whose endpoint does not match the backend configuration.
    act: build the S3 state.
    assert: InvalidS3StateError names the mismatching setting.
    """
    with pytest.raises(InvalidS3StateError, match=message):
        _build({**INFO, "endpoint": endpoint}, protocol, ports, hostname)


@pytest.mark.parametrize(
    "extra, message",
    [
        pytest.param({"bucket": ""}, "must provide a bucket", id="no bucket"),
        pytest.param({"s3-uri-style": "host"}, "s3-uri-style", id="virtual-host style"),
        pytest.param({"s3-api-version": "2"}, "s3-api-version", id="SigV2"),
        pytest.param({"path": "/images"}, "path", id="path prefix"),
    ],
)
def test_from_connection_info_unsupported(extra: dict, message: str):
    """
    arrange: connection info content-cache cannot use.
    act: build the S3 state.
    assert: InvalidS3StateError explains what is not supported.
    """
    with pytest.raises(InvalidS3StateError, match=message):
        _build({**INFO, **extra})


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"s3-uri-style": "path"}, id="path style"),
        pytest.param({"s3-api-version": "4"}, id="SigV4"),
        pytest.param({"path": "/"}, id="root path"),
    ],
)
def test_from_connection_info_supported_options(extra: dict):
    """
    arrange: connection info explicitly set to options content-cache supports.
    act: build the S3 state.
    assert: the state is built.
    """
    assert _build({**INFO, **extra}) is not None
