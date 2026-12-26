# GraphQL Schema Versioning Policy

The unifi-api GraphQL schema follows additive evolution — non-breaking
changes can land freely; breaking changes require an explicit deprecation
cycle.

## Non-breaking changes (always allowed)

- Adding a new field to an existing type
- Adding a new type
- Adding a new enum value
- Adding an optional argument with a default value
- Making a required input optional or guaranteeing a previously nullable output

## Breaking changes (require deprecation cycle)

- Removing a field
- Removing a type
- Removing an enum value
- Narrowing a type (e.g., `String` → `Int`)
- Requiring an optional input without a default or allowing a previously non-null output to be null
- Renaming a field, type, or enum value (= remove + add)

## Deprecation cycle

1. Mark it deprecated on the Python definition with
   `strawberry.field(deprecation_reason="use X instead")` (or
   `strawberry.enum_value(..., deprecation_reason=...)` for an enum value).
2. Field stays with the deprecation marker for at least one minor release.
3. Removal in a later release.

## Enforcement

The CI gate `test_versioning_policy` compares the live schema against the
checked-in `schema.graphql` artifact. Any top-level `Query` field (the product
namespaces such as `network` and `drive`, and `health`) that exists in the
artifact but not the live schema must have had a `deprecation_reason` set in
the artifact, otherwise the gate fails. Fields inside a namespace are not
checked by this gate; the SDL drift gate shows their removal in the
regenerated `schema.graphql` diff, so apply the deprecation cycle to them in
review. Compare the SDL against the last release as well. Once both code and
the checked-in schema change together, the drift check cannot detect a break
from a previous release.
