# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the S3 parts of the cache_config library."""

import json

import pytest
from charms.content_cache.v0.cache_config import (
    CacheConfigRequirerAppData,
    CacheConfigS3CredentialsError,
    decrypt_s3_credentials,
    encrypt_s3_credentials,
)
from cryptography.fernet import Fernet
from pydantic import ValidationError

REQUIRED_FIELDS = {
    "backends": ["https://10.0.0.1:443"],
    "fail_timeout": "30s",
    "healthcheck_interval": 10000,
    "healthcheck_path": "/",
    "healthcheck_valid_status": [200],
    "healthcheck_ssl_verify": True,
    "proxy_cache_valid": [],
    "backend_hostname": "radosgw.example.com",
}
S3_ENDPOINT = "https://radosgw.example.com"


def test_encrypt_then_decrypt_returns_credentials():
    """
    arrange: a Fernet key and S3 credentials encrypted with it.
    act: decrypt them.
    assert: the bucket and keys are returned, and the payload has the format content-cache
        expects (a JSON object with bucket, access-key and secret-key).
    """
    key = Fernet.generate_key().decode()

    payload = encrypt_s3_credentials(key, "assets", "AKID", "s3cr3t")

    assert decrypt_s3_credentials(key, payload) == ("assets", "AKID", "s3cr3t")
    assert json.loads(Fernet(key.encode()).decrypt(payload.encode())) == {
        "bucket": "assets",
        "access-key": "AKID",
        "secret-key": "s3cr3t",
    }
    assert "s3cr3t" not in payload


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("not a token", id="garbage"),
        pytest.param(
            encrypt_s3_credentials(Fernet.generate_key().decode(), "assets", "AKID", "secret"),
            id="other key",
        ),
    ],
)
def test_decrypt_invalid_payload_raises(payload: str):
    """
    arrange: a payload that cannot be decrypted with the key.
    act: decrypt it.
    assert: CacheConfigS3CredentialsError is raised.
    """
    with pytest.raises(CacheConfigS3CredentialsError, match="not encrypted with this key"):
        decrypt_s3_credentials(Fernet.generate_key().decode(), payload)


@pytest.mark.parametrize(
    "plaintext, message",
    [
        pytest.param(b"not json", "not valid JSON", id="not json"),
        pytest.param(b"[]", "not a JSON object", id="not an object"),
        pytest.param(b'{"bucket": "assets", "access-key": "AKID"}', "secret-key", id="missing"),
    ],
)
def test_decrypt_malformed_payload_raises(plaintext: bytes, message: str):
    """
    arrange: a payload encrypted with the key, whose content is malformed.
    act: decrypt it.
    assert: CacheConfigS3CredentialsError explains why.
    """
    key = Fernet.generate_key().decode()
    payload = Fernet(key.encode()).encrypt(plaintext).decode()

    with pytest.raises(CacheConfigS3CredentialsError, match=message):
        decrypt_s3_credentials(key, payload)


def test_app_data_with_s3_fields():
    """
    arrange: requirer data with S3 fields.
    act: validate it.
    assert: the fields are kept.
    """
    data = CacheConfigRequirerAppData(
        **REQUIRED_FIELDS,
        s3_bucket="example-cache-site",
        s3_endpoint=S3_ENDPOINT,
        s3_region="default",
        s3_credentials_encrypted="token",
    )

    assert data.s3_bucket == "example-cache-site"
    assert data.s3_endpoint == S3_ENDPOINT
    assert data.s3_region == "default"


@pytest.mark.parametrize(
    "fields, message",
    [
        pytest.param({"s3_bucket": "Bad_Bucket"}, "Bucket name", id="invalid bucket"),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": S3_ENDPOINT, "s3_region": "us east"},
            "Region",
            id="invalid region",
        ),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": S3_ENDPOINT, "backend_hostname": None},
            "backend_hostname is required",
            id="no hostname",
        ),
        pytest.param(
            {"s3_credentials_encrypted": "token"}, "require s3_bucket", id="credentials only"
        ),
        pytest.param({"s3_endpoint": S3_ENDPOINT}, "require s3_bucket", id="endpoint only"),
        pytest.param({"s3_bucket": "assets"}, "s3_endpoint is required", id="no endpoint"),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": "http://radosgw.example.com"},
            r"backend 'https://10.0.0.1:443' does not match s3_endpoint .* scheme \(http\)",
            id="endpoint scheme",
        ),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": "https://other.example.com"},
            "does not match backend_hostname",
            id="endpoint host",
        ),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": "https://radosgw.example.com:8443"},
            r"backend 'https://10.0.0.1:443' does not match s3_endpoint .* port \(8443\)",
            id="endpoint port",
        ),
        pytest.param(
            {"s3_bucket": "assets", "s3_endpoint": "https://radosgw.example.com/assets"},
            "host and an optional port only",
            id="endpoint path",
        ),
    ],
)
def test_app_data_invalid_s3_fields(fields: dict, message: str):
    """
    arrange: requirer data with invalid S3 fields.
    act: validate it.
    assert: validation fails with an explicit message.
    """
    backends = ["http://10.0.0.1:80"] if fields.get("backend_hostname", "") is None else None
    data = {**REQUIRED_FIELDS, **fields}
    if backends:
        data["backends"] = backends

    with pytest.raises(ValidationError, match=message):
        CacheConfigRequirerAppData(**data)
