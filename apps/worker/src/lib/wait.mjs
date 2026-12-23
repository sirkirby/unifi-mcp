export const POLL_MS = Number(process.env.UNIFI_MCP_WORKER_POLL_MS) || 3000;
export const WAIT_MS = Number(process.env.UNIFI_MCP_WORKER_WAIT_MS) || 60 * 60 * 1000;
export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
