---
myst:
  html_meta:
    "description lang=en": "Reference for the cache-config relation interface used by the Ingress Configurator charm, including databag fields."
---

(reference_cache_config)=

# The cache-config relation

The `cache-config` interface connects the Ingress Configurator charm (requirer) to the
[Content Cache](https://charmhub.io/content-cache) charm (provider). It configures the
Content Cache charm with backend origins, healthcheck parameters, and caching rules so
that HAProxy can route traffic through Content Cache.

## Databag fields

The Ingress Configurator charm writes the following fields to its **application databag**:

| Field | Type | Required | Description |
|---|---|---|---|
| `backends` | JSON array of strings | Yes | List of backend URLs (e.g. `["http://10.0.0.1:8080"]`) that content-cache should proxy. |
| `backend_hostname` | string | No | Hostname content-cache presents (SNI and HTTP `Host` header) when connecting to the origin backend over HTTPS. Required when `backend-protocol` is `https`. Sourced from the `cache-backend-hostname` config; unrelated to and never derived from `hostname`. content-cache passes this to nginx as `proxy_ssl_name` and `proxy_set_header Host`. |
| `fail_timeout` | string | Yes | Time after which a backend is marked unavailable following a failure (e.g. `"30s"`). |
| `healthcheck_interval` | string | Yes | Healthcheck interval in milliseconds (e.g. `"10000"` for 10 s). |
| `healthcheck_path` | string | Yes | URL path used for healthchecks (e.g. `"/"`). |
| `healthcheck_valid_status` | JSON array of integers | Yes | HTTP status codes that indicate a healthy backend (e.g. `[200]`). |
| `healthcheck_ssl_verify` | JSON boolean | Yes | Whether nginx should verify the backend TLS certificate during healthchecks. |
| `proxy_cache_valid` | JSON array of strings | Yes | Cache validity rules in nginx format (e.g. `["200 1h"]`). An empty array emits no `proxy_cache_valid` directives, so caching defers to the `Cache-Control` and `Expires` headers of the backend. |
| `s3_bucket` | string | No | Private S3 bucket content-cache serves objects from, signing its backend requests. Set from the `s3-credentials` relation. |
| `s3_endpoint` | string | With `s3_bucket` | The S3 endpoint URL, from the `s3-credentials` relation. Its host must be `backend_hostname`, and every backend must use its scheme and port; content-cache rejects the relation data otherwise. |
| `s3_region` | string | No | Region used in the S3 signature. Set from the `s3-credentials` relation; content-cache uses its default when absent. |
| `s3_credentials_encrypted` | string | No | The bucket's access key and secret key, encrypted with the key content-cache shares in `s3_encryption_secret` (see below). |

`backend_hostname` is sourced from the `cache-backend-hostname` charm config, which is normally
left unset for HTTP backends -- content-cache passes the incoming `Host` header through
unchanged in that case. Setting `cache-backend-hostname` changes the `Host` header the backend
receives on every request, so only set it when the backend application is aware it's being
fronted by a cache (e.g. its own hostname allowlist or CORS configuration accepts this value).

The Content Cache charm writes the following field to its **application databag**:

| Field | Type | Description |
|---|---|---|
| `s3_encryption_secret` | string | ID of a Juju secret, granted to the relation, holding the [Fernet](https://cryptography.io/en/latest/fernet/) key used to encrypt `s3_credentials_encrypted`. |

The Content Cache charm writes the following field to its **unit databag**:

| Field | Type | Description |
|---|---|---|
| `cache-backend` | string | URL on which Content Cache is reachable (e.g. `"https://10.1.0.5:30000"`). Ingress Configurator uses this to redirect HAProxy traffic through Content Cache. |

## Private S3 buckets

When the `s3-credentials` relation is present (for example with
[s3-integrator](https://charmhub.io/s3-integrator)), Ingress Configurator sends the bucket and its
credentials to Content Cache, which signs its backend requests so the bucket can stay private.
The `backend-addresses` are then the S3 server addresses, and `cache-backend-hostname` is
required because the `Host` header is part of the signature.

Ingress Configurator usually consumes Content Cache's `cache-config` offer from another model,
and Juju does not let the consuming side of a cross-model relation share a secret with the
offering side. So the credentials are never sent as a secret or in plain text: Content Cache
shares an encryption key through a Juju secret, and Ingress Configurator sends the credentials
encrypted with it.

Until the S3 relation provides the access key, secret key, bucket and endpoint, and Content
Cache has shared its encryption key, the site is served without S3 signing, as without the
relation. Nothing waits or blocks on missing values; the S3 fields are only sent together with
the encrypted credentials.

Once the S3 values are provided, the unit is blocked when:

- `cache-backend-hostname` is not set,
- the S3 `endpoint` does not match `backend-protocol` and `cache-backend-hostname`, or
  `backend-ports` is not just its port,
- the S3 relation sets a `path`, an `s3-uri-style` other than `path`, or an `s3-api-version`
  other than `4`, which Content Cache does not support.

The unit is also blocked when the `s3-credentials` relation exists without the `cache-config`
relation.
