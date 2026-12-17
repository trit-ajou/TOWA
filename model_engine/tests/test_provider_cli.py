from __future__ import annotations

import os
import unittest
from unittest import mock

from model_engine.scripts.provider_cli import provider_api_key


class ProviderApiKeyTests(unittest.TestCase):
    def test_reads_the_local_env_var_named_after_the_provider(self) -> None:
        with mock.patch.dict(os.environ, {"TOWA_FACTCHAT_API_KEY": "local-key"}, clear=True):
            self.assertEqual("local-key", provider_api_key("factchat", runtime_config={}))

    def test_reads_the_platform_env_var(self) -> None:
        with mock.patch.dict(os.environ, {"TOWA_PLATFORM_PROVIDER_GEMINI_API_KEY": "platform-key"}, clear=True):
            self.assertEqual("platform-key", provider_api_key("gemini", runtime_config={}))

    def test_explicit_env_var_wins(self) -> None:
        env = {"MY_KEY": "explicit", "TOWA_FACTCHAT_API_KEY": "local-key"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual("explicit", provider_api_key("factchat", api_key_env="MY_KEY", runtime_config={}))

    def test_falls_back_to_runtime_config(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            config = {"providers": {"openai": {"api_key": "config-key"}}}
            self.assertEqual("config-key", provider_api_key("openai", runtime_config=config))

    def test_missing_required_key_stops_the_script(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit):
            provider_api_key("factchat", runtime_config={})

    def test_keyless_providers_need_nothing(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(provider_api_key("codex_cli", runtime_config={}))
            self.assertIsNone(provider_api_key("openai_compatible", runtime_config={}))


if __name__ == "__main__":
    unittest.main()
