# unifi-api-server documentation

This directory contains the auto-generated reference docs and operational
guides for `unifi-api-server`. All artifacts here are checked-in and
drift-gated by CI — `openapi.json`, `openapi-reference.md`, and
`graphql-reference.md` are regenerated from code, never edited by hand.

## Reference

- **REST**
  - [`openapi.json`](../openapi.json) — OpenAPI 3.x spec; consumable by codegen and API tools (`openapi-generator`, Postman)
  - [`openapi-reference.md`](./openapi-reference.md) — human-readable REST reference, grouped by tag
  - **Live exploration**: `GET /v1/docs` serves Swagger UI; `GET /v1/openapi.json` serves the live spec
- **GraphQL**
  - [`../src/unifi_api/graphql/schema.graphql`](../src/unifi_api/graphql/schema.graphql) — SDL artifact
  - [`graphql-reference.md`](./graphql-reference.md) — human-readable reference, grouped by namespace
  - **Live exploration**: `GET /v1/graphql` serves GraphiQL playground; `POST /v1/graphql` accepts queries

## Operations

- [`graphql-versioning.md`](./graphql-versioning.md) — schema versioning policy
- [`docker-compose.example.yml`](./docker-compose.example.yml) — deployment patterns
- [Site Manager cloud connection](../README.md#site-manager-cloud-connection) — adding, rotating, probing and removing the one account-level cloud connection; its REST routes under `/v1/sitemanager/`, the `sitemanager` GraphQL namespace, `POST /v1/sitemanager/actions/{tool_name}`, scopes and errors. Every key with the `read` scope can read the whole UI account once a connection exists.
- [InnerSpace console product](../README.md#innerspace-console-product) — registering a controller with the `innerspace` product (username and password required), the nine read routes under `/v1/sites/{site_id}/innerspace/`, the `innerspace` GraphQL namespace, the `innerspace_*` read actions and the 15 write actions with their policy gates, the ignored path `site_id` and the `innerspace_site_id` filter, why no surface returns plan image bytes, and the error mapping.
- [UniFi Drive console product](../README.md#unifi-drive-console-product) — registering a NAS controller with the `drive` product (username and password required), the eighteen read routes under `/v1/sites/{site_id}/drive/`, the `drive` GraphQL namespace, the `drive_*` actions including the five preview-first writes and their `mutation_applied` outcomes, the ignored path `site_id`, and the error mapping.

## Deployment

`unifi-api-server` is a standalone HTTP service. It runs **independently** of the MCP servers — both projects share the same manager packages from `unifi-core`, but neither depends on the other being running.

Common patterns:
- **Hobbyist with Claude Code**: run only the MCP servers; skip `unifi-api-server`.
- **App developer building on the API**: run only `unifi-api-server` via Docker; skip the MCP servers.
- **Tool builder who wants both**: run both as parallel containers (see `docker-compose.example.yml`).

## Distribution

`unifi-api-server` is published to:
- PyPI: `pip install unifi-api-server`
- GHCR: `docker pull ghcr.io/sirkirby/unifi-api-server:latest`
- GitHub Releases: built wheels attached to each `api/v*` tag

The distribution name `unifi-api-server` establishes `unifi-api-*` as the family namespace for the API and its future ecosystem (SDKs, CLIs).
