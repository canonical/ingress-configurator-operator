# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""S3 backend state, from the s3-credentials relation (for example s3-integrator)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import urlparse

_DEFAULT_PORTS = {"http": 80, "https": 443}


class InvalidS3StateError(Exception):
    """Raised when the S3 connection information cannot be used by content-cache.

    The message is meant to be used as the unit's blocked status.
    """


@dataclass(frozen=True)
class S3State:
    """S3 bucket and credentials content-cache signs its backend requests with.

    Attributes:
        bucket: The bucket content-cache serves objects from.
        endpoint: The S3 endpoint, matching the backend content-cache connects to.
        region: The region used in the signature, or None for content-cache's default.
        access_key: The S3 access key.
        secret_key: The S3 secret key.
    """

    bucket: str
    endpoint: str
    region: str | None
    access_key: str
    secret_key: str

    def __repr__(self) -> str:
        """Represent the state without the secret key."""
        return (
            f"S3State(bucket={self.bucket!r}, endpoint={self.endpoint!r}, region={self.region!r})"
        )

    @classmethod
    def from_connection_info(
        cls,
        info: Mapping[str, Any],
        backend_protocol: str,
        backend_ports: Sequence[int],
        backend_hostname: str | None,
    ) -> Self | None:
        """Build the S3 state from the s3-credentials relation data.

        Missing values (the keys, bucket or endpoint) mean s3-integrator is not ready yet, which
        is not an error: None is returned so the site keeps being served without S3 signing.
        Values that are present but unusable raise InvalidS3StateError.

        The s3 endpoint must be the backend content-cache connects to: its
        scheme and hostname must match backend-protocol and cache-backend-hostname, and every
        backend-port must be its port. The cache-config library enforces the same rule; checking it here
        gives a status naming this charm's configuration options.

        Args:
            info: The connection information from the s3-credentials relation.
            backend_protocol: The configured backend-protocol.
            backend_ports: The configured backend-ports.
            backend_hostname: The configured cache-backend-hostname.

        Raises:
            InvalidS3StateError: The connection information cannot be used by content-cache.

        Returns:
            The S3 state, or None while the keys, bucket or endpoint have not been shared yet.
        """
        access_key = info.get("access-key")
        secret_key = info.get("secret-key")
        bucket = info.get("bucket")
        endpoint = info.get("endpoint")
        if not (access_key and secret_key and bucket and endpoint):
            return None
        if (uri_style := info.get("s3-uri-style")) and uri_style != "path":
            raise InvalidS3StateError(
                f"s3-uri-style {uri_style!r} not supported, content-cache only supports 'path'"
            )
        if (api_version := info.get("s3-api-version")) and str(api_version) != "4":
            raise InvalidS3StateError(
                f"s3-api-version {api_version!r} not supported, content-cache only supports '4'"
            )
        if (path := info.get("path")) and path.strip("/"):
            raise InvalidS3StateError(
                f"s3 path {path!r} not supported, content-cache serves the whole bucket"
            )
        _check_endpoint(endpoint, backend_protocol, backend_ports, backend_hostname)
        return cls(
            bucket=bucket,
            endpoint=endpoint,
            region=info.get("region") or None,
            access_key=access_key,
            secret_key=secret_key,
        )


def _check_endpoint(
    endpoint: str,
    backend_protocol: str,
    backend_ports: Sequence[int],
    backend_hostname: str | None,
) -> None:
    """Check the s3 endpoint matches the backend content-cache connects to.

    Args:
        endpoint: The s3 endpoint URL.
        backend_protocol: The configured backend-protocol.
        backend_ports: The configured backend-ports.
        backend_hostname: The configured cache-backend-hostname.

    Raises:
        InvalidS3StateError: The endpoint does not match the backend configuration.
    """
    if not backend_hostname:
        raise InvalidS3StateError(
            "cache-backend-hostname config required with the s3-credentials relation "
            "(it is part of the S3 request signature)"
        )
    parsed = urlparse(endpoint)
    if parsed.scheme != backend_protocol:
        raise InvalidS3StateError(
            f"s3 endpoint scheme {parsed.scheme!r} does not match backend-protocol "
            f"{backend_protocol!r}"
        )
    hostname = (parsed.hostname or "").lower()
    if hostname != backend_hostname.lower():
        raise InvalidS3StateError(
            f"s3 endpoint host {hostname!r} does not match cache-backend-hostname "
            f"{backend_hostname!r}"
        )
    try:
        port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme)
    except ValueError as exc:
        raise InvalidS3StateError(f"s3 endpoint {endpoint!r} has an invalid port") from exc
    if set(backend_ports) != {port}:
        raise InvalidS3StateError(
            f"s3 endpoint port {port} does not match backend-ports {list(backend_ports)}"
        )
