# UniFi Network Security Benchmarks

This document defines deterministic checks for the firewall auditor skill. Each benchmark maps to a specific condition verifiable via MCP tools, with a defined severity and remediation path. The auditor skill walks these benchmarks in order, builds a per-instance findings list, and pipes the findings through `scripts/unifi-firewall-score` to produce the canonical score.

---

## Segmentation Benchmarks

> **Applies to both firewall engines.** SEG-01 through SEG-04 describe a security
> *intent*, not a rule format. Determine the active engine first (see the skill's
> "Determine which firewall engine the site runs" step), then evaluate the
> benchmark against that engine's rules.
>
> **Zone-based (V2)** — read `unifi_list_firewall_policies` and
> `unifi_list_firewall_zones`. Rules carry `action` in uppercase
> (`ALLOW`/`BLOCK`/`REJECT`) and nested `source`/`destination` objects keyed by
> `zone_id` with a `matching_target`.
>
> **Legacy (pre-zone-based)** — read `unifi_list_legacy_firewall_rules`. Rules
> carry `action` in lowercase (`accept`/`drop`/`reject`), belong to a `ruleset`
> (`LAN_IN`, `LAN_OUT`, `GUEST_IN`, `WAN_IN`, … including IPv6 variants such as
> `LANv6_IN`), and express matching through flat fields: `src_address` /
> `dst_address` (CIDR), `src_networkconf_id` / `dst_networkconf_id` (VLAN
> references), `src_firewallgroup_ids` / `dst_firewallgroup_ids` (address/port
> group references), and `src_port` / `dst_port`. Evaluation order is
> `rule_index` ascending within a ruleset, so "positioned before" means a lower
> `rule_index` in the same ruleset.
>
> A legacy rule satisfies a segmentation benchmark when it is `enabled`, its
> `action` is `drop` or `reject`, and its source and destination match the VLANs
> the benchmark names — whether expressed as a CIDR, a network reference, or a
> firewall group.
>
> **Remediation differs.** The `unifi_create_firewall_policy` templates below
> create zone-based policies and will not work on a legacy site — this server has
> no legacy firewall write path. For a legacy site, report the gap and direct the
> user to the UniFi UI, or to migrating to the zone-based firewall. Note that
> migration is one-way with no in-product rollback, so present it as a decision
> rather than a recommended fix.
>
> **Never emit a segmentation finding for an engine you did not read.** An empty
> result from the engine that is not in use is not evidence of a missing rule.

### SEG-01: IoT VLAN Inter-VLAN Isolation

**Name:** IoT-to-LAN block rule exists

**What to check:** Verify at least one enabled firewall rule exists that blocks traffic from the IoT VLAN (source) to RFC 1918 private address ranges (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16), excluding the IoT subnet itself. The rule must be enabled and positioned before any allow rules for the same traffic.

**MCP tools needed:**
- `unifi_list_firewall_policies` — retrieve all firewall rules
- `unifi_list_legacy_firewall_rules` — retrieve legacy rules (the only source on a pre-zone-based site)
- `unifi_list_networks` — identify IoT VLAN subnet and VLAN ID
- `unifi_list_firewall_groups` — check if RFC 1918 ranges are grouped

**Severity:** critical

**How to fix:** Create a V2 zone-based block rule from the IoT zone to the Internal/Private zone. Discover zone IDs via `unifi_list_firewall_zones`. Place this rule before any inter-zone allow rules.

```yaml
# Security intent: deny all IoT-zone traffic into the Internal/Private zone.
unifi_create_firewall_policy:
  name: "SEG-01 IoT to Internal block"
  action: REJECT
  enabled: true
  source:
    zone_id: <IoT zone ID>
    matching_target: ANY
  destination:
    zone_id: <Internal/Private zone ID>
    matching_target: ANY
```

---

### SEG-02: Guest VLAN Internet-Only Access

**Name:** Guest network restricted to internet egress only

**What to check:** Verify the guest VLAN has an enabled firewall rule blocking access to all private/local subnets (RFC 1918). Additionally verify no allow rules exist for guest-to-LAN traffic above the block rule in rule index order.

**MCP tools needed:**
- `unifi_list_firewall_policies` — retrieve all rules, check action, source, destination
- `unifi_list_legacy_firewall_rules` — retrieve legacy rules (the only source on a pre-zone-based site)
- `unifi_list_networks` — identify guest network VLAN and subnet
- `unifi_list_wlans` — confirm which WLAN maps to the guest network

**Severity:** critical

**How to fix:** Create a V2 zone-based block rule from the Guest/Hotspot zone to the Internal/Private zone. Ensure no allow rules covering the same traffic exist with a lower index.

```yaml
# Security intent: deny all Guest-zone traffic into the Internal/Private zone.
unifi_create_firewall_policy:
  name: "SEG-02 Guest to Internal block"
  action: REJECT
  enabled: true
  source:
    zone_id: <Guest/Hotspot zone ID>
    matching_target: ANY
  destination:
    zone_id: <Internal/Private zone ID>
    matching_target: ANY
```

---

### SEG-03: Management VLAN Access Restriction

**Name:** Management VLAN accessible only from admin sources

**What to check:** Verify the management VLAN has an inbound rule that blocks traffic from non-management VLANs. Check that only explicitly whitelisted source IPs or groups (admin workstations) are permitted to initiate connections to the management VLAN.

**MCP tools needed:**
- `unifi_list_firewall_policies` — find rules referencing management VLAN as destination
- `unifi_list_legacy_firewall_rules` — retrieve legacy rules (the only source on a pre-zone-based site)
- `unifi_list_networks` — identify management VLAN subnet and VLAN ID
- `unifi_list_firewall_groups` — check for admin workstation IP group definitions

**Severity:** critical

**How to fix:** Create two V2 rules: (1) ALLOW from a zone scoped to the admin IPs (or an admin zone) to the management network, (2) BLOCK everything else into the management network. The ALLOW rule must be evaluated first: `index` cannot be set, so check the zone pair's order with `unifi_get_firewall_policy_order` and move the ALLOW ahead with `unifi_set_firewall_policy_order` if needed.

```yaml
# Security intent: only explicitly whitelisted admin IPs may reach the management network.
# Rule 1 — admin allow:
unifi_create_firewall_policy:
  name: "SEG-03 Allow admin IPs to management"
  action: ALLOW
  enabled: true
  source:
    zone_id: <Internal zone ID>
    matching_target: IP
    matching_target_type: SPECIFIC
    ips: [<admin workstation IP / CIDR>, ...]
  destination:
    zone_id: <Internal zone ID>
    matching_target: NETWORK
    matching_target_type: OBJECT
    network_ids: [<management network ID>]

# Rule 2 — catch-all block (must follow rule 1):
unifi_create_firewall_policy:
  name: "SEG-03 Block non-admin to management"
  action: BLOCK
  enabled: true
  source:
    zone_id: <Internal zone ID>
    matching_target: ANY
  destination:
    zone_id: <Internal zone ID>
    matching_target: NETWORK
    matching_target_type: OBJECT
    network_ids: [<management network ID>]
```

**MAC-based admin allow list:** If the admin sources are identified by client MAC rather than IP, a V2 firewall policy can match them directly with `source.matching_target: CLIENT` and `source.client_macs: [...]` (see the firewall-manager schema reference). That is the way to key the SEG-03 allow list on MAC.

A MAC ACL (`unifi_create_acl_rule`) cannot express a default deny on the management VLAN. An enabled BLOCK rule whose source and destination both match managed UniFi devices on the rule's network is refused, and an empty MAC list matches every MAC, so "block all other MACs" is refused there: device management travels between those devices. Use an ACL on the management VLAN only to block listed client MACs at the switch (L2, without passing through the gateway):

```yaml
# Security intent: keep specific non-admin clients off the management VLAN at the switch.
unifi_create_acl_rule:
  name: "SEG-03 Block non-admin client on management VLAN"
  acl_index: 10                              # lower = evaluated first
  action: "BLOCK"
  network_id: "<management network ID>"      # from unifi_list_networks
  source_macs: ["<client-mac-1>", "<client-mac-2>", ...]
  destination_macs: []                       # empty = any destination
  enabled: true
```


---

### SEG-04: Explicit Inter-VLAN Policies Required

**Name:** No implicit allow between VLANs

**What to check:** For every VLAN pair (source, destination) identified in `unifi_list_networks`, verify that at least one explicit firewall rule exists governing traffic between them (either allow or block). A pair with no matching rule relies on default behavior — flag this as a finding. Exclude the VLAN's own subnet (intra-VLAN traffic is out of scope).

**MCP tools needed:**
- `unifi_list_networks` — enumerate all VLANs and their subnets
- `unifi_list_firewall_policies` — enumerate all rules and map coverage
- `unifi_list_legacy_firewall_rules` — retrieve legacy rules (the only source on a pre-zone-based site)
- `unifi_list_firewall_groups` — resolve group memberships for rule sources/destinations

**Severity:** warning

**How to fix:** Audit each VLAN pair and create explicit ALLOW or REJECT/BLOCK rules covering the traffic intent. Document the intent in the rule name.

```yaml
# Security intent: make every inter-VLAN flow explicit (no implicit reliance on default).
unifi_create_firewall_policy:
  name: "SEG-04 Explicit <src>-to-<dst> policy"
  action: <ALLOW|REJECT|BLOCK>
  enabled: true
  source:
    zone_id: <source zone ID>
    matching_target: NETWORK
    matching_target_type: OBJECT
    network_ids: [<source VLAN network ID>]
  destination:
    zone_id: <destination zone ID>
    matching_target: NETWORK
    matching_target_type: OBJECT
    network_ids: [<destination VLAN network ID>]
```

---

## Egress Control Benchmarks

### EGR-01: High-Risk VLAN Outbound Filtering

**Name:** IoT and Guest VLANs have outbound (External-zone) filtering

**What to check:** Verify that the IoT and guest VLANs have at least one enabled V2 firewall policy whose source references their network and whose destination zone is the External zone. The rule should restrict outbound traffic — for example, scoping the destination to specific allowed IPs/CIDRs, or terminating with a catch-all BLOCK to External. No outbound rule for these high-risk zones is a finding.

**MCP tools needed:**
- `unifi_list_firewall_policies` — find policies whose `source.network_ids` references IoT/guest networks and whose `destination.zone_id` is the External zone
- `unifi_list_firewall_zones` — identify the External zone ID
- `unifi_list_networks` — identify IoT and guest VLAN network IDs

**Severity:** warning

**How to fix:** Create rules from the IoT/Guest zones to the External zone allowing only required outbound services, then terminate with a catch-all BLOCK rule for unmatched traffic.

```yaml
# Security intent: deny unmatched outbound from high-risk zone (IoT/Guest) to External.
unifi_create_firewall_policy:
  name: "EGR-01 IoT default outbound deny"
  action: BLOCK
  enabled: true
  source:
    zone_id: <IoT zone ID>
    matching_target: NETWORK
    matching_target_type: OBJECT
    network_ids: [<IoT network ID>]
  destination:
    zone_id: <External zone ID>
    matching_target: ANY
```

---

### EGR-02: DNS Forced Through Approved Resolvers

**Name:** DNS forced through approved resolvers

**What to check:** Map the intended client networks, approved resolver addresses, and unauthorized DNS destinations. Inspect V2 zone policies and NAT rules for UDP/TCP port 53 coverage, resolver exemptions, and conflicting rule order. Configuration readback establishes persistence; client-side queries establish enforcement.

**MCP tools needed:**
- `unifi_list_firewall_policies` and `unifi_list_firewall_zones` — inspect zone-based port matching and coverage
- `unifi_list_networks` — resolve client and resolver networks
- `unifi_list_nat_rules` and `unifi_get_nat_rule` — inspect native DNS translation and its source/destination scope
- `unifi_create_nat_rule`, `unifi_update_nat_rule`, `unifi_delete_nat_rule` — preview, apply and clean up an approved scoped test

**Severity:** warning

**How to fix:** For native IPv4 redirection, follow the [tested DNS redirect recipe](dns-redirect.md). It provides disabled DNAT/SNAT previews, explicit enable approval, same-subnet return-path handling, resolver source exclusion, UDP/TCP packet checks and cleanup. Start with the documented single-client/synthetic-destination scope; obtain approval and verify traffic again before expanding a policy.

V2 zone policies also support port matching (`SPECIFIC` with `port`, or `OBJECT` with `port_group_id`). An allow rule for approved resolver IPs alone does not enforce DNS egress. Blocking policies and NAT redirection have different packet paths; verify the chosen policy's actual coverage and ordering.

**Audit note:** Score `pass` only when saved rules cover the intended client networks and unauthorized DNS destinations, UDP/TCP traffic checks succeed, direct approved DNS remains usable, and resolver-origin traffic is excluded from redirection. Score `partial-pass` for configuration-only evidence or the recipe's narrower test scope. Record IPv6 and encrypted-DNS coverage separately; this IPv4 recipe does not prove them. MCP can manage native NAT rules, but a controller read cannot replace a controllable client/resolver traffic test.


---

### EGR-03: Known Malicious IP Ranges Blocked

**Name:** Threat intelligence IP block groups defined and applied

**What to check:** Verify at least one IP group exists named with a threat/block indicator (e.g., contains "threat", "block", "malicious", or "blacklist" in the name). Verify that IP group is referenced in at least one enabled WAN_OUT or LAN_IN drop rule. An empty IP group with no associated rule is also a finding.

**MCP tools needed:**
- `unifi_list_firewall_groups` — find threat-related groups, check member count
- `unifi_list_firewall_policies` — verify group is referenced in enabled drop rules

**Severity:** informational

**How to fix:** Create a firewall group of known malicious CIDRs (`unifi_create_firewall_group` with the threat-intel addresses), then reference its members as the destination IPs of a V2 BLOCK rule. Alternatively express the destination as `matching_target: IP` with the explicit list of CIDRs.

```yaml
# Security intent: deny outbound from the client zone to known malicious IP ranges.
unifi_create_firewall_policy:
  name: "EGR-03 Block known malicious destinations"
  action: BLOCK
  enabled: true
  source:
    zone_id: <client zone ID>
    matching_target: ANY
  destination:
    zone_id: <External zone ID>
    matching_target: IP
    matching_target_type: SPECIFIC
    ips: [<malicious CIDR>, ...]
```


---

## Rule Hygiene Benchmarks

### HYG-01: No Disabled Rules Duplicating Enabled Rules

**Name:** No redundant disabled rules

**What to check:** For every disabled firewall rule, check whether an enabled rule exists with an identical or overlapping source, destination, port, and action. If a disabled rule's traffic is fully covered by an enabled rule, the disabled rule is redundant. Report the disabled rule name and the matching enabled rule name.

**MCP tools needed:**
- `unifi_list_firewall_policies` — retrieve all rules with enabled status, source, destination, port, action fields

**Severity:** warning

**How to fix:** Delete the disabled rule if it is fully shadowed by an enabled rule. If the disabled rule was for rollback purposes, document this in the rule description.

```
unifi_delete_firewall_policy:
  policy_id: <redundant disabled rule ID>
```

---

### HYG-02: No Conflicting Rules for Same Traffic

**Name:** No rules with conflicting actions for identical traffic

**What to check:** For each pair of enabled rules with overlapping or identical source/destination/port criteria, check whether their actions conflict (one allows, one drops). When a conflict exists, determine whether rule index ordering resolves the conflict predictably. Flag cases where index order causes the less restrictive rule to win.

**MCP tools needed:**
- `unifi_list_firewall_policies` — retrieve all enabled rules with index, action, source, destination, port fields

**Severity:** critical

**How to fix:** Reorder rules so the more restrictive (drop) rule is evaluated before the allow rule, or remove one of the conflicting rules after determining the intended behavior. `index` cannot be updated; reorder the zone pair with the ordering tools, passing every ID from the read in the new order.

```
unifi_set_firewall_policy_order:
  source_zone_id: <source zone ID>
  destination_zone_id: <destination zone ID>
  before_predefined_ids: [<IDs from unifi_get_firewall_policy_order, drop rule first>]
  after_predefined_ids: [<IDs from unifi_get_firewall_policy_order>]
```

---

### HYG-03: No Rules Targeting Non-Existent Networks or Empty Groups

**Name:** All rule references resolve to valid objects

**What to check:** For every firewall rule that references a network ID or IP group ID in its source or destination, verify that the referenced object exists in `unifi_list_networks` or `unifi_list_firewall_groups` respectively. Also verify that referenced IP groups have at least one member. Report any rule with a dangling reference.

**MCP tools needed:**
- `unifi_list_firewall_policies` — extract network and IP group references from each rule
- `unifi_list_networks` — validate network IDs exist
- `unifi_list_firewall_groups` — validate group IDs exist and are non-empty

**Severity:** warning

**How to fix:** Either delete the rule with the dangling reference or recreate the missing network/IP group it targets.

```
unifi_delete_firewall_policy:
  policy_id: <rule with dangling reference>
```

---

### HYG-04: Rules Have Descriptive Names

**Name:** No rules with default or auto-generated names

**What to check:** Inspect the name/description field of every firewall rule. Flag rules whose names match default patterns: empty string, "Rule", "New Rule", "Untitled", numeric-only names, or names matching the pattern `Rule \d+`. A rule with no human-readable description is informational; a rule with a default placeholder name is a warning.

**MCP tools needed:**
- `unifi_list_firewall_policies` — retrieve name and description fields for all rules

**Severity:** warning

**How to fix:** Rename flagged rules with descriptive names that communicate traffic intent, source, destination, and purpose.

```
unifi_update_firewall_policy:
  policy_id: <rule ID>
  update_data:
    name: "<descriptive name>"
    description: "<intent and traffic details>"
```

---

### HYG-05: No Shadowing by Broader Rules

**Name:** Specific rules not unreachable due to broader rule above them

**What to check:** For each pair of enabled rules in the same source/destination zone pair (the same `ruleset` on a legacy site), check whether a rule with a lower index has a source/destination/port that is a superset of a rule with a higher index and the same action. The higher-index rule is then unreachable (shadowed). Also flag cases where a higher-index specific allow rule is preceded by a lower-index broad drop rule (rendering the specific allow dead).

**Predefined system policies are never findings.** A policy with `predefined: true` is generated by UniFi. It can't be edited, reordered or deleted, so there is nothing to fix. A user policy placed ahead of one, with a different action, is how an administrator overrides it. For example, a REJECT of Guest/Hotspot DNS to internal resolvers ahead of the system "Allow Public DNS" policy is a deliberate hardening rule. Penalizing it would reward removing the protection. Don't emit a HYG-05 finding when the shadowed policy is predefined. List the pair under system policy overrides in the report instead: the user policy, the predefined policy it overrides, and the traffic involved. Report shadowing only when the unreachable policy is user-defined.

**MCP tools needed:**
- `unifi_list_firewall_policies` with `include_predefined: true`, `summary: false` and `limit: 500` — retrieve all enabled rules with index, action, source, destination, port and `predefined` fields

**Severity:** warning

**How to fix:** Reorder rules so specific rules are evaluated before broader rules, or remove the unreachable rule if it is no longer needed.

```
unifi_set_firewall_policy_order:
  source_zone_id: <source zone ID>
  destination_zone_id: <destination zone ID>
  before_predefined_ids: [<IDs from unifi_get_firewall_policy_order, shadowed rule ahead of the broader one>]
  after_predefined_ids: [<IDs from unifi_get_firewall_policy_order>]
```

---

## Topology Benchmarks

### TOP-01: All Adopted Devices Online

**Name:** No adopted devices in offline state

**What to check:** Retrieve all devices via `unifi_list_devices`. For every adopted device whose `status` is not `online`, report it as a finding. Include the device name, MAC address, device type, and last-seen timestamp in the finding detail.

**MCP tools needed:**
- `unifi_list_devices` — retrieve all devices with status, adopted, name, mac, type, last_seen fields

**Severity:** critical

**How to fix:** Investigate the offline device — check physical connectivity, power status, and controller adoption status. If the device is decommissioned, remove it from the controller.

```
# Investigation only — no automated fix available
unifi_get_device_details:
  mac_address: <device MAC>
```

---

### TOP-02: Firmware Current on All Devices

**Name:** No devices with available firmware upgrades pending

**What to check:** Retrieve all devices via `unifi_list_devices`. For every device where `upgradable = true`, report it as a finding with the device name, current firmware version (`firmware`), and available firmware version (`upgrade_to_firmware` in the raw `unifi_get_device_details` object, when the controller reports it). Devices running outdated firmware may have known security vulnerabilities.

**MCP tools needed:**
- `unifi_list_devices` — retrieve all devices with `upgradable` and `firmware` fields
- `unifi_get_device_details` — the available version for a flagged device

**Severity:** warning

**How to fix:** Upgrade the device firmware. Schedule during a maintenance window.

```
unifi_upgrade_device:
  mac_address: <device MAC>
```

---

### TOP-03: Consistent VLAN Assignments Across Switch Uplinks

**Name:** All switch uplinks carry consistent VLAN trunk configurations

**What to check:** For each managed switch, retrieve its port configuration via `unifi_get_switch_ports` or `unifi_get_device_details`. For each trunk/uplink port, verify that the set of allowed VLANs matches the expected set defined by the connected VLANs in `unifi_list_networks`. Flag any uplink that is missing a VLAN that exists on the network, or carries a VLAN not defined in `unifi_list_networks`.

**MCP tools needed:**
- `unifi_list_devices` — identify managed switches by type
- `unifi_get_device_details` — retrieve port profiles and VLAN assignments per port
- `unifi_list_networks` — enumerate defined VLANs

**Severity:** warning

**How to fix:** Update the switch port profile to include all required VLANs, or remove undefined VLAN IDs from the port profile.

```
unifi_set_switch_port_profile:
  mac_address: <switch MAC>
  port_overrides:
    - port_idx: <uplink port index>
      portconf_id: <corrected port profile ID>
      # plus every other override field the port keeps (read with unifi_get_switch_ports)
```

Changes to an uplink's effective settings are refused, because they could cut the switch off; an uplink can only move to a profile that runs the same settings. A VLAN fix on an uplink usually belongs in the UniFi UI, or in `unifi_update_port_profile` on a profile no uplink uses.

---

### TOP-04: No Orphaned Port Profiles

**Name:** All defined port profiles are in use

**What to check:** Retrieve all port profiles via `unifi_list_port_profiles`. For each profile, check whether it is referenced by at least one port on at least one switch (via `unifi_get_device_details`). Any profile with zero references across all devices is orphaned. Report profile name and ID.

**MCP tools needed:**
- `unifi_list_port_profiles` — retrieve all defined port profiles with IDs and names
- `unifi_list_devices` — enumerate managed switches
- `unifi_get_device_details` — retrieve per-port profile assignments

**Severity:** informational

**How to fix:** Delete the orphaned port profile to reduce configuration clutter.

```
unifi_delete_port_profile:
  profile_id: <orphaned profile ID>
```

---

## Benchmark Summary Table

| ID | Category | Name | Severity |
|----|----------|------|----------|
| SEG-01 | Segmentation | IoT-to-LAN block rule exists | critical |
| SEG-02 | Segmentation | Guest network restricted to internet egress only | critical |
| SEG-03 | Segmentation | Management VLAN accessible only from admin sources | critical |
| SEG-04 | Segmentation | No implicit allow between VLANs | warning |
| EGR-01 | Egress Control | IoT and Guest VLANs have outbound filtering | warning |
| EGR-02 | Egress Control | DNS forced through approved resolvers | warning |
| EGR-03 | Egress Control | Known malicious IP ranges blocked | informational |
| HYG-01 | Rule Hygiene | No redundant disabled rules | warning |
| HYG-02 | Rule Hygiene | No conflicting rules for same traffic | critical |
| HYG-03 | Rule Hygiene | All rule references resolve to valid objects | warning |
| HYG-04 | Rule Hygiene | Rules have descriptive names | warning |
| HYG-05 | Rule Hygiene | No shadowing by broader rules | warning |
| TOP-01 | Topology | All adopted devices online | critical |
| TOP-02 | Topology | Firmware current on all devices | warning |
| TOP-03 | Topology | Consistent VLAN assignments across switch uplinks | warning |
| TOP-04 | Topology | No orphaned port profiles | informational |
