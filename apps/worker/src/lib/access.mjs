// What a connection may do, narrowest first, in the words the person reads.
const ACCESS = {
  look: { choice: "Only look", list: "only looks", scope: "look (read-only)" },
  change: { choice: "Look and make ordinary changes", list: "makes ordinary changes", scope: "change (ordinary changes)" },
  disrupt: {
    choice: "Everything your home device allows, including what can disrupt or delete",
    list: "does everything your home device allows", scope: "disrupt (everything your home device allows)",
  },
};

export const LEVELS = Object.keys(ACCESS);

export const isLevel = (value) => LEVELS.includes(value);

/** What the relay says a connection may do. A relay from before there were three levels says only read_only. */
export const levelOf = ({ level, read_only }) => (isLevel(level) ? level : read_only ? "look" : "disrupt");

/** For lists: short in `connect`, with the level's own name in `oauth grants`. */
export const accessInList = (row) => ACCESS[levelOf(row)].list;
export const scopeOf = (row) => ACCESS[levelOf(row)].scope;

/** The question what *name* may do, with what it may do now chosen already. */
export const accessQuestion = (name, level) => ({
  type: "select", message: `What may ${name} do?`, initial: LEVELS.indexOf(level),
  choices: LEVELS.map((value) => ({ title: ACCESS[value].choice, value })),
});
