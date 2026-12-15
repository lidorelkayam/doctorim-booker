import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from doctorim_booker.config import ConfigError, LoginCredentials, load_login_credentials, load_settings


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.env_file = Path(directory.name) / ".env"
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def test_defaults_without_credentials(self):
        settings = load_settings(self.env_file)
        self.assertEqual(settings.model, "gpt-6.2-sol")
        self.assertEqual(settings.check_interval, 60)
        self.assertEqual(settings.mode, "dry_run")
        self.assertFalse(settings.once)

    def test_environment_overrides_local_file(self):
        self.env_file.write_text("DOCTORIM_ONCE=true\nDOCTORIM_CHECK_INTERVAL=400\n")
        os.environ["DOCTORIM_CHECK_INTERVAL"] = "30"
        settings = load_settings(self.env_file)
        self.assertTrue(settings.once)
        self.assertEqual(settings.check_interval, 30)

    def test_login_credentials_accept_phone_number_alias(self):
        self.env_file.write_text("DOCTORIM_PATIENT_ID=fixture-id\nDOCTORIM_PATIENT_PHONE_NUMBER=fixture-phone\n")
        self.assertEqual(load_login_credentials(self.env_file), LoginCredentials("fixture-id", "fixture-phone"))

        os.environ["DOCTORIM_PATIENT_PHONE"] = "preferred-phone"
        self.assertEqual(load_login_credentials(self.env_file), LoginCredentials("fixture-id", "preferred-phone"))

    def test_enabled_integrations_report_missing_credentials(self):
        for integration, variable in (("OPENAI", "OPENAI_API_KEY"), ("TELEGRAM", "TELEGRAM_BOT_TOKEN")):
            with self.subTest(integration=integration), patch.dict(
                os.environ, {f"DOCTORIM_{integration}_ENABLED": "true"}
            ):
                with self.assertRaisesRegex(ConfigError, variable):
                    load_settings(self.env_file)

    def test_secrets_are_excluded_from_settings_repr(self):
        self.env_file.write_text("DOCTORIM_OPENAI_ENABLED=true\nOPENAI_API_KEY=fixture-value\n")
        self.assertNotIn("fixture-value", repr(load_settings(self.env_file)))

    def test_invalid_interval_omits_input(self):
        self.env_file.write_text("DOCTORIM_CHECK_INTERVAL=fixture-value\n")
        with self.assertRaisesRegex(ConfigError, "^Set DOCTORIM_CHECK_INTERVAL to a positive integer"):
            load_settings(self.env_file)
