from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from _fake_http import RoutedClient, http_error
from digital_oracle.http import HttpClientError
from digital_oracle.providers.base import ProviderError, ProviderParseError
from digital_oracle.providers.openrouter import (
    FRONTIER_FAMILIES,
    MEDIA_PRICE_CAVEAT,
    MULTIMODAL_PRICES_URL,
    OPENROUTER_MODELS_URL,
    PRICE_CAVEAT,
    OpenRouterProvider,
    TokenPrice,
    parse_model,
    parse_models,
)

DAY = 86_400
T0 = 1_790_000_000  # a fixed "listed" epoch; later models add days to it


def model(model_id: str, prompt: Any, completion: Any, *, created: Any = T0, outputs: Any = ("text",),
          **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": model_id,
        "name": model_id.split("/")[-1].title(),
        "created": created,
        "context_length": 200_000,
        "architecture": {"output_modalities": list(outputs)} if outputs is not None else None,
        "pricing": {"prompt": prompt, "completion": completion},
    }
    row.update(extra)
    return row


# Prices are USD per token, as OpenRouter sends them (strings).
CATALOGUE = {
    "data": [
        model("openai/gpt-9", "0.000010", "0.000030", created=T0 + 30 * DAY),        # 10 / 30 → blended 15
        model("openai/gpt-9-mini", "0.000001", "0.000005", created=T0 + 20 * DAY),   # 1 / 5 → 2
        model("openai/gpt-8", "0.000002", "0.000010", created=T0),                   # 2 / 10 → 4
        model("openai/gpt-9:batch", "0.000005", "0.000015", created=T0 + 30 * DAY),  # tier variant
        model("openai/gpt-image-3", "0.000005", "0.000040", outputs=("image", "text")),
        model("openai/o9-audio", "0.000004", "0.000008"),                            # not a gpt-* model
        model("anthropic/claude-opus-9", "0.000004", "0.000020", created=T0 + 10 * DAY),  # 4 / 20 → 8
        model("anthropic/claude-haiku-9", "0.0000001", "0.0000005", created=T0 + 5 * DAY),
        model("google/gemini-9-pro", "0.000002", "0.000010", created=T0 + 40 * DAY),
        model("google/gemma-9-27b", "0.0000001", "0.0000002", created=T0 + 50 * DAY),  # not Gemini
        model("google/gemma-9-27b:free", "0", "0"),
        model("~google/gemini-latest", "0.000002", "0.000010"),                      # alias
        model("deepseek/deepseek-v9", "0.0000002", "0.0000006", created=T0 + 1 * DAY),
        model("meta-llama/llama-9-70b", "0.0000004", "0.0000008", created=T0),
        model("meta-llama/llama-guard-9", "0.0000002", "0.0000002", created=T0 + 60 * DAY),  # classifier
        model("openrouter/auto", "-1", "-1"),
        model("x-ai/grok-9", None, "0.000006"),                                      # no input price
        "garbage",
        {"id": "no-slash", "pricing": {"prompt": "0.000001", "completion": "0.000001"}},
    ]
}


class ParseModelTests(unittest.TestCase):
    def test_prices_are_converted_to_usd_per_million_tokens(self) -> None:
        price = parse_model(model("anthropic/claude-opus-9", "0.000004", "0.000020"))
        assert price is not None
        self.assertEqual(price.family, "Claude")
        self.assertAlmostEqual(price.input_usd_per_mtok, 4.0)
        self.assertAlmostEqual(price.output_usd_per_mtok, 20.0)
        self.assertAlmostEqual(price.blended_usd_per_mtok, (4.0 * 3 + 20.0) / 4)
        self.assertEqual(price.created, "2026-09-21")
        self.assertEqual(price.context_length, 200_000)

    def test_rows_that_are_not_priced_text_models_are_skipped(self) -> None:
        skipped = {
            "tier variant": model("openai/gpt-9:batch", "0.000001", "0.000002"),
            "free route": model("openai/gpt-9", "0", "0"),
            "negative price": model("openrouter/auto", "-1", "-1"),
            "alias": model("~openai/gpt-latest", "0.000001", "0.000002"),
            "image output": model("openai/gpt-image-3", "0.000001", "0.000002", outputs=("image",)),
            "missing input price": model("x-ai/grok-9", None, "0.000006"),
            "unparseable price": model("x-ai/grok-9", "n/a", "0.000006"),
            "classifier": model("meta-llama/llama-guard-9", "0.000001", "0.000001"),
            "no pricing block": {"id": "openai/gpt-9"},
            "not an object": "garbage",
            "no vendor": model("gpt-9", "0.000001", "0.000002"),
        }
        for label, raw in skipped.items():
            with self.subTest(case=label):
                self.assertIsNone(parse_model(raw))

    def test_missing_architecture_and_created_are_tolerated(self) -> None:
        price = parse_model(model("deepseek/deepseek-v9", "0.0000002", "0.0000006", created=None, outputs=None))
        assert price is not None
        self.assertIsNone(price.created)
        self.assertEqual(price.family, "DeepSeek")

    def test_family_needs_both_the_vendor_and_the_model_prefix(self) -> None:
        self.assertEqual(parse_model(model("google/gemma-9", "0.000001", "0.000001")).family, "")
        self.assertEqual(parse_model(model("mistralai/codestral-9", "0.000001", "0.000001")).family, "Mistral")
        self.assertEqual(parse_model(model("somelab/gpt-9", "0.000001", "0.000001")).family, "")

    def test_payload_shape_is_checked(self) -> None:
        for payload in (None, [], {"data": None}, {"models": []}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderParseError):
                    parse_models(payload)
        priced, size = parse_models(CATALOGUE)
        self.assertEqual(size, len(CATALOGUE["data"]))
        self.assertEqual(len(priced), 10)


class GetTokenPricesTests(unittest.TestCase):
    def provider(self, payload: Any = CATALOGUE) -> tuple[OpenRouterProvider, RoutedClient]:
        client = RoutedClient({OPENROUTER_MODELS_URL: payload})
        return OpenRouterProvider(client), client

    def test_newest_models_of_each_lab(self) -> None:
        provider, _ = self.provider()
        snapshot = provider.get_token_prices()
        self.assertEqual(snapshot.families, ("GPT", "Claude", "Gemini", "DeepSeek", "Llama"))
        self.assertEqual([m.model_id for m in snapshot.by_family("gpt")],
                         ["openai/gpt-9", "openai/gpt-9-mini", "openai/gpt-8"])
        self.assertEqual(snapshot.catalog_size, len(CATALOGUE["data"]))
        self.assertEqual(snapshot.priced_count, 10)
        self.assertEqual(snapshot.caveat, PRICE_CAVEAT)
        self.assertRegex(snapshot.as_of, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_per_family_keeps_only_the_newest(self) -> None:
        provider, _ = self.provider()
        snapshot = provider.get_token_prices(per_family=1)
        self.assertEqual([m.model_id for m in snapshot.models],
                         ["openai/gpt-9", "anthropic/claude-opus-9", "google/gemini-9-pro",
                          "deepseek/deepseek-v9", "meta-llama/llama-9-70b"])

    def test_median_floor_and_flagship_tier(self) -> None:
        provider, _ = self.provider()
        snapshot = provider.get_token_prices()
        blended = sorted(m.blended_usd_per_mtok for m in snapshot.models)
        self.assertEqual(len(blended), 8)
        self.assertAlmostEqual(snapshot.median_blended, (blended[3] + blended[4]) / 2)
        self.assertAlmostEqual(snapshot.median_input, 1.5)   # 0.1 0.2 0.4 1 | 2 2 4 10
        self.assertAlmostEqual(snapshot.median_output, 7.5)  # 0.5 0.6 0.8 5 | 10 10 20 30
        assert snapshot.cheapest is not None and snapshot.priciest is not None
        self.assertEqual(snapshot.cheapest.model_id, "anthropic/claude-haiku-9")
        self.assertEqual(snapshot.priciest.model_id, "openai/gpt-9")
        self.assertEqual([m.model_id for m in snapshot.flagships],
                         ["openai/gpt-9", "anthropic/claude-opus-9", "google/gemini-9-pro",
                          "deepseek/deepseek-v9", "meta-llama/llama-9-70b"])
        # 15, 8, 4, 0.3, 0.5 → median 4
        self.assertAlmostEqual(snapshot.flagship_median_blended, 4.0)

    def test_families_can_be_narrowed_and_are_validated(self) -> None:
        provider, _ = self.provider()
        snapshot = provider.get_token_prices(("claude", "GPT"))
        self.assertEqual(snapshot.families, ("Claude", "GPT"))
        with self.assertRaisesRegex(ValueError, "unknown model family 'Bard'"):
            provider.get_token_prices(("Bard",))

    def test_list_models_is_newest_first_and_filters_by_family(self) -> None:
        provider, _ = self.provider()
        listed = provider.list_models()
        self.assertEqual(listed[0].model_id, "google/gemma-9-27b")
        self.assertEqual([m.model_id for m in provider.list_models("Claude")],
                         ["anthropic/claude-opus-9", "anthropic/claude-haiku-9"])

    def test_catalogue_is_fetched_once(self) -> None:
        provider, client = self.provider()
        provider.get_token_prices()
        provider.list_models()
        self.assertEqual(client.urls(), [OPENROUTER_MODELS_URL])

    def test_no_priced_frontier_model_is_an_error_not_an_empty_success(self) -> None:
        provider, _ = self.provider({"data": [model("somelab/thing-1", "0.000001", "0.000002")]})
        with self.assertRaisesRegex(ProviderError, "no priced text model"):
            provider.get_token_prices()

    def test_hollow_payload_raises_parse_error(self) -> None:
        provider, _ = self.provider({"error": "maintenance"})
        with self.assertRaises(ProviderParseError):
            provider.get_token_prices()

    def test_transport_failures_propagate_with_their_status(self) -> None:
        for status in (None, 429, 503):
            with self.subTest(status=status):
                provider, _ = self.provider(http_error(status, OPENROUTER_MODELS_URL))
                with self.assertRaises(HttpClientError) as caught:
                    provider.get_token_prices()
                self.assertEqual(caught.exception.status, status)

    def test_metadata(self) -> None:
        meta = OpenRouterProvider(RoutedClient()).describe()
        self.assertEqual(meta.provider_id, "openrouter")
        self.assertIn("llm_token_prices", meta.capabilities)
        self.assertIn("multimodal_media_prices", meta.capabilities)
        self.assertEqual([label for label, _ in FRONTIER_FAMILIES.values()],
                         ["GPT", "Claude", "Gemini", "DeepSeek", "Llama", "Grok", "Mistral", "Qwen"])
        self.assertAlmostEqual(TokenPrice("a/b", "b", "GPT", 1.0, 5.0, None).blended_usd_per_mtok, 2.0)


class MediaPricesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.video_low = {
            "modelId": "meta/muse-video-2/image-to-video",
            "displayName": "Muse Video 2",
            "developer": "Meta",
            "category": "video",
            "taskType": "Image to video",
            "unit": "second",
            "startingUsd": 0.01,
            "nativeAudio": False,
        }
        self.video_high = {
            "modelId": "bytedance/seedance-2.6/text-to-video",
            "displayName": "Seedance 2.6",
            "developer": "ByteDance",
            "category": "video",
            "taskType": "Text to video",
            "unit": "second",
            "startingUsd": 0.05,
            "nativeAudio": True,
        }
        self.image_row = {
            "modelId": "google/nano-banana-3/text-to-image",
            "displayName": "Nano Banana 3",
            "developer": "Google",
            "category": "image",
            "taskType": "Text to image",
            "unit": "image",
            "startingUsd": 0.008,
            "nativeAudio": False,
        }
        self.payload: dict[str, Any] = {
            "updatedAt": "2026-12-29T11:24:03.017Z",
            "liveModelTariffs": [self.video_high, self.video_low, self.image_row],
        }
        self.client = RoutedClient({
            OPENROUTER_MODELS_URL: CATALOGUE,
            MULTIMODAL_PRICES_URL: self.payload,
        })
        self.provider = OpenRouterProvider(self.client)

    def test_video_and_image_tariffs_share_one_cached_fetch(self) -> None:
        video = self.provider.get_media_prices(category="video")
        image = self.provider.get_media_prices(category="image")
        self.assertEqual(video.as_of, "2026-12-29T11:24:03.017Z")
        self.assertEqual((video.category, video.unit), ("video", "second"))
        self.assertEqual(video.caveat, MEDIA_PRICE_CAVEAT)
        self.assertEqual(video.developers, ("Meta", "ByteDance"))
        self.assertAlmostEqual(video.median_usd_per_unit or 0.0, 0.03)
        assert video.cheapest is not None and video.priciest is not None
        self.assertEqual(video.cheapest.model_id, "meta/muse-video-2/image-to-video")
        self.assertEqual(video.priciest.model_id, "bytedance/seedance-2.6/text-to-video")
        self.assertTrue(video.priciest.native_audio)
        self.assertEqual((image.category, image.unit), ("image", "image"))
        self.assertEqual(len(image.models), 1)
        self.assertAlmostEqual(image.models[0].usd_per_unit, 0.008)
        self.assertEqual(self.client.urls(), [MULTIMODAL_PRICES_URL])

    def test_invalid_or_missing_tariffs_never_become_zero(self) -> None:
        for key, value in (
            ("startingUsd", None),
            ("startingUsd", 0),
            ("startingUsd", -0.01),
            ("startingUsd", "NaN"),
            ("unit", "clip"),
            ("modelId", ""),
            ("developer", None),
            ("nativeAudio", "false"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ProviderParseError):
                provider = OpenRouterProvider(RoutedClient({
                    MULTIMODAL_PRICES_URL: {
                        "updatedAt": "2026-12-29T00:00:00Z",
                        "liveModelTariffs": [{**self.video_low, key: value}],
                    }
                }))
                provider.get_media_prices(category="video")

        empty_video = OpenRouterProvider(RoutedClient({
            MULTIMODAL_PRICES_URL: {
                "updatedAt": "2026-12-29T00:00:00Z",
                "liveModelTariffs": [self.image_row],
            }
        }))
        with self.assertRaises(ProviderError):
            empty_video.get_media_prices(category="video")

    def test_no_extra_requests_for_existing_callers(self) -> None:
        with self.assertRaises(ValueError):
            self.provider.get_media_prices(category="audio")
        self.provider.get_token_prices()
        self.assertEqual(self.client.urls(), [OPENROUTER_MODELS_URL])


if __name__ == "__main__":
    unittest.main()
