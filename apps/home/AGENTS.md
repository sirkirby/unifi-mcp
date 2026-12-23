# Home Container

The root [AGENTS.md](../../AGENTS.md) applies here too.

## Where things belong

- `setup.py`: the order of the questions, and which apps and consoles there are. No requests, no settings names.
- `api_keys.py`: the questions about one app's API key on one console.
- `answers.py`: the record of what was answered. `read` makes it from saved settings and `write` makes settings from it.
- `terminal.py`: how questions look. Tests answer through the same class.
- `console.py` and `relay_link.py`: every request setup sends. They ask nothing and save nothing.
- `settings.py`: the saved file, checked strictly. `supervisor.py`: running the servers from it.

## Rules

- A question MUST only change the answers. Never take a saved value out to put it back later, and never build settings while asking.
- Mark what is not wanted as not used; do not delete it. Answering again MUST start from the answers before.
- Compare the result with what was saved, and show anything saved that will be removed before the person agrees.
- Use the home code, and write `home.json`, only after the person agreed. Stopping earlier MUST change nothing.
- A kept value and a new one MUST take the same path. Do not add a flag to skip a check for one of them.
- Send a password or key only over a connection with a certificate the person agreed to. Pass that certificate in; do not look one up where it is used.
- Setup MUST always offer a way on or back from a question. Ctrl-C is not one.
- When a review finds a way to lose or leak something, extend the test that tries random answers, not only a test for that way.
