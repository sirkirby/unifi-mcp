import prompts from "prompts";

/** The person pressed Ctrl-C or Escape. */
export class Stopped extends Error {}

export async function ask(question) {
  const answer = await prompts({ name: "value", ...question }, { onCancel: () => { throw new Stopped(); } });
  return answer.value;
}

export const confirm = (message, initial = true) => ask({ type: "confirm", message, initial });
