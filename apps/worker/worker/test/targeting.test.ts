import { describe, expect, it } from "vitest";
// Read from unifi-core itself, not a copy: the Python rules are tested against
// this same file, so a contract change that the worker does not follow fails here.
import contract from "../../../../packages/unifi-core/src/unifi_core/targeting/contract_v1.json";
import {
  CONFIGURATION_CODES,
  CONSOLE_HANDLE_PATTERN,
  ConsoleConfigurationError,
  ConsoleRegistry,
  FAN_OUT,
  REFUSAL_CODES,
  RESERVED_CONSOLE_HANDLES,
  TARGETING_CONTRACT_VERSION,
  TargetRefused,
  canonicalIdentity,
  isConsoleHandle,
  operationFor,
  resolveTargets,
} from "../src/targeting";
import { PREVIEW_REFUSAL } from "../src/preview";

type Expect = Record<string, unknown>;

/** Build a registry the way setup would: each console gets its own endpoint and identity */
function registryFor(consoles: Array<{ console: string; default_site: string | null }>): ConsoleRegistry {
  return new ConsoleRegistry(
    consoles.map((entry, index) => ({
      console: entry.console,
      endpoint: `192.0.2.${index + 1}`,
      identity: `mac:02:00:00:00:00:${(index + 1).toString(16).padStart(2, "0")}`,
      defaultSite: entry.default_site,
    })),
  );
}

function refusalOf(run: () => unknown): string | null {
  try {
    run();
    return null;
  } catch (error) {
    if (error instanceof TargetRefused || error instanceof ConsoleConfigurationError) return error.code;
    throw error;
  }
}

describe("targeting contract v1", () => {
  it("identifies itself and shares the worker's constants", () => {
    expect(contract.contract).toBe("unifi-console-targeting");
    expect(contract.version).toBe(TARGETING_CONTRACT_VERSION);
    expect(contract.fan_out).toBe(FAN_OUT);
    expect(contract.handle_pattern).toBe(CONSOLE_HANDLE_PATTERN);
    expect([...contract.reserved_handles].sort()).toEqual([...RESERVED_CONSOLE_HANDLES].sort());
    expect([...contract.refusal_codes].sort()).toEqual([...REFUSAL_CODES].sort());
    expect([...contract.configuration_codes].sort()).toEqual([...CONFIGURATION_CODES].sort());
    expect(contract.preview_refusal_code).toBe(PREVIEW_REFUSAL);
  });

  describe.each(contract.handle_cases)("handle %j", (testCase) => {
    it("is classified as the contract says", () => {
      expect(isConsoleHandle(testCase.value)).toBe(testCase.valid);
    });
  });

  describe.each(contract.operation_cases as Array<{ permission_action: unknown; risk: unknown; expect: unknown }>)(
    "operation %j",
    (testCase) => {
      it("is decided as the contract says", () => {
        if (typeof testCase.expect === "string") {
          expect(operationFor(testCase.permission_action, testCase.risk)).toBe(testCase.expect);
        } else {
          expect(refusalOf(() => operationFor(testCase.permission_action, testCase.risk))).toBe(
            (testCase.expect as Expect).refused,
          );
        }
      });
    },
  );

  describe.each(contract.targeting_cases as Array<Record<string, any>>)("$name", (testCase) => {
    it("resolves or refuses as the contract says", () => {
      const registry = registryFor(testCase.consoles);
      const { console, site, operation } = testCase.request;
      if ("refused" in testCase.expect) {
        expect(refusalOf(() => resolveTargets(registry, console, operation, site))).toBe(testCase.expect.refused);
      } else {
        const targets = resolveTargets(registry, console, operation, site);
        expect(targets.map((target) => [target.console, target.site])).toEqual(testCase.expect.targets);
      }
    });
  });

  describe.each(contract.registry_cases as Array<Record<string, any>>)("$name", (testCase) => {
    it("builds or refuses as the contract says", () => {
      const entries = testCase.consoles.map((entry: Record<string, string | null>) => ({
        console: entry.console as string,
        endpoint: entry.endpoint as string,
        identity: entry.identity,
      }));
      if ("refused" in testCase.expect) {
        expect(refusalOf(() => new ConsoleRegistry(entries))).toBe(testCase.expect.refused);
      } else {
        expect(new ConsoleRegistry(entries).mode).toBe(testCase.expect.mode);
      }
    });
  });

  describe.each(contract.identity_cases)("identity %j", (testCase) => {
    it("canonicalizes as the contract says", () => {
      expect(canonicalIdentity(testCase.token)).toBe(testCase.canonical);
    });
  });

  it("exercises every refusal and configuration code", () => {
    const refusals = new Set<string>();
    for (const c of [...contract.operation_cases, ...contract.targeting_cases] as Array<{ expect: unknown }>) {
      if (typeof c.expect === "object" && c.expect !== null && "refused" in c.expect) {
        refusals.add((c.expect as Expect).refused as string);
      }
    }
    expect([...refusals].sort()).toEqual([...REFUSAL_CODES].sort());
    const configuration = new Set(
      (contract.registry_cases as Array<{ expect: Expect }>).filter((c) => "refused" in c.expect).map((c) => c.expect.refused),
    );
    expect([...configuration].sort()).toEqual([...CONFIGURATION_CODES].sort());
  });
});

describe("worker-side registry rules", () => {
  it("refuses a name that is not a valid handle", () => {
    expect(refusalOf(() => new ConsoleRegistry([{ console: "Home Lab", endpoint: "a", identity: null }]))).toBe(
      "invalid_handle",
    );
  });

  it("can resolve in multi mode with one console when the caller sees more", () => {
    const registry = new ConsoleRegistry([{ console: "home", endpoint: "a", identity: "mac:02:00:00:00:00:01" }], {
      mode: "multi",
    });
    expect(refusalOf(() => resolveTargets(registry, null, "read"))).toBe("target_required");
    expect(resolveTargets(registry, "home", "write")).toEqual([{ console: "home", site: null }]);
  });

  it("requires an identity in multi mode even for one console", () => {
    expect(
      refusalOf(() => new ConsoleRegistry([{ console: "home", endpoint: "a", identity: null }], { mode: "multi" })),
    ).toBe("identity_required");
  });
});

describe("identity whitespace and length, as Core counts them", () => {
  it.each([
    ["a file separator, which Python strips", "controller:abc\x1c", null],
    ["a next-line, which Python strips", "controller:\x85abc", null],
    ["a no-break space", "controller:abc ", null],
    ["a byte-order mark, which Python keeps", "controller:abc﻿", "controller:abc﻿"],
  ])("treats %s at the edge as Core does", (_label, token, canonical) => {
    expect(canonicalIdentity(token)).toBe(canonical);
  });

  it("counts the value's length in code points", () => {
    const astral = "\u{1F600}";
    expect(canonicalIdentity(`controller:${astral.repeat(64)}`)).toBe(`controller:${astral.repeat(64)}`);
    expect(canonicalIdentity(`controller:${astral.repeat(65)}`)).toBeNull();
  });
});
