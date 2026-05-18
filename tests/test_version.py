from __future__ import annotations

import re
import unittest
from unittest.mock import MagicMock, patch

from app import __version__
from app.version_check import check_github_version, parse_version_from_source


class VersionTestCase(unittest.TestCase):
    def test_version_is_initial_semver(self) -> None:
        self.assertEqual(__version__, "0.1.0")
        self.assertRegex(__version__, re.compile(r"^\d+\.\d+\.\d+$"))

    def test_parse_version_from_source(self) -> None:
        self.assertEqual(parse_version_from_source('__version__ = "0.2.0"'), "0.2.0")
        self.assertEqual(parse_version_from_source("__version__='1.2.3'"), "1.2.3")
        self.assertIsNone(parse_version_from_source("VERSION = '0.2.0'"))

    @patch("app.version_check.urlopen")
    def test_github_version_mismatch_requests_upgrade(self, urlopen_mock: MagicMock) -> None:
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'__version__ = "0.2.0"'
        urlopen_mock.return_value = response

        result = check_github_version(current_version="0.1.0")

        self.assertEqual(result.remote_version, "0.2.0")
        self.assertTrue(result.needs_upgrade)
        self.assertIsNone(result.error)

    @patch("app.version_check.urlopen")
    def test_github_version_match_does_not_request_upgrade(self, urlopen_mock: MagicMock) -> None:
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'__version__ = "0.1.0"'
        urlopen_mock.return_value = response

        result = check_github_version(current_version="0.1.0")

        self.assertEqual(result.remote_version, "0.1.0")
        self.assertFalse(result.needs_upgrade)
        self.assertIsNone(result.error)

    @patch("app.version_check.urlopen", side_effect=OSError("network unavailable"))
    def test_github_version_network_error_is_non_blocking(self, _urlopen_mock: MagicMock) -> None:
        result = check_github_version(current_version="0.1.0")

        self.assertIsNone(result.remote_version)
        self.assertFalse(result.needs_upgrade)
        self.assertIn("network unavailable", result.error or "")


if __name__ == "__main__":
    unittest.main()
