import { version } from "../../package.json";
import { accessAnswer, levelFrom, locationsOf, requestedLevel, storedLevel } from "./access";
import { oauthOrigin, pairingCode, pairingHash, timingSafeEqual } from "./auth";
import type { AccessLevel, AgentScope, Env, OAuthAction, OAuthReview } from "./types";
import {
  MAX_AGENT_TOKEN_NAME_LENGTH, OAUTH_RATE_LIMITS, OAUTH_RESOURCE, OAUTH_RETENTION_MS, OAUTH_RETRY_MS, OAUTH_TRANSACTION_MS,
} from "./types";

const error = (message: string, status = 400) => Response.json({ error: message }, { status });
const refused = () => error("Invalid or expired authorization. Start again.");
const missing = () => new Response("Not Found", { status: 404 });

/** Owned by RelayObject. State transitions are synchronous, including the
 * final checks after an await. KV cleanup never decides local admission. */
export class OAuthState {
  private readonly sql: SqlStorage;

  constructor(private readonly storage: DurableObjectStorage, private readonly env: Env) {
    this.sql = storage.sql;
  }

  initialize() {
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_config (
      id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, generation INTEGER NOT NULL)`);
    this.sql.exec("INSERT OR IGNORE INTO oauth_config VALUES (1,0,0)");
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_pairings (
      hash TEXT PRIMARY KEY, name TEXT, read_only INTEGER NOT NULL, locations TEXT,
      expires_at INTEGER NOT NULL, state TEXT NOT NULL)`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_consent (
      handle TEXT PRIMARY KEY, browser TEXT NOT NULL, details TEXT NOT NULL, expires_at INTEGER NOT NULL,
      pairing TEXT)`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_grants (
      key TEXT PRIMARY KEY, provider_id TEXT, client_id TEXT NOT NULL, name TEXT,
      read_only INTEGER NOT NULL, locations TEXT, created_at INTEGER NOT NULL,
      last_used_at INTEGER, state TEXT NOT NULL, terminal_at INTEGER)`);
    // listUserGrants requires a user id. Keep the keys to reconcile even
    // if their records disappear, without ever enumerating provider KV.
    this.sql.exec("CREATE TABLE IF NOT EXISTS oauth_cleanup (key TEXT PRIMARY KEY)");
    // Which pairing a grant came from: an id that is not the code, so the CLI can tell its own connection apart.
    // And which home made it, by the hash of the token it used then.
    for (const [table, column] of [
      ["oauth_pairings", "id"], ["oauth_grants", "pairing_id"], ["oauth_pairings", "made_by"], ["oauth_grants", "made_by"],
    ]) {
      if (!this.sql.exec(`PRAGMA table_info(${table})`).toArray().some(row => row.name === column)) {
        this.sql.exec(`ALTER TABLE ${table} ADD COLUMN ${column} TEXT`);
      }
    }
    for (const [table, columns] of [
      ["oauth_grants", ["activated_at", "missing_since"]],
      ["oauth_cleanup", ["empty_since"]],
    ] as const) {
      const existing = this.sql.exec(`PRAGMA table_info(${table})`).toArray();
      for (const column of columns) {
        if (!existing.some(row => row.name === column)) {
          this.sql.exec(`ALTER TABLE ${table} ADD COLUMN ${column} INTEGER`);
        }
      }
    }
    // Older records have an approval time only. Give them a full grace period.
    this.sql.exec("UPDATE oauth_grants SET activated_at=? WHERE state='active' AND activated_at IS NULL", Date.now());
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_refresh (
      hash TEXT PRIMARY KEY, key TEXT NOT NULL REFERENCES oauth_grants(key) ON DELETE CASCADE,
      accepted_at INTEGER NOT NULL)`);
    this.sql.exec("CREATE INDEX IF NOT EXISTS oauth_refresh_key ON oauth_refresh(key)");
    // A lost-response retry can produce more than one child. Keep every
    // issued hash, including siblings the provider has already overwritten.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_issued (
      hash TEXT PRIMARY KEY, key TEXT NOT NULL REFERENCES oauth_grants(key) ON DELETE CASCADE,
      parent_hash TEXT)`);
    this.sql.exec("CREATE INDEX IF NOT EXISTS oauth_issued_parent ON oauth_issued(key, parent_hash)");
    this.sql.exec(`CREATE TABLE IF NOT EXISTS oauth_limits (
      action TEXT, bucket TEXT, address TEXT, hits INTEGER, expires_at INTEGER,
      PRIMARY KEY(action,bucket,address))`);
  }

  private config() {
    const row = this.sql.exec("SELECT enabled,generation FROM oauth_config").one();
    return { enabled: !!row.enabled, generation: Number(row.generation) };
  }

  private status() {
    const counts = this.sql.exec(`SELECT state, COUNT(*) n FROM oauth_grants GROUP BY state`).toArray();
    const pairings = this.sql.exec(`SELECT COUNT(*) n FROM oauth_pairings WHERE state='open' AND expires_at>?`, Date.now()).one().n;
    return Response.json({
      ...this.config(), configured: !!oauthOrigin(this.env), version,
      counts: {
        pairings, pending: 0, active: 0, revoked: 0, ended: 0, expired: 0,
        ...Object.fromEntries(counts.map(r => [r.state, r.n])),
      },
    });
  }

  private finish(key: string, state: "revoked" | "ended" | "expired") {
    this.sql.exec(`UPDATE oauth_grants SET state=?, terminal_at=? WHERE key=? AND terminal_at IS NULL`, state, Date.now(), key);
    this.sql.exec("DELETE FROM oauth_refresh WHERE key=?", key);
    this.sql.exec("DELETE FROM oauth_issued WHERE key=?", key);
  }

  async admin(request: Request, resolve: (input: unknown) => { ids: string[] } | { error: string }) {
    const url = new URL(request.url);
    const route = request.method + " " + url.pathname;
    if (route === "GET /api/oauth/status") return this.status();
    if (route === "POST /api/oauth/enable") {
      if (!oauthOrigin(this.env)) return error("Configure OAUTH_KV and a canonical HTTPS OAUTH_PUBLIC_ORIGIN first.");
      await this.schedule();
      this.sql.exec("UPDATE oauth_config SET enabled=1, generation=generation+1 WHERE enabled=0");
      return this.status();
    }
    if (route === "POST /api/oauth/disable") {
      this.storage.transactionSync(() => {
        this.sql.exec("UPDATE oauth_config SET enabled=0");
        this.sql.exec("UPDATE oauth_pairings SET state='void' WHERE state='open'");
        this.sql.exec("DELETE FROM oauth_consent");
        this.sql.exec("UPDATE oauth_grants SET state='revoked', terminal_at=? WHERE terminal_at IS NULL", Date.now());
        this.sql.exec("DELETE FROM oauth_refresh");
        this.sql.exec("DELETE FROM oauth_issued");
      });
      await this.reconcile();
      return this.status();
    }
    if (route === "POST /api/oauth/pairings") {
      const { generation } = this.config();
      const body = await request.json<Record<string, unknown>>().catch(() => null);
      if (!body || typeof body !== "object" || Array.isArray(body)) return error("Invalid JSON body");
      if (Object.keys(body).some(field => !["name", "level", "read_only", "locations"].includes(field))) {
        return error("Pairings accept only name, level or read_only, and locations");
      }
      const { name = null, locations = null } = body;
      if (name !== null && (typeof name !== "string" || !name.trim() || name.length > MAX_AGENT_TOKEN_NAME_LENGTH)) {
        return error("Invalid pairing name");
      }
      const asked = requestedLevel(body);
      if ("error" in asked) return error(asked.error);
      const level = asked.level ?? "look";
      const targets = locations === null ? { ids: null } : resolve(locations);
      if ("error" in targets) return error(targets.error);
      const made = this.openPairing({ ...await this.newCode(), generation }, name, level, targets.ids, null);
      if (!made) return error("Enable OAuth first", 409);
      return Response.json({ ...made, name, ...accessAnswer(level), locations: targets.ids },
        { status: 201, headers: { "Cache-Control": "no-store" } });
    }
    const [, pairingId, ending] = url.pathname.match(/^\/api\/oauth\/pairings\/([a-f0-9-]+)(\/end)?$/) ?? [];
    if (pairingId && request.method === (ending ? "POST" : "GET")) {
      if (ending) this.endPairing(pairingId);
      return this.pairing(pairingId);
    }
    if (route === "GET /api/oauth/grants") {
      const limit = Number(url.searchParams.get("limit") ?? 50);
      const cursor = url.searchParams.get("cursor") ?? "";
      if (!Number.isInteger(limit) || limit < 1 || limit > 100) return error("limit must be 1 to 100");
      await this.reconcile();
      const rows = this.sql.exec(`SELECT key,client_id,name,read_only,locations,created_at,last_used_at,state,terminal_at,pairing_id
        FROM oauth_grants WHERE key>? ORDER BY key LIMIT ?`, cursor, limit + 1).toArray();
      const grants = rows.slice(0, limit).map(row => ({
        ...row, ...accessAnswer(levelFrom(row.read_only)), locations: locationsOf(row.locations),
      }));
      return Response.json({ grants, cursor: rows.length > limit ? rows[limit - 1].key : null });
    }
    const key = url.pathname.match(/^\/api\/oauth\/grants\/([a-f0-9-]+)$/)?.[1];
    if (request.method === "PATCH" && key) {
      const body = await request.json<Record<string, unknown>>().catch(() => null);
      if (!body || typeof body !== "object" || Object.keys(body).some(field => !["level", "read_only"].includes(field))) {
        return error("Send only level or read_only");
      }
      // A pending grant keeps what its owner reviewed.
      const row = this.record(key);
      const active = row?.state === "active";
      const asked = requestedLevel(body, active ? levelFrom(row.read_only) : null);
      if ("error" in asked) return error(asked.error);
      if (!asked.level) return error("Send level or read_only");
      if (!active) return missing();
      this.setLevel(key, asked.level);
      return Response.json({ key, name: row.name, ...accessAnswer(asked.level) });
    }
    if (request.method === "DELETE" && key) {
      if (!this.record(key)) return missing();
      await this.end(key);
      return new Response(null, { status: 204 });
    }
    return missing();
  }

  /** The address bots sign in at, or null while they cannot. */
  address(): { address: string | null } {
    const origin = this.config().enabled && oauthOrigin(this.env);
    return { address: origin ? origin + OAUTH_RESOURCE : null };
  }

  /** The bots that are signed in, by local records only: the alarm ends the ones the provider forgot. */
  active() {
    return this.sql.exec(`SELECT key,client_id,name,read_only,locations,created_at,last_used_at
      FROM oauth_grants WHERE state='active' ORDER BY created_at, key`).toArray().map((row) => ({
      key: String(row.key),
      client_id: String(row.client_id),
      name: row.name as string | null,
      level: levelFrom(row.read_only),
      locations: locationsOf(row.locations),
      created_at: Number(row.created_at),
      last_used_at: row.last_used_at as number | null,
    }));
  }

  /** Every call reads this row, so it holds from the bot's next one. */
  setLevel(key: string, level: AccessLevel): void {
    this.sql.exec("UPDATE oauth_grants SET read_only=? WHERE key=?", storedLevel(level), key);
  }

  rename(key: string, name: string): void {
    this.sql.exec("UPDATE oauth_grants SET name=? WHERE key=?", name, key);
  }

  /** Shut a bot out. That is done before this waits for anything. */
  async end(key: string): Promise<void> {
    this.finish(key, "revoked");
    await this.reconcile(key);
  }

  /** A pairing code that nothing accepts yet, made while sign-in was as it is now. */
  async newCode() {
    const { generation } = this.config();
    const code = pairingCode();
    return { code, hash: await pairingHash(code), generation };
  }

  /**
   * Let the code sign in one bot. Null when sign-in is off, or was turned off since the code was made.
   * *madeBy* is the hash of the token of the home that asked, or null for the admin API.
   */
  openPairing({ code, hash, generation }: { code: string; hash: string; generation: number }, name: string | null,
    level: AccessLevel, locations: string[] | null, madeBy: string | null) {
    const current = this.config();
    if (!oauthOrigin(this.env) || !current.enabled || current.generation !== generation) return null;
    const expires_at = Date.now() + OAUTH_TRANSACTION_MS;
    const pairing_id = crypto.randomUUID();
    this.sql.exec(`INSERT INTO oauth_pairings (hash,name,read_only,locations,expires_at,state,id,made_by)
      VALUES (?,?,?,?,?,'open',?,?)`,
      hash, name, storedLevel(level), locations && JSON.stringify(locations), expires_at, pairing_id, madeBy);
    return { code, pairing_id, expires_at };
  }

  /** The locations a pairing was made for. An unused one is forgotten some time after it expires. */
  madeFor(pairingId: string): string[] | null {
    const row = this.sql.exec(`SELECT locations FROM oauth_pairings WHERE id=?1
      UNION ALL SELECT locations FROM oauth_grants WHERE pairing_id=?1`, pairingId).toArray()[0];
    return row ? locationsOf(row.locations) : null;
  }

  /** What became of a pairing code. Local records only: this is asked every few seconds while someone adds a bot. */
  pairing(id: string): Response {
    this.dropOrphans();
    const pairing = this.sql.exec("SELECT state,expires_at FROM oauth_pairings WHERE id=?", id).toArray()[0];
    const grant = this.sql.exec(`SELECT key,state,read_only,
      EXISTS(SELECT 1 FROM oauth_issued i WHERE i.key=oauth_grants.key) signed_in
      FROM oauth_grants WHERE pairing_id=?`, id).toArray()[0];
    if (!pairing && !grant) return missing();
    const expired = !grant && pairing.state === "open" && Number(pairing.expires_at) <= Date.now();
    return Response.json({
      state: grant ? "used" : expired ? "expired" : pairing.state,
      // signed_in: the bot has been given its credentials, not only been approved.
      grant: grant
        ? { key: grant.key, state: grant.state, ...accessAnswer(levelFrom(grant.read_only)), signed_in: !!grant.signed_in }
        : null,
    });
  }

  /** Close a pairing nobody finished. A bot that signed in just before keeps its connection. */
  endPairing(id: string): void {
    this.endUnfinished("id=?", "pairing_id=?", id);
  }

  /** Close everything a home began with this token and nobody finished. */
  endMadeBy(tokenHash: string): void {
    this.endUnfinished("made_by=?", "made_by=?", tokenHash);
  }

  /**
   * End what a home began with a token it no longer has. Whoever replaces a token shuts out everything its last holder
   * left open, however it was replaced.
   */
  private dropOrphans(): void {
    const orphaned = "made_by IS NOT NULL AND made_by NOT IN (SELECT relay_token_hash FROM locations)";
    this.endUnfinished(orphaned, orphaned);
  }

  /**
   * End the unused codes and the unfinished sign-ins these conditions name, in one step. A bot has finished once a
   * credential of its own is on record. Until then it may have been let in already, with the answer still on its way:
   * that answer is refused when the record is made.
   */
  private endUnfinished(pairings: string, grants: string, ...given: string[]): void {
    this.storage.transactionSync(() => {
      this.sql.exec(`UPDATE oauth_pairings SET state='void' WHERE state='open' AND ${pairings}`, ...given);
      const unfinished = this.sql.exec(`SELECT key FROM oauth_grants WHERE ${grants} AND (state='pending' OR
        (state='active' AND NOT EXISTS(SELECT 1 FROM oauth_issued i WHERE i.key=oauth_grants.key)))`, ...given).toArray();
      for (const { key } of unfinished) this.finish(String(key), "revoked");
    });
  }

  private record(key: string) {
    return this.sql.exec("SELECT * FROM oauth_grants WHERE key=?", key).toArray()[0];
  }

  scope(key: string): AgentScope | null {
    if (!key || !oauthOrigin(this.env) || !this.config().enabled) return null;
    const row = this.record(key);
    if (!row) this.sql.exec("INSERT OR IGNORE INTO oauth_cleanup (key) VALUES (?)", key);
    if (row?.state !== "active") return null;
    this.sql.exec("UPDATE oauth_grants SET last_used_at=? WHERE key=?", Date.now(), key);
    return { principal: "oauth:" + key, level: levelFrom(row.read_only), locations: locationsOf(row.locations) };
  }

  /** Private Worker-to-object commands. No network waits while authorizing. */
  command(input: OAuthAction): Response {
    const config = this.config();
    if (!oauthOrigin(this.env) || !config.enabled) return missing();
    this.dropOrphans();
    const now = Date.now();
    switch (input.op) {
      case "enabled":
        return Response.json(config);
      case "rate": {
        const limits = OAUTH_RATE_LIMITS[input.action];
        for (const bucket of ["ip", "global"] as const) {
          const row = this.sql.exec(`INSERT INTO oauth_limits VALUES (?,?,?,1,?)
            ON CONFLICT(action,bucket,address) DO UPDATE SET
              hits=CASE WHEN expires_at<=? THEN 1 ELSE hits+1 END,
              expires_at=CASE WHEN expires_at<=? THEN excluded.expires_at ELSE expires_at END RETURNING hits`,
            input.action, bucket, bucket === "global" ? "" : input.ip, now + 60000, now, now).one();
          if (Number(row.hits) > limits[bucket]) return error("Too many requests", 429);
        }
        break;
      }
      case "begin":
        if (config.generation !== input.generation) return refused();
        this.sql.exec("INSERT INTO oauth_consent VALUES (?,?,?,?,NULL)",
          input.handle, input.browser, JSON.stringify(input.details), now + OAUTH_TRANSACTION_MS);
        break;
      case "check": {
        const tx = this.sql.exec("SELECT * FROM oauth_consent WHERE handle=? AND expires_at>? AND pairing IS NULL",
          input.handle, now).toArray()[0];
        if (!tx || !timingSafeEqual(input.browser, String(tx.browser))) return refused();
        const row = this.sql.exec("SELECT * FROM oauth_pairings WHERE hash=? AND state='open' AND expires_at>?",
          input.hash, now).toArray()[0];
        if (!row || !timingSafeEqual(input.hash, String(row.hash))) return refused();
        this.sql.exec("UPDATE oauth_consent SET pairing=? WHERE handle=?", input.hash, input.handle);
        const locations = locationsOf(row.locations)?.map(id => {
          const location = this.sql.exec("SELECT location_name FROM locations WHERE location_id=?", id).toArray()[0];
          return location ? location.location_name + " (" + id + ")" : id;
        }) ?? null;
        return Response.json({
          details: JSON.parse(String(tx.details)), level: levelFrom(row.read_only), locations,
        } satisfies OAuthReview);
      }
      case "deny":
        this.sql.exec("DELETE FROM oauth_consent WHERE handle=?", input.handle);
        break;
      case "approve":
        return this.storage.transactionSync(() => {
          const tx = this.sql.exec("DELETE FROM oauth_consent WHERE handle=? AND expires_at>? RETURNING *",
            input.handle, now).toArray()[0];
          if (!tx?.pairing || JSON.parse(String(tx.details)).clientId !== input.clientId) return refused();
          const row = this.sql.exec(`UPDATE oauth_pairings SET state='used'
            WHERE hash=? AND state='open' AND expires_at>? RETURNING *`, tx.pairing, now).toArray()[0];
          if (!row) return refused();
          const key = crypto.randomUUID();
          this.sql.exec(`INSERT INTO oauth_grants (key,client_id,name,read_only,locations,created_at,state,pairing_id,made_by)
            VALUES (?,?,?,?,?,?,'pending',?,?)`, key, input.clientId, row.name, row.read_only, row.locations, now, row.id, row.made_by);
          this.sql.exec("INSERT INTO oauth_cleanup (key) VALUES (?)", key);
          return Response.json({ key });
        });
      case "exchange": {
        const row = this.record(input.key);
        if (!row || row.terminal_at !== null || row.client_id !== input.clientId) return refused();
        if (row.state === "pending" && Number(row.created_at) + OAUTH_TRANSACTION_MS <= now) {
          this.finish(input.key, "expired");
          return refused();
        }
        if (input.refresh) {
          if (row.state !== "active" || row.provider_id !== input.providerId) return refused();
        } else {
          if (row.state !== "pending") return error("Exchange already admitted", 409);
          this.sql.exec("UPDATE oauth_grants SET state='active', provider_id=?, activated_at=? WHERE key=?",
            input.providerId, now, input.key);
        }
        break;
      }
      case "codeIssued":
        if (this.record(input.key)?.state !== "pending") return error("invalid_grant");
        break;
      case "retry":
        if (this.reused(input.hash, now)) return error("invalid_grant");
        break;
      case "rejected": {
        // Only a hash we issued can establish a competing branch. Never
        // derive the grant to revoke from the presented token's prefix.
        const issued = this.sql.exec("SELECT key FROM oauth_issued WHERE hash=?", input.hash).toArray()[0];
        if (issued) this.finish(String(issued.key), "revoked");
        break;
      }
      case "accepted":
        if (this.record(input.key)?.state !== "active") return error("invalid_grant");
        // Recheck after provider I/O in case a successor was redeemed while
        // this request was in flight. Record both sides before releasing it.
        if (input.parent && this.reused(input.parent, now)) return error("invalid_grant");
        this.storage.transactionSync(() => {
          if (input.parent) {
            this.sql.exec("INSERT OR IGNORE INTO oauth_refresh VALUES (?,?,?)", input.parent, input.key, now);
          }
          // A successful issue proves the provider grant exists, whatever an
          // earlier listing missed.
          this.sql.exec("UPDATE oauth_grants SET missing_since=NULL WHERE key=?", input.key);
          this.sql.exec("INSERT INTO oauth_issued (hash,key,parent_hash) VALUES (?,?,?)",
            input.issued, input.key, input.parent);
        });
        break;
    }
    return new Response(null, { status: 204 });
  }

  /** A retry is plausible only until a replacement was used, and at most
   * 60 seconds from the first successful exchange of this token. */
  private reused(hash: string, now: number): boolean {
    const row = this.sql.exec(`SELECT r.key FROM oauth_refresh r
      WHERE r.hash=? AND (r.accepted_at<? OR EXISTS (
        SELECT 1 FROM oauth_issued child JOIN oauth_refresh used ON used.hash=child.hash
        WHERE child.key=r.key AND child.parent_hash=r.hash
      ))`, hash, now - OAUTH_RETRY_MS).toArray()[0];
    if (!row) return false;
    this.finish(String(row.key), "revoked");
    return true;
  }

  private async schedule() {
    if (await this.storage.getAlarm() === null) await this.storage.setAlarm(Date.now() + OAUTH_TRANSACTION_MS);
  }

  async alarm() {
    const now = Date.now();
    for (const table of ["oauth_pairings", "oauth_limits", "oauth_consent"]) {
      this.sql.exec(`DELETE FROM ${table} WHERE expires_at<=?`, now);
    }
    await this.reconcile();
    // Retention exceeds how long the provider keeps an unused grant. Do not keep
    // identifiers forever after a deployment has removed its KV binding.
    const cutoff = now - OAUTH_RETENTION_MS;
    // What a live grant exchanged stays however old it is: it is how a stolen token is noticed.
    this.sql.exec("DELETE FROM oauth_cleanup WHERE key IN (SELECT key FROM oauth_grants WHERE terminal_at<=?)", cutoff);
    this.sql.exec("DELETE FROM oauth_grants WHERE terminal_at<=?", cutoff);
    const work = this.sql.exec("SELECT 1 FROM oauth_grants UNION ALL SELECT 1 FROM oauth_cleanup LIMIT 1");
    if (this.config().enabled || work.toArray().length) await this.schedule();
  }

  async reconcile(only?: string) {
    const now = Date.now();
    this.sql.exec(`UPDATE oauth_grants SET state='expired', terminal_at=?
      WHERE state='pending' AND created_at<=?`, now, now - OAUTH_TRANSACTION_MS);
    if (!oauthOrigin(this.env)) return;
    const { providerHelpers } = await import("./oauth");
    const api = providerHelpers(this.env);
    const keys = only ? [only] : this.sql.exec("SELECT key FROM oauth_cleanup").toArray().map(r => String(r.key));
    for (const key of keys) {
      const before = this.record(key);
      try {
        let cursor: string | undefined;
        let found = false;
        let empty = true;
        do {
          const page = await api.listUserGrants(key, { cursor });
          cursor = page.cursor;
          for (const grant of page.items) {
            empty = false;
            // completeAuthorization stores the code in this very grant. A
            // listing or alarm during the redirect must leave it exchangeable.
            const current = this.record(key);
            if (!current || current.terminal_at !== null) {
              // A positive observation breaks the absence even if cleanup fails.
              this.sql.exec("UPDATE oauth_cleanup SET empty_since=NULL WHERE key=? AND empty_since IS NOT NULL", key);
              await api.revokeGrant(grant.id, key);
            } else if (current.provider_id === grant.id) {
              found = true;
              if (current.missing_since !== null) {
                this.sql.exec("UPDATE oauth_grants SET missing_since=NULL WHERE key=?", key);
              }
            }
          }
        } while (cursor);
        // A terminal decision is local. Revoke a known id immediately even
        // when the list is stale, and retry if revocation throws.
        if (empty && before?.terminal_at != null && before.provider_id) {
          await api.revokeGrant(String(before.provider_id), key);
        }

        // Only a complete listing can establish absence. Re-read after KV I/O
        // in case another sweep cleared the marker or the grant changed state.
        const observed = Date.now();
        const cutoff = observed - OAUTH_TRANSACTION_MS;
        if (before?.state === "active" && !found) {
          const current = this.record(key);
          if (current?.state !== "active") continue;
          if (current.missing_since === null) {
            this.sql.exec("UPDATE oauth_grants SET missing_since=? WHERE key=?", observed, key);
          } else if (Number(current.missing_since) <= cutoff && Number(current.activated_at) <= cutoff) {
            this.finish(key, "ended");
          }
        }

        if (empty && (!before || before.terminal_at !== null)) {
          // Even an old terminal record or an orphan needs two empty sweeps.
          this.sql.exec("UPDATE oauth_cleanup SET empty_since=? WHERE key=? AND empty_since IS NULL", observed, key);
          this.sql.exec("DELETE FROM oauth_cleanup WHERE key=? AND empty_since<=?", key, cutoff);
        }
      } catch {
        // An unavailable provider is not evidence of revocation. Retry on the next alarm.
      }
    }
  }
}
