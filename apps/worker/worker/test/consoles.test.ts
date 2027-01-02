// test/consoles.test.ts
//
// The consoles a caller can reach through registered relays, and how a tool's
// consoles are checked before anything is routed.

import { describe, expect, it } from "vitest";
import cases from "../../../../packages/unifi-mcp-shared/src/unifi_mcp_shared/tool_effect_cases.json";
import {
  configurationProblem,
  configurationProblems,
  consoleMode,
  consoleSlots,
  toolEffect,
  toolOperation,
  withConsoleArgument,
  type LocationCatalog,
} from "../src/consoles";
import type { ToolInfo } from "../src/types";

const NETWORK = "unifi-network-mcp";
const PROTECT = "unifi-protect-mcp";

function tool(name: string, server: string | undefined, action: string | null = "read"): ToolInfo {
  return { name, description: "", serverOrigin: server, permission_action: action, risk: null };
}

const lake: LocationCatalog = {
  locationId: "loc-l",
  locationName: "lake-house",
  tools: [tool("unifi_list_clients", NETWORK), tool("protect_list_cameras", PROTECT)],
  servers: [
    {
      server: NETWORK,
      consoles: [
        { console: "lake", identity: "mac:02-00-00-00-00-0B", default_site: "cabin" },
        { console: "barn", identity: "mac:02:00:00:00:00:0c", default_site: null },
      ],
    },
    { server: PROTECT, consoles: null },
  ],
};

describe("consoleSlots", () => {
  it("serves each published console, and names a server that publishes none after its location", () => {
    const slots = consoleSlots([lake]);

    expect(slots.map((slot) => [slot.console, slot.server, slot.identity, slot.forwardConsole, slot.published])).toEqual([
      ["lake", NETWORK, "mac:02:00:00:00:00:0b", true, true],
      ["barn", NETWORK, "mac:02:00:00:00:00:0c", true, true],
      ["lake-house", PROTECT, null, false, false],
    ]);
    expect(consoleMode(slots)).toBe("multi");
  });

  it("treats a relay without console targeting as one console per location", () => {
    const slots = consoleSlots([{ ...lake, servers: null }]);

    expect(slots.map((slot) => [slot.console, slot.server, slot.published])).toEqual([
      ["lake-house", NETWORK, false],
      ["lake-house", PROTECT, false],
    ]);
    expect(consoleMode(slots)).toBe("single");
    expect(configurationProblems(slots, "single").size).toBe(0);
  });

  it("counts consoles by name and identity, never merging a location-named one with a published name", () => {
    const home = { console: "home", identity: "mac:02:00:00:00:00:0a", default_site: "default" };
    const at = (servers: LocationCatalog["servers"]): LocationCatalog => ({
      locationId: "loc-h",
      locationName: "home",
      tools: [tool("unifi_list_clients", NETWORK), tool("protect_list_cameras", PROTECT)],
      servers,
    });

    // Protect publishes nothing at a location called home: not Network's home.
    expect(consoleMode(consoleSlots([at([{ server: NETWORK, consoles: [home] }, { server: PROTECT, consoles: null }])]))).toBe(
      "multi",
    );
    // Same name, another identity (or none): two consoles.
    expect(
      consoleMode(
        consoleSlots([
          at([
            { server: NETWORK, consoles: [home] },
            { server: PROTECT, consoles: [{ ...home, identity: "mac:02:00:00:00:00:0b" }] },
          ]),
        ]),
      ),
    ).toBe("multi");
    expect(
      consoleMode(
        consoleSlots([at([{ server: NETWORK, consoles: [home] }, { server: PROTECT, consoles: [{ ...home, identity: null }] }])]),
      ),
    ).toBe("multi");
    // Same name and identity: one console. Both unnamed: one, as before.
    expect(consoleMode(consoleSlots([at([{ server: NETWORK, consoles: [home] }, { server: PROTECT, consoles: [home] }])]))).toBe(
      "single",
    );
    expect(
      consoleMode(consoleSlots([at([{ server: NETWORK, consoles: null }, { server: PROTECT, consoles: null }])])),
    ).toBe("single");
  });

  it("carries a server's reported error as its console's problem", () => {
    const slots = consoleSlots([{ ...lake, servers: [{ server: NETWORK, consoles: null, error: "upgrade the server" }] }]);

    const problem = configurationProblem(slots.filter((slot) => slot.server === NETWORK), "single");

    expect(problem?.message).toBe(`the server ${NETWORK} at location 'lake-house' cannot be used: upgrade the server`);
  });
});

describe("configurationProblem", () => {
  it("asks an unnamed console to be named with setup, including a server configured by environment", () => {
    const slots = consoleSlots([lake]).filter((slot) => slot.server === PROTECT);

    const problem = configurationProblem(slots, "multi");

    expect(problem?.locationIds).toEqual(["loc-l"]);
    expect(problem?.message).toContain("set-env.sh --target <target> UNIFI_PROTECT_CONSOLE_NAME=<name>");
    expect(problem?.message).toContain("UNIFI_PROTECT_CONSOLE_IDENTITY");
  });

  it("needs no name or identity while it is the only console in view", () => {
    const slots = consoleSlots([lake]).filter((slot) => slot.server === PROTECT);

    expect(configurationProblem(slots, "single")).toBeNull();
  });

  it("refuses two consoles that report one identity under different names", () => {
    const office: LocationCatalog = {
      locationId: "loc-o",
      locationName: "office",
      tools: [tool("unifi_list_clients", NETWORK)],
      servers: [{ server: NETWORK, consoles: [{ console: "office", identity: "mac:02:00:00:00:00:0b" }] }],
    };
    const slots = consoleSlots([lake, office]).filter((slot) => slot.server === NETWORK);

    expect(configurationProblem(slots, "multi")?.message).toContain("give them one name");
  });

  it("reports one identity under two names before a missing identity, in the contract's order", () => {
    const office: LocationCatalog = {
      locationId: "loc-o",
      locationName: "office",
      tools: [tool("unifi_list_clients", NETWORK), tool("protect_list_cameras", PROTECT)],
      servers: [
        { server: NETWORK, consoles: [{ console: "office", identity: "mac:02:00:00:00:00:0b" }] },
        { server: PROTECT, consoles: null },
      ],
    };
    const view = consoleSlots([lake, office]);
    // The unnamed Protect console comes first in the tool's group; the conflict still wins.
    const group = view.filter((slot) => slot.server === PROTECT || slot.console === "lake");

    const message = configurationProblem(group, "multi", view)?.message ?? "";
    expect(message).toContain("are the same console");
    // Callers see the names only: an identity is derived from the console's MAC.
    expect(message).not.toMatch(/mac:|02:00:00/);
  });

  it("suggests the name another product already uses at the location", () => {
    const view = consoleSlots([lake]);
    const protect = view.filter((slot) => slot.server === PROTECT);

    const message = configurationProblem(protect, "multi", view)?.message;

    expect(message).toContain("UNIFI_PROTECT_CONSOLE_NAME=lake");
    expect(message).toContain("join them into one console");
  });
});

describe("toolOperation", () => {
  it("is a write when any location declares one, unclassified when any declares nothing, else a read", () => {
    expect(toolOperation([tool("t", NETWORK, "read"), tool("t", NETWORK, "update")])).toBe("write");
    expect(toolOperation([tool("t", NETWORK, "read"), tool("t", NETWORK, null)])).toBeNull();
    expect(toolOperation([tool("t", NETWORK, "read")])).toBe("read");
    expect(toolOperation([])).toBeNull();
  });
});

describe("withConsoleArgument", () => {
  it("replaces a server's own console property with the caller's whole view", () => {
    const own: ToolInfo = {
      ...tool("unifi_update_wlan", NETWORK, "update"),
      input_schema: { type: "object", properties: { console: { type: "string", enum: ["lake"] } }, required: ["console"] },
    };

    const presented = withConsoleArgument(own, ["lake", "home"], "write");

    expect(presented.input_schema).toBeUndefined();
    expect(presented.inputSchema).toEqual({
      type: "object",
      properties: { console: { type: "string", enum: ["home", "lake"], description: expect.any(String) } },
      required: ["console"],
    });
  });

  it("adds the worker's preview_token to a write that can be previewed, and only there", () => {
    const write: ToolInfo = {
      ...tool("unifi_update_wlan", NETWORK, "update"),
      inputSchema: { type: "object", properties: { confirm: { type: "boolean" } } },
    };
    const direct: ToolInfo = { ...tool("reboot_now", NETWORK, "update"), inputSchema: { type: "object", properties: {} } };
    const read: ToolInfo = {
      ...tool("unifi_list_clients", NETWORK, "read"),
      inputSchema: { type: "object", properties: { confirm: { type: "boolean" } } },
    };

    expect(withConsoleArgument(write, ["home", "lake"], "write").inputSchema!.properties).toMatchObject({
      preview_token: { type: "string", description: expect.stringContaining("preview") },
    });
    expect(withConsoleArgument(write, ["home", "lake"], "write").inputSchema!.required).toEqual(["console"]);
    expect(withConsoleArgument(direct, ["home", "lake"], "write").inputSchema!.properties).not.toHaveProperty(
      "preview_token",
    );
    expect(withConsoleArgument(read, ["home", "lake"], "read").inputSchema!.properties).not.toHaveProperty(
      "preview_token",
    );
  });

  it("leaves a tool that declares no action as it is", () => {
    const unclassified = tool("mystery", NETWORK, null);

    expect(withConsoleArgument(unclassified, ["lake", "home"], null)).toBe(unclassified);
  });
});

// The MCP servers classify tools by the same rule; one case file holds both to it.
describe("toolEffect", () => {
  it.each(cases)("gives $name the $effect effect", ({ annotations, permission_action, risk, effect }) => {
    const record = { name: "t", description: "", annotations: annotations ?? undefined, permission_action, risk } as ToolInfo;
    expect(toolEffect([record])).toBe(effect);
  });

  it("treats a tool with no record as disruptive", () => {
    expect(toolEffect([])).toBe("disrupt");
  });
});
