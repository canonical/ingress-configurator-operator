---
myst:
  html_meta:
    "description lang=en": "Learn how to expose TCP, TLS and UDP services through the Gateway using the l4-routes option of ingress-configurator."
---

(how_to_gateway_api_expose_l4_routes)=

# How to expose TCP, TLS and UDP services through the Gateway

Besides HTTP(S) traffic, `ingress-configurator` can expose services that speak
plain TCP, TLS or UDP, such as an MQTT broker or a QUIC endpoint. The `l4-routes` option lists the
services. For every entry, `ingress-configurator` asks `gateway-api-integrator` for a dedicated
listener on the `Gateway` over the `gateway-route` relation. Once the listener exists,
`ingress-configurator` creates a `TCPRoute` or a `UDPRoute` that forwards the traffic to a
`Service` in its own model.

This guide assumes `gateway-api-integrator` is deployed with a gateway class that supports
`TCPRoute` and `UDPRoute`, and that `ingress-configurator` is integrated with it over
`gateway-route`.

## Configure the routes

`l4-routes` is a JSON list. Each entry has these keys:

| Key            | Description                                                                                                  |
|----------------|--------------------------------------------------------------------------------------------------------------|
| `name`         | Name of the route, a DNS label of up to 42 characters.                                                       |
| `protocol`     | `tcp` to pass the stream through, `tls-terminate` to terminate TLS at the `Gateway`, or `udp`.               |
| `port`         | Port of the `Gateway` listener. TCP and UDP ports are independent. Ports 80 and 443 are reserved for HTTP(S). |
| `service`      | Name of the `Service` to forward to, in the model of `ingress-configurator`.                                  |
| `service_port` | Port of that `Service`.                                                                                       |
| `hostname`     | Required for `tls-terminate`. The `Gateway` requests and serves a certificate for this hostname.              |

For example, to expose an MQTT broker over TLS and QUIC:

```sh
juju config ingress-configurator l4-routes='[
  {"name": "mqtts", "protocol": "tls-terminate", "port": 8883,
   "hostname": "mqtt.example.com", "service": "mqtt-broker", "service_port": 1883},
  {"name": "mqtt-quic", "protocol": "udp", "port": 14567,
   "service": "mqtt-broker", "service_port": 14567}
]'
```

## Use it with or without an ingress relation

When an `ingress` relation exists, `l4-routes` is applied next to the `HTTPRoute` resources
of the related workload.

Without an `ingress` relation, the unit only exposes the `l4-routes`, which suits workloads
that are not charmed or that live in another model.

## Requirements on the integrator

The integrator must run in gateway-route mode: it blocks if `external-hostname` is set or an `ingress`
relation exists next to the `gateway-route` relation. HTTP workloads of the same model are then exposed
through the `extra-routes` option of the integrator. Certificates for `tls-terminate` come from a
TLS provider relation or from the `tls-secret-name` option of the integrator.

The `Gateway` services scale horizontally with the proxy replicas of the gateway controller.
Open QUIC handshakes can fail once while proxy pods are replaced, and clients retry.

## Check the result

A route is only applied after the provider accepted its listener. While a listener is missing,
for example because another charm already uses the port, the unit shows
`Waiting for the gateway to accept: <listener names>`. Listener names have the form
`<protocol>-<port>`, for example `tls-terminate-8883` or `udp-14567`.

```sh
kubectl get tcproutes,udproutes -n <model>
```

Updating `l4-routes` adds, changes and removes routes without redeploying anything.
