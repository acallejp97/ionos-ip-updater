import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from main import Settings
from main import StaleUpdateUrlError
from main import activate_domain
from main import get_public_ip
from main import load_settings
from main import run_forever
from main import update_domain
from main import update_once


class MainTests(unittest.TestCase):
    def test_load_settings_parses_domains_and_timing(self):
        settings = load_settings(
            {
                "IONOS_USER": "user",
                "IONOS_PASS": "password",
                "IONOS_DOMAINS": " example.com, ,www.example.net ",
                "UPDATE_INTERVAL_SECONDS": "120",
                "DOMAIN_DELAY_SECONDS": "10",
                "IP_CACHE_FILE": "/tmp/ip-cache",
            }
        )

        self.assertEqual(settings.domains, ("example.com", "www.example.net"))
        self.assertEqual(settings.update_interval, 120)
        self.assertEqual(settings.domain_delay, 10)
        self.assertEqual(settings.cache_file, Path("/tmp/ip-cache"))
        self.assertEqual(settings.update_urls_file, Path("/data/dyndns_update_urls.json"))

    def test_load_settings_requires_credentials_and_domains(self):
        with self.assertRaisesRegex(ValueError, "IONOS_USER and IONOS_PASS"):
            load_settings({})

        with self.assertRaisesRegex(ValueError, "IONOS_DOMAINS"):
            load_settings({"IONOS_USER": "user", "IONOS_PASS": "password"})

    def test_load_settings_rejects_invalid_interval(self):
        with self.assertRaisesRegex(ValueError, "must be positive"):
            load_settings(
                {
                    "IONOS_USER": "user",
                    "IONOS_PASS": "password",
                    "IONOS_DOMAINS": "example.com",
                    "UPDATE_INTERVAL_SECONDS": "0",
                }
            )

    @patch("main.urlopen")
    def test_get_public_ip_uses_fallback_provider(self, urlopen):
        urlopen.side_effect = [OSError("unavailable"), io.BytesIO(b"203.0.113.8\n")]

        self.assertEqual(get_public_ip(), "203.0.113.8")
        self.assertEqual(urlopen.call_count, 2)

    @patch("main.urlopen")
    def test_get_public_ip_fails_when_all_providers_fail(self, urlopen):
        urlopen.side_effect = OSError("unavailable")

        with self.assertRaisesRegex(RuntimeError, "Could not retrieve"):
            get_public_ip()

    @patch("main.urlopen")
    def test_activate_domain_posts_and_returns_update_url(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps({"updateUrl": "https://ionos.example/update"}).encode())

        update_url = activate_domain("example.com", "user", "password")

        request = urlopen.call_args.args[0]
        self.assertIsInstance(request, Request)
        self.assertEqual(json.loads(request.data), {"domains": ["example.com", "*.example.com"]})
        self.assertEqual(request.get_header("X-api-key"), "user.password")
        self.assertEqual(update_url, "https://ionos.example/update")

    @patch("main.urlopen")
    def test_activate_domain_rejects_existing_activation_without_saved_url(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps({"bulkId": "123"}).encode())

        with self.assertRaisesRegex(RuntimeError, "previously saved update URL"):
            activate_domain("example.com", "user", "password")

        self.assertEqual(urlopen.call_count, 1)

    @patch("main.urlopen")
    def test_activate_domain_rejects_unexpected_activation_response(self, urlopen):
        urlopen.return_value = io.BytesIO(b"{}")

        with self.assertRaisesRegex(RuntimeError, "did not return"):
            activate_domain("example.com", "user", "password")

    @patch("main.urlopen")
    def test_update_domain_uses_saved_update_url(self, urlopen):
        urlopen.return_value = io.BytesIO(b"")

        update_domain("example.com", "https://ionos.example/update")

        self.assertEqual(urlopen.call_args.args[0], "https://ionos.example/update")

    @patch("main.urlopen")
    def test_update_domain_hides_token_when_ionos_rejects_url(self, urlopen):
        urlopen.side_effect = HTTPError("https://ionos.example/update?token=secret", 401, "Unauthorized", {}, None)

        with self.assertRaises(StaleUpdateUrlError) as error:
            update_domain("example.com", "https://ionos.example/update?token=secret")

        self.assertNotIn("secret", str(error.exception))

    @patch("main.get_public_ip", return_value="203.0.113.8")
    @patch("main.activate_domain")
    @patch("main.update_domain")
    def test_update_once_skips_domains_when_ip_is_unchanged(self, update_domain_mock, _activate_mock, _get_public_ip):
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "ip-cache"
            update_urls_file = Path(directory) / "update-urls.json"
            cache_file.write_text("203.0.113.8\n")
            update_urls_file.write_text(json.dumps({"example.com": "https://ionos.example/update"}))
            settings = Settings("user", "password", ("example.com",), 300, 0, cache_file, update_urls_file)

            update_once(settings)

            update_domain_mock.assert_not_called()
            self.assertEqual(cache_file.read_text(), "203.0.113.8\n")

    @patch("main.time.sleep")
    @patch("main.get_public_ip", return_value="203.0.113.8")
    @patch("main.update_domain")
    def test_update_once_updates_all_domains_and_persists_ip(self, update_domain_mock, _get_public_ip, sleep_mock):
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "nested" / "ip-cache"
            update_urls_file = Path(directory) / "update-urls.json"
            update_urls_file.write_text(
                json.dumps(
                    {
                        "example.com": "https://ionos.example/one",
                        "example.net": "https://ionos.example/two",
                    }
                )
            )
            settings = Settings("user", "password", ("example.com", "example.net"), 300, 60, cache_file, update_urls_file)

            update_once(settings)

            self.assertEqual(
                update_domain_mock.call_args_list,
                [
                    unittest.mock.call("example.com", "https://ionos.example/one"),
                    unittest.mock.call("example.net", "https://ionos.example/two"),
                ],
            )
            sleep_mock.assert_called_once_with(60)
            self.assertEqual(cache_file.read_text(), "203.0.113.8\n")

    @patch("main.get_public_ip", return_value="203.0.113.8")
    @patch("main.activate_domain", return_value="https://ionos.example/update")
    @patch("main.update_domain")
    def test_update_once_persists_new_url_even_when_ip_cache_matches(
        self, update_domain_mock, _activate_mock, _get_public_ip
    ):
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "ip-cache"
            update_urls_file = Path(directory) / "update-urls.json"
            cache_file.write_text("203.0.113.8\n")
            settings = Settings("user", "password", ("example.com",), 300, 0, cache_file, update_urls_file)

            update_once(settings)

            update_domain_mock.assert_called_once_with("example.com", "https://ionos.example/update")
            self.assertEqual(
                json.loads(update_urls_file.read_text()),
                {"example.com": "https://ionos.example/update"},
            )
            self.assertEqual(update_urls_file.stat().st_mode & 0o777, 0o600)

    @patch("main.get_public_ip", return_value="203.0.113.8")
    @patch("main.update_domain", side_effect=StaleUpdateUrlError("expired"))
    def test_update_once_discards_stale_url_and_does_not_cache_ip(self, _update_domain_mock, _get_public_ip):
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "ip-cache"
            update_urls_file = Path(directory) / "update-urls.json"
            update_urls_file.write_text(json.dumps({"example.com": "https://ionos.example/expired"}))
            settings = Settings("user", "password", ("example.com",), 300, 0, cache_file, update_urls_file)

            with self.assertRaises(StaleUpdateUrlError):
                update_once(settings)

            self.assertEqual(json.loads(update_urls_file.read_text()), {})
            self.assertFalse(cache_file.exists())

    @patch("main.time.monotonic", side_effect=[50.0, 53.0])
    @patch("main.time.sleep", side_effect=KeyboardInterrupt)
    @patch("main.update_once", side_effect=RuntimeError("temporary failure"))
    def test_run_forever_logs_failure_and_keeps_interval(
        self, _update_once_mock, sleep_mock, _monotonic_mock
    ):
        settings = Settings("user", "password", ("example.com",), 10, 0, Path("/tmp/ip-cache"), Path("/tmp/urls"))

        with self.assertLogs("main", level="ERROR"):
            with self.assertRaises(KeyboardInterrupt):
                run_forever(settings)

        sleep_mock.assert_called_once_with(7.0)


if __name__ == "__main__":
    unittest.main()
