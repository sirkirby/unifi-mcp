// src/home-connections.ts
import type { AgentTokens } from "./agent-tokens";
import { requestedLevel } from "./access";
import type { OAuthState } from "./oauth-state";
import type { AccessLevel } from "./types";
import { MAX_AGENT_TOKEN_NAME_LENGTH } from "./types";

/**
 * What a home may see and do about the bots and keys that reach it, for its owner on its control page.
 *
 * The only home of a relay has a say in every connection. With more homes, each has a say only in the connections that
 * reach it alone, and is shown the ones it shares with others. What a home makes reaches only that home. The relay
 * itself, its homes and its own keys stay with the admin API.
 */

/** A connection as a home sees it. */
interface Connection {
  id: string;
  kind: "bot" | "key";
  name: string | null;
  /** Who the bot says it is by the address it signed in with, which it cannot make up. */
  publisher: string | null;
  level: AccessLevel;
  added: number;
  used: number | null;
  /** Whether this home may change or end it: another home may count on it too. */
  yours: boolean;
}

const FIELDS: Record<string, readonly string[]> = {
  list: [],
  level: ["id", "level"],
  rename: ["id", "name"],
  end: ["id"],
  add: ["name", "level"],
  added: ["id"],
  stop: ["id"],
  stop_all: [],
};

const refuse = (status: number, error: string) => Response.json({ error }, { status });
const malformed = () => refuse(400, "bad_request");
/** Not 404: that is what a relay from before this says to every question. */
const gone = () => refuse(410, "gone");

export class HomeConnections {
  constructor(
    private readonly sql: SqlStorage,
    private readonly bots: OAuthState,
    private readonly keys: AgentTokens,
    private readonly masterKey: boolean,
  ) {}

  /**
   * *homeOf* finds the home a token belongs to. That is asked after every wait, right before anything is done or told,
   * so a token that was replaced meanwhile does nothing and learns nothing.
   */
  async answer(tokenHash: string, homeOf: (hash: string) => { location_id: string; waiting: boolean } | null,
    asked: unknown): Promise<Response> {
    if (!asked || typeof asked !== "object" || Array.isArray(asked)) return malformed();
    const { do: what, ...given } = asked as Record<string, unknown>;
    const fields = typeof what === "string" && Object.hasOwn(FIELDS, what) ? FIELDS[what] : null;
    if (!fields || Object.keys(given).length !== fields.length || !fields.every((field) => typeof given[field] === "string")) {
      return malformed();
    }
    const { id = "", name = "", level: named } = given as Record<string, string | undefined>;
    if (fields.includes("name") && (!name.trim() || name.length > MAX_AGENT_TOKEN_NAME_LENGTH || /\p{C}/u.test(name))) return malformed();
    const wanted = requestedLevel({ level: named });
    if ("error" in wanted) return malformed();
    const code = what === "add" ? await this.bots.newCode() : null;

    // Nothing waits from here to what is done.
    const at = homeOf(tokenHash);
    if (!at) return refuse(401, "unknown_home");
    if (at.waiting) return refuse(409, "not_confirmed");
    const here = at.location_id;
    if (what === "list") {
      return Response.json({ ...this.bots.address(), master_key: this.masterKey, connections: this.connections(here) });
    }
    if (code) {
      const made = this.bots.openPairing(code, name.trim(), wanted.level!, [here], tokenHash);
      return made ? Response.json({ ...this.bots.address(), id: made.pairing_id, code: made.code, expires_at: made.expires_at })
        : refuse(409, "sign_in_off");
    }
    if (what === "added" || what === "stop") {
      if (this.bots.madeFor(id)?.join() !== here) return gone();
      if (what === "stop") this.bots.endPairing(id);
      return this.bots.pairing(id);
    }
    if (what === "stop_all") {
      this.bots.endMadeBy(tokenHash);
      return Response.json({});
    }
    const connection = this.connections(here).find((one) => one.id === id);
    if (!connection) return gone();
    if (!connection.yours) return refuse(403, "shared");
    if (what === "end") {
      if (connection.kind === "key") this.keys.remove(id);
      else await this.bots.end(id);
    } else if (connection.kind === "key") {
      return malformed();
    } else if (what === "rename") {
      this.bots.rename(id, name.trim());
    } else {
      this.bots.setLevel(id, wanted.level!);
    }
    if (homeOf(tokenHash)?.location_id !== here) return refuse(401, "unknown_home");
    return Response.json({ connections: this.connections(here) });
  }

  private connections(here: string): Connection[] {
    const others = new Set(this.sql.exec(`SELECT location_id FROM locations WHERE location_id != ?`, here).toArray()
      .map((row) => String(row.location_id)));
    // One that names a home which is gone keeps that name, and it reaches nothing more by it.
    const reachesHere = (homes: string[] | null) => !homes || homes.includes(here);
    const reachesOthers = (homes: string[] | null) => (homes ? homes.some((one) => others.has(one)) : others.size > 0);
    const seen = <T extends { locations: string[] | null }>(all: T[]) =>
      all.filter(({ locations }) => reachesHere(locations) || !others.size).map((one) => ({ ...one, yours: !reachesOthers(one.locations) }));
    return [
      ...seen(this.bots.active()).map((bot) => ({
        id: bot.key, kind: "bot" as const, name: bot.name, publisher: publisherOf(bot.client_id), level: bot.level,
        added: bot.created_at, used: bot.last_used_at, yours: bot.yours,
      })),
      ...seen(this.keys.list()).map((key) => ({
        id: key.token_id, kind: "key" as const, name: key.name, publisher: null, level: key.level,
        added: key.created_at, used: null, yours: key.yours,
      })),
    ];
  }
}

/** A client that publishes who it is has that address as its id, and the relay read it there when it signed in. */
function publisherOf(clientId: string): string | null {
  const url = URL.canParse(clientId) ? new URL(clientId) : null;
  return url?.protocol === "https:" ? url.hostname : null;
}
