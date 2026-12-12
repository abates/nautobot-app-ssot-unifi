"""Test controller validation without disclosing URL values."""

import logging
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from django.core.exceptions import ValidationError
from nautobot.extras.choices import SecretsGroupAccessTypeChoices, SecretsGroupSecretTypeChoices
from nautobot.extras.models import SecretsGroupAssociation
from nautobot_ssot.jobs.base import DataSource

from nautobot_ssot_unifi.jobs import UnifiDataSource


class JobValidationTests(TestCase):
    """Preserve controller validation and keep URL values out of errors."""

    def test_unsupported_url_values_are_absent_from_errors_and_logs(self):
        """Do not disclose URL components in raised or logged exceptions."""
        for scheme in ("ftp", "synthetic-private-scheme", ""):
            with self.subTest(scheme=scheme):
                get_secret = Mock()
                integration = SimpleNamespace(
                    remote_url=(
                        f"{scheme}://synthetic-user:synthetic-password@controller.invalid/"
                        "synthetic-path?key=synthetic-query#synthetic-fragment"
                    ),
                    secrets_group=SimpleNamespace(get_secret_value=get_secret),
                )
                data = {"controller": SimpleNamespace(external_integration=integration)}
                with patch.object(DataSource, "validate_data", return_value=data):
                    with self.assertRaises(ValidationError) as raised:
                        UnifiDataSource.validate_data({})
                    with self.assertLogs("unifi-validation-test", level="ERROR") as captured:
                        try:
                            UnifiDataSource.validate_data({})
                        except ValidationError:
                            logging.getLogger("unifi-validation-test").exception("Controller validation failed.")
                self.assertEqual(
                    raised.exception.message_dict,
                    {"controller": ["Unifi SSoT requires HTTP or HTTPS for the external integration."]},
                )
                for output in (str(raised.exception), repr(raised.exception), *captured.output):
                    for value in (
                        "synthetic-user",
                        "synthetic-password",
                        "controller.invalid",
                        "synthetic-path",
                        "synthetic-query",
                        "synthetic-fragment",
                        "synthetic-private-scheme",
                    ):
                        self.assertNotIn(value, output)
                get_secret.assert_not_called()

    def test_malformed_url_values_are_absent_from_errors_and_logs(self):
        """Keep parser errors safe without changing their exception type."""
        for suffix in ("\uff0f", "\uff1a"):
            with self.subTest(suffix=suffix):
                integration = SimpleNamespace(
                    remote_url=f"https://synthetic-user:synthetic-password@controller.invalid{suffix}",
                )
                data = {"controller": SimpleNamespace(external_integration=integration)}
                with patch.object(DataSource, "validate_data", return_value=data):
                    with self.assertRaises(ValueError) as raised:
                        UnifiDataSource.validate_data({})
                    with self.assertLogs("unifi-validation-test", level="ERROR") as captured:
                        try:
                            UnifiDataSource.validate_data({})
                        except ValueError:
                            logging.getLogger("unifi-validation-test").exception("Controller validation failed.")
                for output in (str(raised.exception), repr(raised.exception), *captured.output):
                    for value in ("synthetic-user", "synthetic-password", "controller.invalid"):
                        self.assertNotIn(value, output)

    def test_http_schemes_keep_validated_data_and_secret_checks(self):
        """Return validated data and require both HTTP secrets as before."""
        for scheme in ("http", "https"):
            with self.subTest(scheme=scheme):
                get_secret = Mock(return_value="synthetic-secret")
                integration = SimpleNamespace(
                    remote_url=f"{scheme}://controller.invalid",
                    secrets_group=SimpleNamespace(get_secret_value=get_secret),
                )
                data = {"controller": SimpleNamespace(external_integration=integration)}
                submitted_data, files = {}, {}
                with patch.object(DataSource, "validate_data", return_value=data) as validate:
                    self.assertIs(UnifiDataSource.validate_data(submitted_data, files), data)
                validate.assert_called_once_with(submitted_data, files)
                self.assertEqual(
                    get_secret.call_args_list,
                    [
                        call(
                            access_type=SecretsGroupAccessTypeChoices.TYPE_HTTP,
                            secret_type=secret_type,
                        )
                        for secret_type in (
                            SecretsGroupSecretTypeChoices.TYPE_USERNAME,
                            SecretsGroupSecretTypeChoices.TYPE_PASSWORD,
                        )
                    ],
                )

    def test_missing_http_secret_keeps_controller_error(self):
        """Keep the existing validation error for either missing secret."""
        for values in (
            [SecretsGroupAssociation.DoesNotExist("Missing synthetic username.")],
            ["synthetic-user", SecretsGroupAssociation.DoesNotExist("Missing synthetic password.")],
        ):
            with self.subTest(values=values):
                integration = SimpleNamespace(
                    remote_url="https://controller.invalid",
                    secrets_group=SimpleNamespace(get_secret_value=Mock(side_effect=values)),
                )
                data = {"controller": SimpleNamespace(external_integration=integration)}
                with patch.object(DataSource, "validate_data", return_value=data):
                    with self.assertRaises(ValidationError) as raised:
                        UnifiDataSource.validate_data({})
                self.assertEqual(
                    raised.exception.message_dict,
                    {
                        "controller": [
                            "The controller's external integration must include a secrets group "
                            "with HTTP username and password."
                        ]
                    },
                )
                self.assertIsInstance(raised.exception.__cause__, SecretsGroupAssociation.DoesNotExist)
