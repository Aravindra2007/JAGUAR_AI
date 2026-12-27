import socket
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from jaguar_core.automation.public_proxy import (
    PublicEgressProxy,
    _connect_public,
    _resolve_public_addresses,
    validate_public_url,
)


def _dns_record(address):
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))


class BrowserSSRFTests(unittest.TestCase):
    def test_public_https_url_is_allowed_after_dns_validation(self):
        with patch(
            "jaguar_core.automation.public_proxy.socket.getaddrinfo",
            return_value=[_dns_record("8.8.8.8")],
        ):
            self.assertEqual(
                validate_public_url("https://docs.example.org/"),
                "https://docs.example.org/",
            )

    def test_private_literal_and_nonstandard_port_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Private"):
            validate_public_url("http://127.0.0.1/admin")
        with self.assertRaisesRegex(ValueError, "standard"):
            validate_public_url("https://example.org:8443/")

    def test_mixed_public_and_private_dns_answers_are_rejected(self):
        with (
            patch(
                "jaguar_core.automation.public_proxy.socket.getaddrinfo",
                return_value=[
                    _dns_record("8.8.8.8"),
                    _dns_record("10.0.0.12"),
                ],
            ),
            self.assertRaisesRegex(ValueError, "Private"),
        ):
            _resolve_public_addresses("rebind.example", 443)

    def test_connection_uses_validated_ip_and_rejects_rebinding(self):
        with (
            patch(
                "jaguar_core.automation.public_proxy.socket.getaddrinfo",
                side_effect=[
                    [_dns_record("8.8.8.8")],
                    [_dns_record("127.0.0.1")],
                ],
            ),
            patch(
                "jaguar_core.automation.public_proxy.socket.create_connection",
                return_value=Mock(),
            ) as connect,
        ):
            first = _connect_public("rebind.example", 443)
            first.close()
            with self.assertRaisesRegex(ValueError, "Private"):
                _connect_public("rebind.example", 443)

        connect.assert_called_once_with(("8.8.8.8", 443), timeout=10)

    def test_redirect_to_loopback_is_blocked_by_proxy(self):
        proxy = PublicEgressProxy()
        self.addCleanup(proxy.close)
        parsed = urlsplit(proxy.url)
        client = socket.create_connection((parsed.hostname, parsed.port), timeout=3)
        self.addCleanup(client.close)
        client.sendall(
            b"GET http://127.0.0.1/admin HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        )

        response = client.recv(4096)

        self.assertIn(b"403", response)
        self.assertIn(b"Private", response)


if __name__ == "__main__":
    unittest.main()
