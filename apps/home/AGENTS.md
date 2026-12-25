# Home Container

The root [AGENTS.md](../../AGENTS.md) applies here too.

## Where things belong

- `page/`: how a person sets up and manages the home. It is always there, and every feature for people goes there first. `access.py` is how it is opened, `door.py` who gets in, `operations.py` what they can do, `server.py` HTTP, `terminal.py` the `page` command for someone who is locked out, `files/` what the browser gets.
- `linking.py`: using a home code and saving everything with it in one step, for setup and the page together.
- `setup.py`: the same setup as questions in a terminal: the order of the questions, and which apps and consoles there are. No requests, no settings names.
- `api_keys.py`: the questions about one app's API key on one console.
- `answers.py`: the record of what was answered, and all that turns it into settings or back: `read`, `write`, a console added with what was saved for it, and what would be removed.
- `apps.py`: what each app is, and examples of what bots can do in it at each level. `logins.py`: counts refused sign-ins in one file, for setup and the page together.
- `terminal.py`: how questions look. Tests answer through the same class.
- `console.py` and `relay_link.py`: every request setup sends. They ask nothing and save nothing.
- `settings.py`: the saved file, checked strictly. `supervisor.py`: running the servers from it.

## Rules

- A question MUST only change the answers. Never take a saved value out to put it back later, and never build settings while asking.
- Mark what is not wanted as not used; do not delete it. Answering again MUST start from the answers before.
- Compare the result with what was saved, and show every app, console and key that will be removed before the person agrees.
- Use the home code, and write `home.json`, only after the settings were checked and the person agreed. The code cuts off the running home, so nothing may fail after it. Stopping earlier MUST change nothing.
- A kept value and a new one MUST take the same path. Do not add a flag to skip a check for one of them.
- Send a password or key only over a connection with a certificate the person agreed to. Pass that certificate in; do not look one up where it is used.
- Every question MUST have an answer that goes on or back, also after a mistaken yes. Ctrl-C is not one.
- Setup and the page MUST save through `settings.saving`, naming the settings they started from. Never ask the person anything while holding it.
- Something a person can change belongs in one place that setup and the page both use. Do not write it twice.
- When a review finds a way to lose or leak something, extend the test that tries random answers, not only a test for that way.

## The Control Page

- Only `linking.py` reads or changes `link.json`, and only while it holds the settings. A code that may have been sent keeps its token until a later code works or the relay refuses it.
- What someone who is not signed in can cause goes in the log through `Sparingly`, a crash included.
- A home that is not finished is saved as it is, without a relay, and the same operations go on from there. Do not build a second way to add a console or choose a level for setting up.
- Only a device that holds no login and no relay token may be taken by whoever opens it first. With either, readable or not, the first password needs the code from the log.
- An operation MUST NOT know how a request arrived. Host, Origin, sessions and status codes belong in `server.py` and `door.py`.
- A password or key goes in and never comes out: not in an answer, an error, the log or a `repr`. An unexpected error is logged by its type alone.
- A saved key MUST NOT follow a console whose address or certificate changed, because a console says itself which one it is.
- `files/` is served as it is, under a policy that allows nothing inline and nothing from elsewhere. Put text on the screen with `textContent` or `append`, never as markup.
- An answer that arrives late MUST NOT act on whatever is on the screen by then. A dialog's `act` returns what comes next, and `ask` runs that only while the same question is open. Save what the dialog showed, not what the page holds when the button is pressed.
- Anyone on the network can reach the sign-in screen. Whatever someone who is not signed in can make the page hold, wait for or log MUST have a limit.
- Never send `Strict-Transport-Security`: browsers then refuse the certificate the container signs itself, with no way past it.
