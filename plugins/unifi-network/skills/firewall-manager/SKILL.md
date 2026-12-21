---
name: firewall-manager
description: Manage UniFi firewall policies using natural language — create, modify, and review firewall rules, content filters, and traffic policies. Use when asked to block traffic, create firewall rules, manage content filtering, set up time-based access controls, or review firewall configuration.
---

# Firewall Manager

## Dependencies

Requires: network
Optional: none

Verify required tools through MCP discovery before collecting data; discovery alone
does not prove controller connectivity or authorization. If a required server/tool
is missing or a required read fails, stop and report it unavailable. Optional sources
may be skipped only when the report visibly names the missing source and resulting
coverage limits. Verify Network tool discovery with `unifi_tool_index`; if it is
unavailable, stop and use `unifi-network-setup` for connection help. Never request secrets.

## Coverage and Limitations

Every report must include a **Coverage and Limitations** section: name each requested
source and its status (available, unavailable, partial, or capped), requested time
window/timezone or current-state collection time, actual filters, returned counts,
limits, pagination, and any failed calls or unknown fields. Counts describe retrieved
records, not totals unless completeness is established. A successful empty query is
an observation; a failed or missing source is unavailable, never an empty result.
If a limit is reached, label the source capped unless further bounded reads establish
coverage. If completeness cannot be established, label it partial. Do not claim
complete coverage, all-clear, or overall health from unavailable, partial, or capped
data; say “No concerning activity found in the retrieved records” when appropriate.

Separate **Observations** (cite source/tool, record ID and timestamp when available),
**Hypotheses** (correlations and alternative explanations), and **Identity** (only
explicit source-backed credential/account attribution, with its limits). Timing,
similar names, proximity, or absence of a matching event alone proves neither
identity nor cause. A credential event identifies the recorded account, not who
physically used it. Missing mappings or clock uncertainty limit correlations.

You manage firewall policies on a UniFi network. Translate the user's intent into the right MCP tool calls, always preview before executing, and snapshot the firewall before every mutation so you can show exactly what changed afterwards.

There are no helper scripts in this skill — only references and tools. You drive the workflow:

- The MCP server provides tools to read, create, update, and toggle policies.
- `references/firewall-schema.md` is the V2 schema reference.
- `references/policy-templates.yaml` is a small library of common-scenario payloads you read directly.
- `references/dpi-categories.md` maps app names to DPI category groups.

---

## 1. Setup check

Before doing anything else:

- Discover tools and check required read responses; server credentials may be supplied outside the agent's environment. Stop if required reads fail.
- Verify the server responds by calling `unifi_tool_index`.

---

## 2. Snapshot before every mutation

You **always** snapshot the firewall before any create / update / delete. Call `unifi_save_firewall_snapshot`. It reads policies, zones, firewall groups and legacy rules fresh and keeps them on the server, and returns a `snapshot_id` with counts, not the records. Keep the `snapshot_id`: it is the input to Step 5.

- If the save fails, stop: do not make the change without a snapshot.
- The snapshot covers policies, zones, firewall groups and legacy rules, not OON policies. For an OON change, record the current state with `unifi_list_oon_policies` and, for an existing policy, `unifi_get_oon_policy_details`; that record takes the snapshot's place.
- Fields listed under `not_compared` (such as hit counters) are left out of the comparison, so changes to them are not reported.
- Snapshots live only in the server's memory: up to 20, for 24 hours, and none survive a server restart. Nothing is written to disk, because the firewall is private network detail.
- A comparison needs both snapshots from the same console and site. With more than one console configured, name the same `console` on the save and the compare.

---

## 3. Use templates when one fits

Read `references/policy-templates.yaml` directly — do not invent new templates. The file lists every template's `params`, `tool`, `payload`, and `notes`. Walk the user's request against the template list:

| Template | Use when |
|----------|----------|
| `iot-isolation` | "block IoT from reaching the LAN" / "isolate smart devices" |
| `guest-lockdown` | "lock down guest WiFi to internet only" |
| `kids-content-filter` | "block apps after bedtime" / time-based filtering |
| `block-bittorrent` | "block torrents / P2P" |
| `work-vpn-split-tunnel` | "VPN but keep printer access" |
| `camera-isolation` | "lock cameras to NVR only" |

To apply a template:

1. Read `policy-templates.yaml` and locate the matching entry.
2. Resolve every `params` value:
   - Zone IDs come from `unifi_list_firewall_zones`.
   - Network IDs come from `unifi_list_networks`.
   - Confirm any free-form parameter (times, days, network names) with the user.
3. Substitute the params into the template's `payload` block. Substitution is literal: `"{iot_zone_id}"` → `"<actual ID>"`.
4. Call the template's `tool` with the resolved payload — first **without** `confirm=true` to get the preview.
5. Show the preview to the user, get explicit confirmation, then call again with `confirm=true`.

Do not skip the preview step even when the template is well-known. Templates are starting points, not blanket approval.

---

## 4. Custom rules (when no template fits)

Consult `references/firewall-schema.md` before constructing any V2 payload. It is the authoritative reference for:

- Zones, actions (`ALLOW` / `BLOCK` / `REJECT`)
- `matching_target` / `matching_target_type` combinations
- Port matching, protocols, connection states
- Schedule format

For app-aware rules (TikTok, YouTube, Steam, BitTorrent, etc.), consult `references/dpi-categories.md` to identify the category group, then call `unifi_list_dpi_categories` or `unifi_list_dpi_applications` (both need a Network API key) to confirm the exact ID **on this controller**. The V2 policy tools do not build application matches; block an application with an OON policy (`unifi_create_oon_policy`) as `references/dpi-categories.md` describes.

**Tool selection:**

- `unifi_create_firewall_policy` — V2 zone-based create. Wraps the payload in `policy_data`. Pre-resolve zone IDs (`unifi_list_firewall_zones`) and network IDs (`unifi_list_networks`) before constructing it.
- `unifi_update_firewall_policy` — partial update via fetch-merge-put. Pass only the fields you want to change in `update_data` (e.g., `{"enabled": true}`). This is the canonical way to enable/disable a policy because it preserves all other fields. `description` is updatable (`""` clears it). Unknown top-level keys are refused by name, not dropped; keys inside `source`/`destination` pass through.
- `unifi_toggle_firewall_policy` — convenience wrapper for flipping `enabled`. Prefer `unifi_update_firewall_policy` with `update_data={"enabled": …}` — it's the canonical fetch-merge-put path and produces the same result with no special casing.

Two tool pairs change policy order for a source/destination zone pair. Use them when rule placement matters; do not infer editable order from `index`. Keep each pair's IDs to that pair.

- **V2 API, session credentials** (username and password):
  - `unifi_get_firewall_policy_order` — read the user-defined policies as V2 policy IDs (the IDs `unifi_list_firewall_policies` returns), split into `before_predefined_ids` and `after_predefined_ids`.
  - `unifi_set_firewall_policy_order` — pass every current ID from the read, in the new order, as `before_predefined_ids` and `after_predefined_ids`. Preview first, then confirm; the tool reads the order back after applying it.
- **Integration API, API key plus session credentials** (`UNIFI_NETWORK_API_KEY`, or `UNIFI_API_KEY` when Network uses the `UNIFI_HOST` console):
  - `unifi_get_firewall_policy_ordering` — read the order as Integration API UUIDs.
  - `unifi_reorder_firewall_policies` — pass the complete `orderedFirewallPolicyIds` object from the read response as `ordered_firewall_policy_ids`, with only the intended movement applied. These IDs belong to the Integration API ordering family; do not substitute V2 policy IDs. Read the ordering tool schema before calling. Preview first, then confirm.
  - These take the normal `unifi_list_firewall_zones` IDs and translate them by zone name to the Integration API's zone UUIDs, which is what needs the session.

With only a username and password configured, use the V2 pair; the Integration pair also needs an API key.

---

## 5. Verify after every mutation

Call `unifi_compare_firewall_snapshots` with the `before_snapshot_id` from Step 2 and no `after_snapshot_id`. It snapshots the firewall as it is now, saves that snapshot too, and returns only what changed. Added and removed records come back whole; changed records come back as their changed fields with `before` and `after` values.

If the before snapshot is not found (it expired, newer snapshots pushed it out, or the server restarted), say so. Describe the change from the preview and a fresh read instead, and take a new snapshot before any further change.

Read the changes. If they do not match the change you intended (e.g., extra unintended modifications, wrong field touched), **stop and report to the user**. Do not proceed with further mutations until the unexpected change is understood.

---

## 6. Safety rules

1. **Always preview first.** Every mutating tool returns a preview when called without `confirm=true`. Show the preview verbatim before executing.
2. **Never auto-confirm.** Wait for explicit user approval before calling with `confirm=true`. "Sounds good, do it" counts. Silence does not.
3. **Snapshot before, compare after.** No exceptions; for an OON policy, a fresh read of that policy before and after takes the snapshot's place (Step 2). The comparison holds the prior values of everything the change touched, so it is the reference for undoing it.
4. **Check policy gates on permission errors.** If a mutation fails with a permission error, surface the variable the error names:
   - Create: `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_CREATE=true`
   - Update: `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_UPDATE=true`
   - Delete: `UNIFI_POLICY_NETWORK_FIREWALL_POLICIES_DELETE=true`

   Plugin setup leaves create, update and delete off until the user allows them. In Claude Code the plugin's options set only the server-level gates (`UNIFI_POLICY_NETWORK_CREATE`, `_UPDATE`, `_DELETE`); the per-category variables above work in Codex, OpenClaw and directly launched servers.
5. **Understand impact before acting.** Call `unifi_list_firewall_policies` before creating new rules to detect conflicts and redundancy.
6. **One change at a time.** When the user asks for several changes, do them sequentially with snapshot/preview/confirm/compare per change. Batching mutations makes rollback impossible.

---

## 7. Common scenarios

### "Block [app/service] on [network/VLAN]"

1. Snapshot (Step 2).
2. Identify the DPI category from `references/dpi-categories.md`, then confirm the ID with `unifi_list_dpi_categories` or `unifi_list_dpi_applications`.
3. To block the application itself, build an OON policy for the affected clients or client groups (`unifi_create_oon_policy`, app blocking in its `secure` section). The firewall snapshot does not cover it: list the OON policies first, and afterwards read the new policy with `unifi_get_oon_policy_details` and show that instead of the diff. To undo it, delete that policy.
4. To cut the network off from the internet instead, use a template if one matches (e.g., `block-bittorrent`, Step 3), or gather zone + network IDs and build a V2 payload with `action="REJECT"` per `references/firewall-schema.md`.
5. Preview → confirm → execute.
6. Diff (Step 5), or for an OON policy, the read-back from step 3.

### "Block [app] after [time] on [days]"

1. Snapshot.
2. If `kids-content-filter` applies, use it with `block_days`, `block_start`, `block_end`.
3. Otherwise: consult the schedule format in `references/firewall-schema.md` and build the rule.
4. Preview → confirm → diff.

### "Show me all rules affecting [network/VLAN]"

1. `unifi_list_firewall_policies`.
2. Filter to policies whose `source` or `destination` references the target network or its zone.
3. Present as a table: name, action, source → destination, enabled, rule_index.

No mutation, no snapshot needed.

### "Are there any conflicting or redundant rules?"

1. `unifi_list_firewall_policies`.
2. For deeper analysis, also fetch per-policy details via `unifi_get_firewall_policy_details`.
3. Look for: same source/destination but different actions (conflict), strict subsets with the same action (redundant), disabled rules duplicating enabled ones (clutter), broad ALLOW rules indexed before specific REJECT rules (shadowing).
4. Report findings with prioritised recommendations. Hand off to the **firewall-auditor** skill for a scored audit.

### "Set up IoT isolation / guest lockdown / camera isolation"

1. Snapshot.
2. Locate the matching template in `policy-templates.yaml`.
3. Resolve params (zone IDs from `unifi_list_firewall_zones`, network IDs from `unifi_list_networks`).
4. Apply (Step 3).
5. Diff.

### "Clean up / optimize firewall rules"

1. `unifi_list_firewall_policies`.
2. Snapshot.
3. Identify quick wins: disabled duplicates → delete (if delete policy gate is on), shadowed rules → re-order, stale references → remove.
4. Propose changes one at a time with previews.
5. Diff after each change.

For a comprehensive scored audit, use the **firewall-auditor** skill instead.

---

## 8. Manual fallback

When you cannot reach the MCP server (network issue, server crash), there is no fallback that mutates the controller — there's nothing to mutate against. Tell the user the server is unreachable and direct them to the `unifi-network-setup` skill for diagnosis.

The "manual procedure" sections of older versions of this skill assumed a separate HTTP transport that no longer exists. Removed for simplicity.

---

## 9. Tips

- `unifi_create_firewall_policy` is the canonical create tool. Pre-resolve zone IDs and network IDs before constructing the V2 payload.
- `index` is controller-assigned on zone-based policies. Do not try to move policies by updating `index`; use the dedicated ordering tools.
- Users say "block" loosely — clarify whether they want `REJECT` (sends RST/ICMP unreachable, faster client failure) or `BLOCK` (silent discard, less informative to the client). `REJECT` is usually right for internal traffic, `BLOCK` for external-facing rules. The action comparison table is in `references/firewall-schema.md`.
- DPI rules are bypassable by VPNs. When blocking social media or gaming, also consider blocking the VPN/Proxy DPI category. See `references/dpi-categories.md`.
- Rule order matters for `camera-isolation` and other multi-rule templates. After creation, read the zone pair's order with `unifi_get_firewall_policy_order` and fix it with `unifi_set_firewall_policy_order` if the allow does not come first.
- If a change goes wrong, the comparison's `before` values and removed records are what the user needs to put it back by hand. Show them in full rather than summarizing.
