// src/result-images.ts
// A model sees a picture only as an MCP image block; encoded in the JSON it is
// unreadable text. Servers and the relay pass a picture as data, a record with
// image_base64 and an image content_type, and here it becomes a block the record
// names in attached_image, counting from 1. unifi-mcp-shared has the same rule for
// clients that use a server directly: result_images.py. Both are tested against
// its result_image_cases.json: change them together.

export type ImageBlock = { type: "image"; data: string; mimeType: string };

/** *result* with each picture taken out, and the pictures as image blocks in the order they are numbered */
export function attachImages(result: unknown): { result: unknown; images: ImageBlock[] } {
  const images: ImageBlock[] = [];
  const attach = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(attach);
    if (value === null || typeof value !== "object") return value;
    const { image_base64: data, content_type: mimeType } = value as Record<string, unknown>;
    if (typeof data !== "string" || !data || typeof mimeType !== "string" || !mimeType.startsWith("image/")) {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, attach(item)]));
    }
    images.push({ type: "image", data, mimeType });
    const number = images.length;
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => (key === "image_base64" ? ["attached_image", number] : [key, item])),
    );
  };
  return { result: attach(result), images };
}
