# Home Container

The root [AGENTS.md](../../AGENTS.md) applies here too.

## Where things belong

- `page/`: how a person sets up and manages the home. It is always there, and every feature for people goes there first. `access.py` is how it is opened, `door.py` who gets in at home, `sessions.py` who is signed in, `asks.py` what can be asked however it arrives, `operations.py` what a signed-in person can do, `server.py` HTTP, `away.py` the connection to the relay and who gets in over it, with `devices.py` and `passkeys.py`, `terminal.py` the `page` command for someone who is locked out, `files/` what the browser gets.
- `linking.py`: using a home code and saving everything with it in one step.
- `api_keys.py`: what an API key adds to each app, where to make one, and what it must allow.
- `answers.py`: the record of what was chosen, and all that turns it into settings or back: `read`, `write`, a console added with what was saved for it, and what was removed.
- `apps.py`: what each app is, and examples of what bots can do in it at each level. `logins.py`: counts refused sign-ins in one file, so a restart does not forget them.
- `terminal.py`: how the questions of the `page` command look. Tests answer through the same class.
- `console.py`, `relay_link.py` and `connections.py`: every request to a console or the relay. They ask the person nothing and save nothing. `connections.py` is about the bots that reach this home: the relay keeps those and decides what this home has a say in, and nothing about them is saved here.
- `settings.py`: the saved file, checked strictly. `supervisor.py`: running the servers from it.

## Rules

- There is one way to set up and manage a home: the page. The terminal only helps someone open it. `setup` stays as a name for `page`, because older instructions name it.
- Use the home code only after everything else is saved or ready to save. The code cuts off the device it replaces, so nothing may fail after it.
- Send a password or key only over a connection with a certificate the person agreed to. Pass that certificate in; do not look one up where it is used.
- Save through `settings.saving`, naming the settings the change started from. Never ask the person anything while holding it.
- When a review finds a way to lose or leak something, extend the test that tries random answers, not only a test for that way.

## The Control Page

- Only `linking.py` reads or changes `link.json`, and only while it holds the settings. A code that may have been sent keeps its token until a later code works or the relay refuses it.
- What someone who is not signed in can cause goes in the log through `Sparingly`, a crash included.
- A home that is not finished is saved as it is, without a relay, and the same operations go on from there. Do not build a second way to add a console or choose a level for setting up.
- Only a device that holds no login and no relay token may be taken by whoever opens it first. With either, readable or not, the first password is chosen in the terminal.
- An operation MUST NOT know how a request arrived. Host, Origin and size belong in `server.py`, sessions in `sessions.py`, and what an outcome is called and its status in `asks.py`.
- A password or key goes in and never comes out: not in an answer, an error, the log or a `repr`. An unexpected error is logged by its type alone.
- A saved key MUST NOT follow a console whose address or certificate changed, because a console says itself which one it is.
- `files/` is served as it is, under a policy that allows nothing inline and nothing from elsewhere. Put text on the screen with `textContent` or `append`, never as markup.
- An answer that arrives late MUST NOT act on whatever is on the screen by then. A dialog's `act` returns what comes next, and `ask` runs that only while the same question is open. Save what the dialog showed, not what the page holds when the button is pressed.
- Anyone on the network can reach the sign-in screen. Whatever someone who is not signed in can make the page hold, wait for or log MUST have a limit.
- The page can be opened through the relay too, once its owner turns that on, and then it can do the same as at home, except choose a password. What lets someone in from away (questions, codes, sessions) MUST NOT work at home, or the other way round. It may go on in the next connection only when the relay says that nobody was connected as this home in between, for the same relay, token and switching-on, and within `KEPT_FOR`. Anything that leaves this open, such as an older relay, a lost greeting or being replaced, MUST end it. The relay's turn is for the relay only: never log it or show it.
- The relay serves a copy of `page/files/` (`make worker-page`), which can be newer or older than the home. Keep the operations a released page uses. When a part of the page needs something new from a home, have that part say that the home needs an update, so the rest still works. Raise `API` in both `away.py` and `page.js` only when nothing works without it: that shuts every older home out.
- `files/bots.js` holds the steps for each bot. `make worker-page` copies it into the relay's command, which shows the same ones.
- Never send `Strict-Transport-Security`: browsers then refuse the certificate the container signs itself, with no way past it.

## Code Review Rules

- Flag any way for an unauthenticated or remote user to gain access they should not have.
- Flag any password or key that is returned or logged, and any saved key sent to a console whose address or certificate changed.
- Flag changes that remove or break an operation a released control page uses. The relay may serve a different version of the page from the one in the home container.
