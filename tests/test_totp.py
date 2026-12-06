"""Unit tests for the TOTP implementation (RFC 6238 vectors).

The 6-digit expectations are the last 6 digits of the RFC 6238 Appendix B
8-digit vectors (SHA-1, secret ASCII '12345678901234567890'), cross-checked
against an independent openssl computation.
"""

import unittest

from newtech import totp

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # noqa: S105 — vetor público da RFC 6238

RFC_VECTORS = [
    (59, "287082"),
    (1111111109, "081804"),
    (1111111111, "050471"),
    (1234567890, "005924"),
    (2000000000, "279037"),
    (20000000000, "353130"),
]


class TotpTest(unittest.TestCase):
    def test_rfc6238_vectors(self):
        for moment, expected in RFC_VECTORS:
            with self.subTest(moment=moment):
                self.assertEqual(totp.code_at(SECRET, totp.counter(moment)), expected)
                self.assertEqual(
                    totp.verify(SECRET, expected, now=moment), totp.counter(moment)
                )

    def test_verify_window(self):
        now = 1_700_000_000
        current = totp.counter(now)
        self.assertEqual(
            totp.verify(SECRET, totp.code_at(SECRET, current), now=now), current
        )
        self.assertEqual(
            totp.verify(SECRET, totp.code_at(SECRET, current - 1), now=now), current - 1
        )
        self.assertEqual(
            totp.verify(SECRET, totp.code_at(SECRET, current + 1), now=now), current + 1
        )
        self.assertIsNone(
            totp.verify(SECRET, totp.code_at(SECRET, current - 2), now=now)
        )
        self.assertIsNone(
            totp.verify(SECRET, totp.code_at(SECRET, current + 2), now=now)
        )
        self.assertIsNone(totp.verify(SECRET, "000000", now=now))
        self.assertIsNone(totp.verify(SECRET, "12345", now=now))
        self.assertIsNone(totp.verify(SECRET, "abcdef", now=now))
        self.assertIsNone(totp.verify(SECRET, "", now=now))

    def test_secret_generation(self):
        first = totp.generate_secret()
        second = totp.generate_secret()
        self.assertNotEqual(first, second)
        self.assertEqual(len(first), 32)
        for char in first:
            self.assertIn(char, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")

    def test_otpauth_url(self):
        self.assertEqual(
            totp.otpauth_url("JBSWY3DPEHPK3PXP", "fin@test.local"),
            "otpauth://totp/NewTech:fin%40test.local"
            "?secret=JBSWY3DPEHPK3PXP&issuer=NewTech&algorithm=SHA1&digits=6&period=30",
        )

    def test_recovery_codes(self):
        codes = totp.generate_recovery_codes()
        self.assertEqual(len(codes), 8)
        self.assertEqual(len(set(codes)), 8)
        for code in codes:
            self.assertEqual(len(code), 9)
            self.assertEqual(code[4], "-")
            self.assertEqual(totp.normalize_recovery_code(code), code.replace("-", ""))
        self.assertEqual(totp.normalize_recovery_code(" 1234-5678 "), "12345678")


if __name__ == "__main__":
    unittest.main()
