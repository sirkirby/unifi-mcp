"""Everything on one machine shares a console's sign-ins, and waits its turn instead of being refused."""

import asyncio
import subprocess
import sys

import pytest
from unifi_core import sign_ins
from unifi_core.exceptions import UniFiAuthError, UniFiRateLimitError
from unifi_core.sign_ins import SignInLimitReached, SignIns
from unifi_core.tls import CertificateVerificationError

HOST, PORT = "console.test", 443


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def shared(tmp_path, clock, monkeypatch):
    record = SignIns(tmp_path / "sign-ins.db", clock=clock)
    monkeypatch.setattr(sign_ins, "_sign_ins", record)
    return record


@pytest.fixture
def slept(clock, monkeypatch):
    """Waiting moves the clock instead of taking time."""
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(sign_ins.asyncio, "sleep", sleep)
    return waits


def test_servers_take_four_a_minute_and_leave_one_for_a_person(shared, clock):
    for _ in range(4):
        assert shared.wait("a", take=True) == 0
        clock.now += 10

    assert shared.wait("a", take=True) == pytest.approx(22)
    assert shared.wait("b", take=True) == 0
    assert shared.wait("a", take=True, keep_free=0) == 0
    assert shared.wait("a", take=True, keep_free=0) == pytest.approx(22)
    clock.now += 22
    assert shared.wait("a", take=True, keep_free=0) == 0


def test_looking_uses_no_turn(shared):
    for _ in range(20):
        assert shared.wait("a", take=False) == 0


def test_a_clock_that_was_set_back_keeps_nobody_waiting(shared, clock):
    shared.full("a")
    clock.now -= 3600
    assert shared.wait("a", take=True) == 0


def test_processes_count_together(tmp_path):
    """Eight at once: exactly four get a turn, whoever they are."""
    script = (
        "import sys; from pathlib import Path; from unifi_core import sign_ins as s;"
        "s.share_turns(Path(sys.argv[1])); print(s._sign_ins.wait('a', take=True) == 0)"
    )
    started = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path / "new" / "sign-ins.db")], stdout=subprocess.PIPE, text=True
        )
        for _ in range(8)
    ]
    assert sorted(one.communicate(timeout=60)[0].strip() for one in started) == ["False"] * 4 + ["True"] * 4


def test_without_sharing_only_a_full_console_is_remembered(clock):
    alone = SignIns(clock=clock)
    for _ in range(20):
        assert alone.wait("a", take=True) == 0
    alone.full("a")
    assert alone.wait("a", take=True) == sign_ins.WINDOW_SECONDS


def test_a_record_that_cannot_be_written_stops_nobody(tmp_path, clock):
    (tmp_path / "file").write_text("")
    for path in (tmp_path / "file" / "sign-ins.db", tmp_path):
        here = SignIns(path, clock=clock)
        here.full("a")
        assert here.wait("a", take=True) == sign_ins.WINDOW_SECONDS


def test_a_record_that_breaks_later_stops_nobody(tmp_path, clock):
    record = SignIns(tmp_path / "sign-ins.db", clock=clock)
    record._db.execute("DROP TABLE sign_ins")
    assert record.wait("a", take=True) == 0
    record.full("a")
    assert record.wait("a", take=True) == sign_ins.WINDOW_SECONDS


def test_the_record_does_not_name_the_console(tmp_path):
    sign_ins.share_turns(tmp_path / "sign-ins.db")
    assert sign_ins.seconds_until_free(HOST, PORT) == 0
    sign_ins._sign_ins.wait(sign_ins._named(HOST, PORT), take=True)
    sign_ins._sign_ins.close()
    assert HOST.encode() not in (tmp_path / "sign-ins.db").read_bytes()


async def test_a_full_console_is_not_asked_again_until_its_minute_is_over(shared, clock, slept):
    calls = []

    async def login():
        calls.append(clock.now)
        if len(calls) == 1:
            raise UniFiRateLimitError("429")
        return "in"

    async def attempt():
        return await sign_ins.sign_in(HOST, PORT, login, is_limit=lambda e: isinstance(e, UniFiRateLimitError))

    assert await sign_ins.when_free(HOST, PORT, attempt, patience=100) == "in"
    assert len(calls) == 2 and calls[1] - calls[0] >= sign_ins.WINDOW_SECONDS


async def test_a_wait_that_would_take_too_long_sends_nothing(shared, slept):
    shared.full(sign_ins._named(HOST, PORT))

    async def attempt():
        raise AssertionError("nothing may be sent")

    with pytest.raises(SignInLimitReached, match="not about the username or password") as limit:
        await sign_ins.when_free(HOST, PORT, attempt, patience=15)
    assert limit.value.seconds == 62 and slept == []


async def test_a_refused_login_is_passed_on_as_it_is(shared):
    refused = ValueError("wrong password")

    async def login():
        raise refused

    with pytest.raises(ValueError) as raised:
        await sign_ins.sign_in(HOST, PORT, login, is_limit=lambda _: False)
    assert raised.value is refused
    assert sign_ins.seconds_until_free(HOST, PORT) == 0


@pytest.mark.parametrize(
    ("failure", "used"),
    [
        (ConnectionRefusedError(), 0),
        (CertificateVerificationError("not the console it was"), 0),
        (ConnectionResetError(), 1),
        (TimeoutError(), 1),
    ],
)
async def test_only_a_login_that_reached_the_console_uses_a_turn(shared, failure, used):
    async def login():
        try:
            raise failure
        except Exception as error:
            raise RuntimeError("could not sign in") from error

    for _ in range(3):
        with pytest.raises(RuntimeError):
            await sign_ins.sign_in(HOST, PORT, login, is_limit=lambda _: False)
    ((count,),) = shared._db.execute("SELECT count(*) FROM sign_ins")
    assert count == 3 * used


async def test_a_record_that_forgets_cannot_make_a_full_console_be_asked_in_a_loop(monkeypatch, slept):
    monkeypatch.setattr(sign_ins, "seconds_until_free", lambda *_a, **_k: 0.0)
    asked = []

    async def attempt():
        asked.append(1)
        raise SignInLimitReached(62)

    async def time_passes(seconds):
        slept.append(seconds)

    monkeypatch.setattr(sign_ins.asyncio, "sleep", time_passes)
    ticks = iter(range(0, 1000, 62))
    monkeypatch.setattr(sign_ins.time, "monotonic", lambda: next(ticks))
    with pytest.raises(SignInLimitReached):
        await sign_ins.when_free(HOST, PORT, attempt, patience=130)
    assert len(asked) <= 3


async def test_a_named_server_notes_how_its_login_went(shared, slept, monkeypatch):
    async def login(error=None):
        if error:
            raise error

    async def send(error=None):
        await sign_ins.sign_in(HOST, PORT, lambda: login(error), is_limit=lambda e: isinstance(e, UniFiRateLimitError))

    await send()
    assert sign_ins.last_login("network", HOST, PORT) is None, "a server nobody named notes nothing"
    monkeypatch.setenv(sign_ins.NAME_VARIABLE, "network")
    await send()
    assert sign_ins.last_login("network", HOST, PORT) == sign_ins.WORKED
    for error, went in ((UniFiAuthError("no"), sign_ins.REFUSED), (OSError("gone"), sign_ins.FAILED)):
        with pytest.raises(type(error)):
            await send(error)
        assert sign_ins.last_login("network", HOST, PORT) == went
    with pytest.raises(SignInLimitReached):
        await sign_ins.when_free(HOST, PORT, lambda: send(UniFiRateLimitError("429")), patience=0)
    assert sign_ins.last_login("network", HOST, PORT) == sign_ins.WAITING
    assert sign_ins.last_login("protect", HOST, PORT) is None
    sign_ins.forget_logins("network")
    assert sign_ins.last_login("network", HOST, PORT) is None


async def test_the_record_can_be_named(tmp_path, monkeypatch):
    monkeypatch.setenv(sign_ins.RECORD_VARIABLE, str(tmp_path / "named.db"))
    sign_ins.share_turns()
    assert (tmp_path / "named.db").exists()


async def test_a_request_can_limit_every_wait_inside_it(shared, slept):
    shared.full(sign_ins._named(HOST, PORT))

    async def attempt():
        raise AssertionError("nothing may be sent")

    with sign_ins.waiting_at_most(15), pytest.raises(SignInLimitReached):
        # Also in a task it starts, as connections do.
        await asyncio.create_task(sign_ins.when_free(HOST, PORT, attempt, patience=130))
    assert slept == []


async def test_stopping_ends_a_wait(shared):
    shared.full(sign_ins._named(HOST, PORT))
    waiting = asyncio.create_task(sign_ins.when_free(HOST, PORT, None, patience=1000))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
