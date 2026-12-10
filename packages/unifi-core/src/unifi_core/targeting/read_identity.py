"""``python -m unifi_core.targeting.read_identity --host H [--port P] [--verify-ssl] [--ssl-fingerprint F]``.

Prints the console's identity (``mac:...`` or ``controller:...``) on stdout for
setup to record. On failure prints why on stderr, without the address, and exits
1; an invalid host exits 2. Sends no credentials.

A module of its own, which the package never imports: running a module the
package already imported with ``-m`` makes Python warn on stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from unifi_core.targeting.identity import ConsoleIdentityUnavailable, read_console_identity
from unifi_core.tls import CertificateVerificationError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m unifi_core.targeting.read_identity",
        description="Print a console's identity for setup to record.",
    )
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--verify-ssl", action="store_true")
    parser.add_argument("--ssl-fingerprint")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    try:
        identity = asyncio.run(
            read_console_identity(
                args.host,
                args.port,
                verify_ssl=args.verify_ssl,
                ssl_fingerprint=args.ssl_fingerprint,
                timeout=args.timeout,
            )
        )
    except (ConsoleIdentityUnavailable, CertificateVerificationError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except ValueError:
        print("The host is not a hostname or IP address, or the fingerprint is malformed.", file=sys.stderr)
        return 2
    print(identity.token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
