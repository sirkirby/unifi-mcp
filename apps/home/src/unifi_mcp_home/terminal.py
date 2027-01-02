"""How the ``page`` command talks to the person."""

from __future__ import annotations

import getpass


class Terminal:
    """Questions on a real terminal. Tests answer through the same methods."""

    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def ask(self, question: str, default: str = "") -> str:
        return input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default

    def secret(self, question: str) -> str:
        return getpass.getpass(f"{question} (not shown): ")

    def yes(self, question: str, default: bool) -> bool:
        while True:
            answer = self.ask(f"{question} (y/n)", "y" if default else "n").lower()
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"
            self.say("Please answer y or n.")

    def choose(self, question: str, options: dict[str, str], current: str) -> str:
        """One of *options*, by its number in the list."""
        names = list(options)
        for number, name in enumerate(names, 1):
            self.say(f"  {number}. {options[name]}")
        while True:
            answer = self.ask(f"{question} (1-{len(names)})", str(names.index(current) + 1))
            if answer in map(str, range(1, len(names) + 1)):
                return names[int(answer) - 1]
            self.say(f"Please answer with a number from 1 to {len(names)}.")


def two_lines(fingerprint: str) -> str:
    """A certificate's fingerprint, to follow ``  Certificate:  ``."""
    return f"{fingerprint[:32]}\n                {fingerprint[32:]}"
