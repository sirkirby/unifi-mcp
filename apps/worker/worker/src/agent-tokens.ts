// src/agent-tokens.ts
import { accessAnswer, levelFrom, locationsOf, requestedLevel, storedLevel } from "./access";
import { generateToken, hashToken } from "./auth";
import type { AgentScope } from "./types";
import { MAX_AGENT_TOKEN_NAME_LENGTH } from "./types";

const error = (message: string, status = 400) => Response.json({ error: message }, { status });

/** Access keys: for scripts and tools that cannot sign in. Only a key's hash is kept. */
export class AgentTokens {
  constructor(private readonly sql: SqlStorage) {}

  initialize(): void {
    this.sql.exec(`CREATE TABLE IF NOT EXISTS agent_tokens (
      token_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, token_hash TEXT NOT NULL UNIQUE,
      read_only INTEGER NOT NULL, locations TEXT, created_at INTEGER NOT NULL)`);
  }

  /** What the key with this hash may do, or null when there is none. */
  scope(tokenHash: string): AgentScope | null {
    const row = this.sql.exec(`SELECT token_id, read_only, locations FROM agent_tokens WHERE token_hash = ?`, tokenHash).toArray()[0];
    return row
      ? { level: levelFrom(row.read_only), locations: locationsOf(row.locations), principal: `agent:${row.token_id as string}` }
      : null;
  }

  list() {
    return this.sql.exec(`SELECT token_id, name, read_only, locations, created_at FROM agent_tokens ORDER BY name`).toArray()
      .map((row) => ({
        token_id: row.token_id as string,
        name: row.name as string,
        ...accessAnswer(levelFrom(row.read_only)),
        locations: locationsOf(row.locations),
        created_at: row.created_at as number,
      }));
  }

  remove(tokenId: string): void {
    this.sql.exec(`DELETE FROM agent_tokens WHERE token_id = ?`, tokenId);
  }

  /** /api/agent-tokens. *resolve* finds the locations a request names. */
  async admin(request: Request, resolve: (input: unknown) => { ids: string[] } | { error: string }): Promise<Response> {
    const named = new URL(request.url).pathname.slice("/api/agent-tokens".length);
    if (!named && request.method === "GET") return Response.json({ agent_tokens: this.list() });
    if (!named && request.method === "POST") return this.create(request, resolve);
    if (named && request.method === "DELETE") return this.revoke(decodeURIComponent(named.slice(1)));
    return new Response("Not found", { status: 404 });
  }

  private async create(request: Request, resolve: (input: unknown) => { ids: string[] } | { error: string }): Promise<Response> {
    const body = await request.json<Record<string, unknown>>().catch(() => null);
    if (!body || typeof body !== "object" || Array.isArray(body)) return error("Invalid JSON body");
    const name = body.name;
    if (typeof name !== "string" || name.length === 0) return error("Missing name");
    if (name.length > MAX_AGENT_TOKEN_NAME_LENGTH) {
      return error(`name exceeds maximum length of ${MAX_AGENT_TOKEN_NAME_LENGTH} characters`);
    }
    // A null read_only has always meant the default. A null level names no level, so it is refused.
    const wanted = { level: body.level, read_only: body.read_only ?? undefined };
    const valid = requestedLevel(wanted);
    if ("error" in valid) return error(valid.error);
    const resolved = body.locations === undefined || body.locations === null ? { ids: null } : resolve(body.locations);
    if ("error" in resolved) return error(resolved.error);

    const token = generateToken();
    const tokenHash = await hashToken(token);

    // Read after the last wait, so nothing changes it before the write below.
    const [existing] = this.sql.exec(`SELECT read_only FROM agent_tokens WHERE name = ?`, name).toArray();
    const asked = requestedLevel(wanted, existing ? levelFrom(existing.read_only) : null);
    // A token only looks unless the caller asks for more.
    const level = ("level" in asked && asked.level) || "look";

    // Minting an existing name rotates its secret and replaces its scope.
    const [{ token_id }] = this.sql.exec(
      `INSERT INTO agent_tokens (token_id, name, token_hash, read_only, locations, created_at)
       VALUES (?, ?, ?, ?, ?, ?)
       ON CONFLICT(name) DO UPDATE SET
         token_hash = excluded.token_hash,
         read_only = excluded.read_only,
         locations = excluded.locations
       RETURNING token_id`,
      crypto.randomUUID(), name, tokenHash, storedLevel(level), resolved.ids && JSON.stringify(resolved.ids), Date.now(),
    ).toArray();
    return Response.json({ token_id, name, ...accessAnswer(level), locations: resolved.ids, token }, { status: 201 });
  }

  private revoke(idOrName: string): Response {
    // An ID wins over a name, so a token named after another token's ID cannot redirect a revocation.
    const all = this.sql.exec(`SELECT token_id, name FROM agent_tokens WHERE token_id = ? OR name = ?`, idOrName, idOrName).toArray();
    const found = all.find((row) => row.token_id === idOrName) ?? all[0];
    if (!found) return error("Agent token not found", 404);
    this.remove(String(found.token_id));
    return new Response(null, { status: 204 });
  }
}
