// src/home-codes.ts
import { generateToken, hashToken, pairingCode } from "./auth";

/**
 * One-time codes that link a home container to this relay.
 *
 * An administrator makes a code for a location; the container trades it for
 * that location's relay token. Only a hash is stored, a code works once and for
 * an hour, and its hash is computed apart from a pairing code's, so neither kind
 * can stand in for the other.
 *
 * Whoever sees a code first can use it, so a home that used one is held back:
 * it connects, but bots cannot see or reach it until an administrator confirms
 * that link. `locations.pending_link` names the link being held.
 */

const PREFIX = "HOME";
export const HOME_CODE_MS = 60 * 60 * 1000;
export const HOME_CODE_LIMITS = { ip: 10, global: 100 };
const LIMIT_WINDOW_MS = 60 * 1000;
// How long the outcome of a code can be asked for after it ends.
const KEEP_MS = 24 * 60 * 60 * 1000;

export interface HomeLocation {
  location_id: string;
  location_name: string;
  token: string;
  replaced: boolean;
}

/** What became of a code. `location_id` is the home that used it. */
export interface HomeCodeStatus {
  state: "open" | "used" | "void" | "expired";
  location_id: string | null;
}

/** The code as people may type it, reduced to what was issued; null when it cannot be one. */
function normalize(code: unknown): string | null {
  if (typeof code !== "string" || code.length > 64) return null;
  const plain = code.replace(/[\s-]/g, "").toUpperCase();
  return /^HOME[A-Z2-7]{16}$/.test(plain) ? plain : null;
}

/** As strong as the tokens this relay makes: 32 random bytes, URL-safe. */
function isToken(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_-]{43}$/.test(value);
}

export class HomeCodes {
  private readonly sql: SqlStorage;

  constructor(private readonly storage: DurableObjectStorage) {
    this.sql = storage.sql;
  }

  initialize(): void {
    // location_id is the home the code replaces, then the home that used it.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS home_links (
      id TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE, location_name TEXT NOT NULL, location_id TEXT,
      replaces INTEGER NOT NULL, state TEXT NOT NULL, expires_at INTEGER NOT NULL)`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS home_code_limits (
      bucket TEXT PRIMARY KEY, hits INTEGER NOT NULL, expires_at INTEGER NOT NULL)`);
  }

  /**
   * Make a code for a location, voiding an earlier unused one for the same home.
   * ``locationId`` binds it to a location that exists and whose token it replaces.
   */
  async create(locationName: string, locationId: string | null): Promise<{ id: string; code: string; expires_at: number }> {
    const id = crypto.randomUUID();
    const code = `${PREFIX}-${pairingCode()}`;
    const hash = await hashToken(normalize(code)!);
    const expires_at = Date.now() + HOME_CODE_MS;
    this.storage.transactionSync(() => {
      this.sql.exec(`DELETE FROM home_links WHERE expires_at<=?
        AND id NOT IN (SELECT pending_link FROM locations WHERE pending_link IS NOT NULL)`, Date.now() - KEEP_MS);
      this.void(locationName, locationId);
      this.sql.exec("INSERT INTO home_links VALUES (?,?,?,?,?,'open',?)",
        id, hash, locationName, locationId, Number(locationId !== null), expires_at);
    });
    return { id, code, expires_at };
  }

  /** What became of a code, by its id. The id is not secret and cannot be used in its place. */
  status(id: string): HomeCodeStatus | null {
    const row = this.sql.exec("SELECT state, location_id, expires_at FROM home_links WHERE id=?", id).toArray()[0];
    if (!row) return null;
    const state = row.state === "open" && Number(row.expires_at) <= Date.now() ? "expired" : row.state;
    return {
      state: state as HomeCodeStatus["state"],
      location_id: state === "used" ? String(row.location_id) : null,
    };
  }

  /**
   * Void the unused code for a home, by its name and its id. Call this whenever a
   * location is made, renamed, removed or given a new token: a code is good only
   * for the home as it was when the code was made.
   */
  void(locationName: string, locationId: string | null): void {
    this.sql.exec(
      "UPDATE home_links SET state='void' WHERE state='open' AND (location_name=? OR location_id=?)", locationName, locationId,
    );
  }

  /** Let bots reach the home that used this link. False when that home has been changed since. */
  confirm(id: string): boolean {
    return this.sql.exec("UPDATE locations SET pending_link=NULL WHERE pending_link=? RETURNING location_id", id)
      .toArray().length > 0;
  }

  /**
   * Refuse a link. An unused code stops working. A home that used it, and is still
   * held for it, loses its token and what it said it offers; one the code added is
   * removed. Returns that home, null when there was none to cut off, or "changed" when
   * the home that used it is no longer held for it.
   */
  async reject(id: string): Promise<{ location_id: string; remove: boolean } | "changed" | null> {
    const dead = await hashToken(generateToken());
    return this.storage.transactionSync(() => {
      this.sql.exec("UPDATE home_links SET state='void' WHERE id=? AND state='open'", id);
      const held = this.sql.exec("SELECT location_id FROM locations WHERE pending_link=?", id).toArray()[0];
      const link = this.sql.exec("SELECT replaces, state FROM home_links WHERE id=?", id).toArray()[0];
      if (!held) return link?.state === "used" ? "changed" : null;
      const location_id = String(held.location_id);
      if (link && !link.replaces) return { location_id, remove: true };
      this.sql.exec("DELETE FROM location_tools WHERE location_id=?", location_id);
      this.sql.exec("UPDATE locations SET relay_token_hash=?, pending_link=NULL, servers=NULL WHERE location_id=?", dead, location_id);
      return { location_id, remove: false };
    });
  }

  /** An administrator gave this home a new token: it is no longer the held device's. */
  release(locationId: string): void {
    const held = this.sql.exec(
      "UPDATE locations SET pending_link=NULL, servers=NULL WHERE location_id=? AND pending_link IS NOT NULL RETURNING location_id",
      locationId,
    ).toArray().length > 0;
    if (held) this.sql.exec("DELETE FROM location_tools WHERE location_id=?", locationId);
  }

  /** Count one attempt; false once this address, or everyone together, has made too many. */
  admit(address: string): boolean {
    const now = Date.now();
    this.sql.exec("DELETE FROM home_code_limits WHERE expires_at<=?", now);
    const spent = this.sql.exec(
      "SELECT 1 FROM home_code_limits WHERE bucket='global' AND hits>=?", HOME_CODE_LIMITS.global,
    ).toArray().length > 0;
    // Refuse before keeping anything about a new address, so the table stays small.
    if (spent) return false;
    const count = (bucket: string) => Number(this.sql.exec(`INSERT INTO home_code_limits VALUES (?,1,?)
      ON CONFLICT(bucket) DO UPDATE SET hits=hits+1 RETURNING hits`, bucket, now + LIMIT_WINDOW_MS).one().hits);
    // An address over its own limit does not use up everyone's.
    if (count("ip:" + address) > HOME_CODE_LIMITS.ip) return false;
    count("global");
    return true;
  }

  /**
   * Trade a code for its location's token. Null for every code that does not
   * work, whatever the reason. Using the code and saving the token are one step.
   *
   * A device can bring its own token. Asking again with the same code and token
   * then gets the same answer, so a lost answer costs nothing.
   */
  async redeem(given: unknown, own?: unknown): Promise<HomeLocation | null> {
    const plain = normalize(given);
    if (plain === null || (own !== undefined && !isToken(own))) return null;
    const hash = await hashToken(plain);
    const token = own === undefined ? generateToken() : own as string;
    const tokenHash = await hashToken(token);
    return this.storage.transactionSync(() => {
      const now = Date.now();
      const same = own === undefined ? undefined : this.sql.exec(
        `SELECT l.location_id, l.location_name FROM home_links h JOIN locations l ON l.pending_link = h.id
         WHERE h.hash=? AND h.state='used' AND l.relay_token_hash=?`, hash, tokenHash,
      ).toArray()[0];
      if (same) {
        return { location_id: String(same.location_id), location_name: String(same.location_name), token, replaced: false };
      }
      // A token leads to one home: a device cannot bring one that another home already has.
      if (this.sql.exec("SELECT 1 FROM locations WHERE relay_token_hash=?", tokenHash).toArray().length > 0) return null;
      const link = this.sql.exec(
        "UPDATE home_links SET state='void' WHERE hash=? AND state='open' AND expires_at>? RETURNING *", hash, now,
      ).toArray()[0];
      if (!link) return null;
      const name = String(link.location_name);
      // Someone may have added a location with this name since: never take over a home the code was not made for.
      const row = link.location_id !== null
        ? this.sql.exec(
          "UPDATE locations SET relay_token_hash=?, pending_link=? WHERE location_id=? RETURNING location_id, location_name",
          tokenHash, link.id, link.location_id,
        ).toArray()[0]
        : this.sql.exec(
          `INSERT INTO locations (location_id, location_name, relay_token_hash, created_at, last_seen, pending_link)
           VALUES (?,?,?,?,?,?) ON CONFLICT(location_name) DO NOTHING RETURNING location_id, location_name`,
          crypto.randomUUID(), name, tokenHash, now, now, link.id,
        ).toArray()[0];
      if (!row) return null;
      const location_id = String(row.location_id);
      this.sql.exec("UPDATE home_links SET state='used', location_id=? WHERE id=?", location_id, link.id);
      return { location_id, location_name: String(row.location_name), token, replaced: link.location_id !== null };
    });
  }
}
