# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unit tests for the S3 parts of the cache_config library."""

import json

import pytest
from charms.content_cache.v0.cache_config import (
    CacheConfigRequirerAppData,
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
def test_decrypt_invalid_payload_returns_none(payload: str):
    """
    arrange: a payload that cannot be decrypted with the key.
    act: decrypt it.
    assert: None is returned.
    """
    assert decrypt_s3_credentials(Fernet.generate_key().decode(), payload) is None


def test_app_data_with_s3_fields():
    """
    arrange: requirer data with S3 fields.
    act: validate it.
    assert: the fields are kept.
    """
    data = CacheConfigRequirerAppData(
        **REQUIRED_FIELDS,
        s3_bucket="example-cache-site",
        s3_region="default",
        s3_credentials_encrypted="token",
    )

    assert data.s3_bucket == "example-cache-site"
    assert data.s3_region == "default"


@pytest.mark.parametrize(
    "fields, message",
    [
        pytest.param({"s3_bucket": "Bad_Bucket"}, "Bucket name", id="invalid bucket"),
        pytest.param(
            {"s3_bucket": "assets", "s3_region": "us east"}, "Region", id="invalid region"
        ),
        pytest.param(
            {"s3_bucket": "assets", "backend_hostname": None},
            "backend_hostname is required",
            id="no hostname",
        ),
        pytest.param(
            {"s3_credentials_encrypted": "token"}, "requires s3_bucket", id="credentials only"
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
