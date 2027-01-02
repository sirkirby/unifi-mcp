import { randomUUID } from "node:crypto";
import { defineConfig } from "vitest/config";

// These run a real local worker: seconds each, and longer on a busy machine.
const RUNTIME_TIMEOUT = 20_000;

export default defineConfig(async () => {
  const { cloudflareTest } = await import("@cloudflare/vitest-pool-workers");
  return {
    test: {
      projects: [
        { test: { name: "unit", globals: true, include: ["test/*.test.ts"] } },
        {
          plugins: [cloudflareTest({
            wrangler: { configPath: "./wrangler.toml" },
            remoteBindings: false,
            miniflare: {
              kvNamespaces: ["OAUTH_KV"],
              bindings: {
                OAUTH_PUBLIC_ORIGIN: "https://worker.example",
                ADMIN_TOKEN: randomUUID(),
                AGENT_TOKEN: randomUUID(),
                CORS_ALLOWED_ORIGINS: "https://worker.example",
              },
              outboundService(request) {
                if (request.url !== "https://app.example/client.json") throw new Error("Unexpected outbound request");
                return Response.json({
                  client_id: request.url, client_name: "Local test", redirect_uris: ["https://client.example/cb"],
                  token_endpoint_auth_method: "none",
                });
              },
            },
          })],
          test: { name: "runtime", testTimeout: RUNTIME_TIMEOUT, include: ["test/*.integration.ts"], exclude: ["test/unconfigured.integration.ts"] },
        },
        {
          plugins: [cloudflareTest({
            wrangler: { configPath: "./wrangler.toml" },
            remoteBindings: false,
            miniflare: { bindings: { ADMIN_TOKEN: randomUUID(), AGENT_TOKEN: randomUUID() } },
          })],
          test: { name: "unconfigured", testTimeout: RUNTIME_TIMEOUT, include: ["test/unconfigured.integration.ts"] },
        },
      ],
    },
  };
});
