// How to add a custom connector to each bot. These are steps that have been
// followed to a working connection; keep them to what the person sees.
// The page and `unifi-mcp-worker connect` both show them. The command has a copy: make worker-page
// A step is what to do, or that and something to copy.
export const BOTS = [
  {
    id: "grok",
    title: "Grok Bot",
    steps: (url) => [
      "In the Grok Bot desktop app, open Connect apps in the sidebar, then Add a custom connector.",
      "Name it UniFi and set Type to Remote HTTPS.",
      ["Paste this as the Server URL:", url],
      "Leave the headers, client ID and secret empty, then choose Add plugin.",
    ],
  },
  {
    id: "claude",
    title: "Claude (Claude Duet uses the same connector)",
    steps: (url) => [
      "In Claude, open Connectors, then + Add, then Add custom connector.",
      ["Name it UniFi and paste this address:", url],
      "Add it, then choose Connect.",
    ],
  },
  {
    id: "chatgpt",
    title: "ChatGPT",
    steps: (url) => [
      "In ChatGPT, open Plugins, then Add, then Add custom MCP server.",
      ["Name it UniFi and paste this under Connection:", url],
      "Accept the warning, choose Create as a plugin, then Continue.",
    ],
  },
  {
    id: "muse",
    title: "Muse",
    // It has no form for this: it does what it is told in a chat. Left to itself it writes a program that cannot finish
    // signing in, and calls the relay under a name that Cloudflare turns away before the relay sees it.
    steps: (url) => [
      ["In Muse, start a new chat and send this:", "Use your built-in Custom Connector feature to add a connector called UniFi. "
        + "Don't write your own client to sign in, and don't use curl or your cloud computer for it. "
        + `The server is ${url} over remote Streamable HTTP, with OAuth 2.1, PKCE and dynamic client registration. `
        + "Leave the client ID and secret empty. Send the header User-Agent: Muse-UniFi-Connector/1.0 with every request, "
        + "because Cloudflare blocks the default Python one. Start the secure sign-in flow so I can approve it in my browser. "
        + "I enter the pairing code there, so don't ask me for it."],
      "When Muse offers to connect, choose that.",
    ],
  },
  {
    id: "other",
    title: "Another bot or app",
    steps: (url) => [
      "Add a custom or remote MCP server. It must support signing in with OAuth.",
      ["Paste this address:", url],
      "Leave any client ID, secret, token or header empty.",
    ],
  },
];
