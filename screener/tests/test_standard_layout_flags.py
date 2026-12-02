from django.test import SimpleTestCase

from screener.feature_flags import WHITELABEL_FEATURE_FLAGS

# The screener matches these keys by name in src/Components/Referrer/standardLayoutRollout.ts, so a
# rename on one side alone silently keeps a partner on its old page. Change both together.
STANDARD_LAYOUT_FLAGS = {
    "standard_layout_ccla_lanc",
    "standard_layout_211_kc",
    "standard_layout_211co",
    "standard_layout_211nc",
    "standard_layout_hfed",
    "standard_layout_211_metro_chicago",
    "standard_layout_cudenver",
}


class TestStandardLayoutFlags(SimpleTestCase):
    def test_keys_match_the_screener(self) -> None:
        keys = {key for key in WHITELABEL_FEATURE_FLAGS if key.startswith("standard_layout_")}
        self.assertEqual(keys, STANDARD_LAYOUT_FLAGS)

    def test_flags_are_frontend_and_off_by_default(self) -> None:
        for key in STANDARD_LAYOUT_FLAGS:
            with self.subTest(key=key):
                flag = WHITELABEL_FEATURE_FLAGS[key]
                self.assertEqual(flag.scope, "frontend")
                self.assertFalse(flag.default)
