// How to add a custom connector to each bot. These are steps that have been
// followed to a working connection; keep them to what the person sees.
// The page and `unifi-mcp-worker connect` both show them. The command has a copy: make worker-page
export const BOTS = [
  {
    id: "grok",
    title: "Grok Bot",
    steps: (url) => [
      "In the Grok Bot desktop app, open Connect apps in the sidebar, then Add a custom connector.",
      "Name it UniFi and set Type to Remote HTTPS.",
      `Paste this as the Server URL:  ${url}`,
      "Leave the headers, client ID and secret empty, then choose Add plugin.",
    ],
  },
  {
    id: "claude",
    title: "Claude (Claude Duet uses the same connector)",
    steps: (url) => [
      "In Claude, open Connectors, then + Add, then Add custom connector.",
      `Name it UniFi and paste this address:  ${url}`,
      "Add it, then choose Connect.",
    ],
  },
  {
    id: "chatgpt",
    title: "ChatGPT",
    steps: (url) => [
      "In ChatGPT, open Plugins, then Add, then Add custom MCP server.",
      `Name it UniFi and paste this under Connection:  ${url}`,
      "Accept the warning, choose Create as a plugin, then Continue.",
    ],
  },
  {
    id: "other",
    title: "Another bot or app",
    steps: (url) => [
      "Add a custom or remote MCP server. It must support signing in with OAuth.",
      `Paste this address:  ${url}`,
      "Leave any client ID, secret, token or header empty.",
    ],
  },
];
