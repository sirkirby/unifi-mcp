// test/result-images.test.ts
import { describe, expect, it, vi } from "vitest";
import cases from "../../../../packages/unifi-mcp-shared/src/unifi_mcp_shared/result_image_cases.json";
import { handleMcpRequest, type RelayStub } from "../src/mcp-handler";
import { attachImages } from "../src/result-images";

describe("pictures in results", () => {
  it.each(cases)("$name", ({ result, attached, images }) => {
    expect(attachImages(result)).toEqual({
      result: attached,
      images: images.map(([data, mimeType]) => ({ type: "image", data, mimeType })),
    });
  });

  it.each([
    ["unifi_read", 0],
    ["unifi_execute", 1],
  ])("a bot gets them from %s as images, after the JSON", async (name, notes) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const { result, attached, images } = cases[1];
    const stub = { handleToolCall: vi.fn().mockResolvedValue(result) } as unknown as RelayStub;
    const response = await handleMcpRequest({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name } }, stub, "lazy");
    const { content } = response!.result as { content: Array<{ type: string; text: string }> };
    expect(JSON.parse(content[0].text)).toEqual(attached);
    expect(content.slice(1, 1 + images.length)).toEqual(images.map(([data, mimeType]) => ({ type: "image", data, mimeType })));
    expect(content).toHaveLength(1 + images.length + notes);
    vi.restoreAllMocks();
  });
});
