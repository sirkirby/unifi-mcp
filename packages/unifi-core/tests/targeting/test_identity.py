"""Reading a console's identity before login, and failing closed when it differs."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ssl

import pytest
from aiohttp import web
from unifi_core.targeting import (
    ConsoleIdentity,
    ConsoleIdentityMismatch,
    ConsoleIdentityUnavailable,
    ConsoleProfile,
    identity_from_status,
    identity_from_system,
    read_console_identity,
    verify_console_identity,
)
from unifi_core.tls import CertificateVerificationError

MAC = "02:00:00:aa:bb:cc"


class TestParsers:
    def test_system_body(self):
        assert identity_from_system({"mac": "02-00-00-AA-BB-CC", "name": "x"}) == ConsoleIdentity(kind="mac", value=MAC)

    @pytest.mark.parametrize("body", [None, [], {}, {"mac": 1}, {"mac": "nope"}])
    def test_system_body_without_identity(self, body):
        assert identity_from_system(body) is None

    def test_status_body(self):
        body = {"meta": {"rc": "ok", "up": True, "uuid": "ABC-123"}}
        assert identity_from_status(body) == ConsoleIdentity(kind="controller", value="abc-123")

    @pytest.mark.parametrize("body", [None, {}, {"meta": None}, {"meta": {"uuid": ""}}, {"meta": {"uuid": 3}}])
    def test_status_body_without_identity(self, body):
        assert identity_from_status(body) is None


@pytest.fixture(scope="module")
def self_signed(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "unifi.test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    directory = tmp_path_factory.mktemp("identity-tls")
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    fingerprint = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return cert_path, key_path, fingerprint


@pytest.fixture
async def console_server(self_signed):
    """Start a loopback HTTPS console answering the given routes; yields its port."""
    runners = []

    async def start(routes: dict[str, web.Response | dict]) -> int:
        cert_path, key_path, _ = self_signed
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(cert_path, key_path)
        seen_headers = []

        app = web.Application()
        for path, answer in routes.items():

            async def handler(request, answer=answer):
                seen_headers.append(dict(request.headers))
                if callable(answer):
                    return await answer(request)
                if isinstance(answer, web.Response):
                    return answer
                return web.json_response(answer)

            app.router.add_get(path, handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=context)
        await site.start()
        runners.append(runner)
        start.seen_headers = seen_headers
        return site._server.sockets[0].getsockname()[1]

    yield start
    for runner in runners:
        await runner.cleanup()


class TestReadConsoleIdentity:
    async def test_unifi_os_console(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC.upper(), "name": "console"}})
        assert await read_console_identity("127.0.0.1", port) == ConsoleIdentity(kind="mac", value=MAC)

    async def test_self_hosted_application_falls_back_to_status(self, console_server):
        port = await console_server({"/status": {"meta": {"rc": "ok", "uuid": "abc-123"}}})
        assert await read_console_identity("127.0.0.1", port) == ConsoleIdentity(kind="controller", value="abc-123")

    async def test_sends_no_credentials(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC}})
        await read_console_identity("127.0.0.1", port)
        for headers in console_server.seen_headers:
            assert "Authorization" not in headers and "Cookie" not in headers and "X-API-KEY" not in headers

    async def test_cookie_from_the_first_answer_is_not_sent_on(self, console_server):
        # A name, not an IP: aiohttp's default jar would keep a cookie for a name.
        async def system(request):
            response = web.json_response({"name": "console"})
            response.set_cookie("TOKEN", "issued-by-console")
            return response

        port = await console_server({"/api/system": system, "/status": {"meta": {"uuid": "abc-123"}}})
        assert await read_console_identity("localhost", port) == ConsoleIdentity(kind="controller", value="abc-123")
        assert len(console_server.seen_headers) == 2
        assert all("Cookie" not in headers for headers in console_server.seen_headers)

    async def test_neither_endpoint_reports_one(self, console_server):
        port = await console_server({"/api/system": {"name": "no mac"}, "/status": web.Response(status=404)})
        with pytest.raises(ConsoleIdentityUnavailable):
            await read_console_identity("127.0.0.1", port)

    async def test_redirect_is_not_followed(self, console_server):
        port = await console_server(
            {"/api/system": web.Response(status=302, headers={"Location": "/elsewhere"}), "/elsewhere": {"mac": MAC}}
        )
        with pytest.raises(ConsoleIdentityUnavailable):
            await read_console_identity("127.0.0.1", port)

    async def test_system_without_mac_falls_back_to_status(self, console_server):
        port = await console_server({"/api/system": {"name": "no mac"}, "/status": {"meta": {"uuid": "abc-123"}}})
        assert (await read_console_identity("127.0.0.1", port)).kind == "controller"

    async def test_body_split_across_chunks_is_read_whole(self, console_server):
        async def split(request):
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b'{"mac":"02:00:')
            await asyncio.sleep(0.05)
            await response.write(b'00:aa:bb:cc"}')
            await response.write_eof()
            return response

        port = await console_server({"/api/system": split})
        assert (await read_console_identity("127.0.0.1", port)).value == MAC

    async def test_valid_json_padded_past_the_limit_is_refused(self, console_server):
        async def padded(request):
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b'{"mac":"02:00:00:aa:bb:cc"}')
            await asyncio.sleep(0.05)
            for _ in range(10):
                await response.write(b" " * (64 * 1024))
            await response.write_eof()
            return response

        port = await console_server({"/api/system": padded})
        with pytest.raises(ConsoleIdentityUnavailable):
            await read_console_identity("127.0.0.1", port)

    async def test_oversized_body_is_ignored(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC, "pad": "x" * (300 * 1024)}})
        with pytest.raises(ConsoleIdentityUnavailable):
            await read_console_identity("127.0.0.1", port)

    async def test_unreachable_console_carries_no_address(self, unused_tcp_port):
        with pytest.raises(ConsoleIdentityUnavailable) as error:
            await read_console_identity("127.0.0.1", unused_tcp_port, timeout=2)
        assert "127.0.0.1" not in str(error.value)
        assert error.value.__cause__ is None and error.value.__context__ is None

    async def test_self_signed_certificate_without_a_pin_is_a_certificate_error(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC}})
        with pytest.raises(CertificateVerificationError) as error:
            await read_console_identity("127.0.0.1", port, verify_ssl=True)
        assert "127.0.0.1" not in str(error.value)
        assert error.value.__cause__ is None and error.value.__context__ is None

    async def test_slow_console_times_out_as_a_whole(self, console_server):

        async def slow(request):
            await asyncio.sleep(1.5)
            return web.json_response({"mac": MAC})

        port = await console_server({"/api/system": slow})
        with pytest.raises(ConsoleIdentityUnavailable) as error:
            await read_console_identity("127.0.0.1", port, timeout=0.5)
        assert error.value.__context__ is None

    async def test_host_with_credentials_is_refused_before_any_request(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC}})
        with pytest.raises(ValueError):
            await read_console_identity("admin:pw@127.0.0.1", port)
        assert console_server.seen_headers == []

    async def test_pin_is_checked_first(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC}})
        with pytest.raises(CertificateVerificationError) as error:
            await read_console_identity("127.0.0.1", port, verify_ssl=True, ssl_fingerprint="00" * 32)
        assert "127.0.0.1" not in str(error.value) and "00" * 32 not in str(error.value)
        assert error.value.__cause__ is None and error.value.__context__ is None

    async def test_matching_pin_reads_identity(self, console_server, self_signed):
        port = await console_server({"/api/system": {"mac": MAC}})
        identity = await read_console_identity("127.0.0.1", port, verify_ssl=True, ssl_fingerprint=self_signed[2])
        assert identity.value == MAC


class TestVerifyConsoleIdentity:
    async def test_matching_console_passes(self, console_server):
        port = await console_server({"/api/system": {"mac": MAC}})
        profile = ConsoleProfile(
            console="home", host="127.0.0.1", port=port, identity=ConsoleIdentity(kind="mac", value=MAC)
        )
        await verify_console_identity(profile)

    async def test_other_console_fails_closed_without_naming_addresses(self, console_server):
        port = await console_server({"/api/system": {"mac": "02:00:00:00:00:99"}})
        profile = ConsoleProfile(
            console="home", host="127.0.0.1", port=port, identity=ConsoleIdentity(kind="mac", value=MAC)
        )
        with pytest.raises(ConsoleIdentityMismatch) as error:
            await verify_console_identity(profile)
        text = str(error.value)
        assert "'home'" in text
        assert MAC not in text and "02:00:00:00:00:99" not in text and "127.0.0.1" not in text

    async def test_unreadable_identity_fails_closed(self, console_server):
        port = await console_server({"/api/system": {"name": "no mac"}})
        profile = ConsoleProfile(
            console="home", host="127.0.0.1", port=port, identity=ConsoleIdentity(kind="mac", value=MAC)
        )
        with pytest.raises(ConsoleIdentityUnavailable):
            await verify_console_identity(profile)

    async def test_profile_without_identity_is_not_probed(self):
        # Port 1 would fail to connect; nothing is sent at all.
        await verify_console_identity(ConsoleProfile(console="home", host="127.0.0.1", port=1))


class TestWhichFailuresAreWorthRetrying:
    async def test_unreachable_console_is_retryable(self, unused_tcp_port):
        from unifi_core.targeting import ConsoleIdentityUnreachable

        with pytest.raises(ConsoleIdentityUnreachable):
            await read_console_identity("127.0.0.1", unused_tcp_port, timeout=2)

    async def test_console_without_an_identity_is_final(self, console_server):
        from unifi_core.targeting import ConsoleIdentityUnreachable

        port = await console_server({"/api/system": {"name": "console"}})
        with pytest.raises(ConsoleIdentityUnavailable) as error:
            await read_console_identity("127.0.0.1", port)
        assert not isinstance(error.value, ConsoleIdentityUnreachable)


class TestCommandLine:
    """Setup records an identity by running this module; the output is the token alone."""

    def test_prints_the_token(self, capsys, monkeypatch):
        from unifi_core.targeting import read_identity as module

        async def fake(host, port, **kwargs):
            assert (host, port, kwargs["verify_ssl"], kwargs["ssl_fingerprint"]) == ("console.lan", 8443, True, None)
            return ConsoleIdentity(kind="mac", value="02:00:00:00:00:01")

        monkeypatch.setattr(module, "read_console_identity", fake)
        assert module.main(["--host", "console.lan", "--port", "8443", "--verify-ssl"]) == 0
        assert capsys.readouterr().out == "mac:02:00:00:00:00:01\n"

    def test_failure_names_no_address(self, capsys, monkeypatch):
        from unifi_core.targeting import read_identity as module

        async def fake(host, port, **kwargs):
            raise ConsoleIdentityUnavailable("The console did not answer in time to read its identity.")

        monkeypatch.setattr(module, "read_console_identity", fake)
        assert module.main(["--host", "198.51.100.7"]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "198.51.100.7" not in captured.err

    def test_asks_again_after_a_stall(self, capsys, monkeypatch):
        from unifi_core.targeting import ConsoleIdentityUnreachable
        from unifi_core.targeting import read_identity as module

        answers = [ConsoleIdentityUnreachable("The console did not answer in time to read its identity.")]

        async def fake(host, port, **kwargs):
            if answers:
                raise answers.pop()
            return ConsoleIdentity(kind="mac", value="02:00:00:00:00:01")

        monkeypatch.setattr(module, "read_console_identity", fake)
        monkeypatch.setattr(module, "_RETRY_SECONDS", 0)
        assert module.main(["--host", "console.lan"]) == 0
        assert capsys.readouterr().out == "mac:02:00:00:00:00:01\n"

    def test_a_console_without_an_identity_is_not_asked_again(self, capsys, monkeypatch):
        from unifi_core.targeting import read_identity as module

        calls = []

        async def fake(host, port, **kwargs):
            calls.append(host)
            raise ConsoleIdentityUnavailable("The console did not report an identity.")

        monkeypatch.setattr(module, "read_console_identity", fake)
        assert module.main(["--host", "console.lan"]) == 1
        assert len(calls) == 1

    def test_invalid_host_exits_2(self, capsys):
        from unifi_core.targeting import read_identity as module

        assert module.main(["--host", "https://x/"]) == 2
        assert "https://x/" not in capsys.readouterr().err

    def test_runs_as_a_module_without_warnings(self):
        # Setup shows the command's stderr to the user; a module the package
        # already imported would make Python print a RuntimeWarning there.
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-W", "error", "-m", "unifi_core.targeting.read_identity", "--host", "https://x/"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 2
        assert result.stderr == "The host is not a hostname or IP address, or the fingerprint is malformed.\n"
