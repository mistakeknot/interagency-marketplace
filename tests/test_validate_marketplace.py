"""Unit tests for scripts/validate-marketplace.py."""

from __future__ import annotations

import base64
import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "validate-marketplace.py"


def load_validator():
    spec = importlib.util.spec_from_file_location("validate_marketplace", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vm = load_validator()


def make_manifest(plugin: dict) -> dict:
    return {
        "name": "interagency-marketplace",
        "owner": {"name": "mistakeknot"},
        "plugins": [plugin],
    }


def make_plugin(**overrides) -> dict:
    base = {
        "name": "clavain",
        "version": "0.6.344",
        "description": "Test plugin",
        "strict": True,
        "source": {
            "source": "url",
            "url": "https://github.com/mistakeknot/Clavain.git",
        },
    }
    base.update(overrides)
    return base


class ValidateMarketplaceStructureTests(unittest.TestCase):
    def test_repo_manifest_passes_structure(self) -> None:
        f = vm.Findings()
        data = vm.load_manifest(str(REPO_ROOT / ".claude-plugin" / "marketplace.json"), f)
        self.assertIsNotNone(data)
        entries = vm.check_structure(data, f)
        self.assertGreater(len(entries), 0)
        self.assertEqual(f.errors, [])

    def test_matching_pinned_ref_and_sha_passes(self) -> None:
        f = vm.Findings()
        plugin = make_plugin(
            version="0.6.344",
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "v0.6.344",
                "sha": "0123456789abcdef0123456789abcdef01234567",
            },
        )
        vm.check_structure(make_manifest(plugin), f)
        self.assertEqual(f.errors, [])

    def test_stale_version_tag_ref_fails(self) -> None:
        f = vm.Findings()
        plugin = make_plugin(
            version="0.6.344",
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "v0.6.343",
                "sha": "525343b8ffa0b9782d82b1bcca560c3c37341979",
            },
        )
        vm.check_structure(make_manifest(plugin), f)
        self.assertTrue(
            any("stale pin" in e and "v0.6.343" in e and "0.6.344" in e for e in f.errors),
            f"unexpected errors: {f.errors}",
        )

    def test_non_semver_branch_ref_allowed(self) -> None:
        f = vm.Findings()
        plugin = make_plugin(
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "main",
            }
        )
        vm.check_structure(make_manifest(plugin), f)
        self.assertEqual(f.errors, [])

    def test_invalid_ref_values_fail(self) -> None:
        for bad_ref in ("", " v0.6.344", "v0.6.344 ", 123, None):
            with self.subTest(bad_ref=bad_ref):
                f = vm.Findings()
                plugin = make_plugin(
                    source={
                        "source": "url",
                        "url": "https://github.com/mistakeknot/Clavain.git",
                        "ref": bad_ref,
                    }
                )
                vm.check_structure(make_manifest(plugin), f)
                self.assertTrue(
                    any("source.ref" in e for e in f.errors),
                    f"expected source.ref error for {bad_ref!r}, got {f.errors}",
                )

    def test_invalid_sha_values_fail(self) -> None:
        for bad_sha in (
            "",
            "525343b8",
            "525343B8FFA0B9782D82B1BCCA560C3C37341979",
            "g" * 40,
            "0" * 41,
            123,
            None,
        ):
            with self.subTest(bad_sha=bad_sha):
                f = vm.Findings()
                plugin = make_plugin(
                    source={
                        "source": "url",
                        "url": "https://github.com/mistakeknot/Clavain.git",
                        "sha": bad_sha,
                    }
                )
                vm.check_structure(make_manifest(plugin), f)
                self.assertTrue(
                    any("source.sha" in e for e in f.errors),
                    f"expected source.sha error for {bad_sha!r}, got {f.errors}",
                )


class ValidateMarketplaceSourceChecksTests(unittest.TestCase):
    def _encode_plugin_json(self, name: str, version: str) -> bytes:
        payload = json.dumps({"name": name, "version": version}).encode("utf-8")
        return json.dumps({"content": base64.b64encode(payload).decode("ascii")}).encode("utf-8")

    def test_pinned_ref_and_sha_verified_together(self) -> None:
        sha = "a" * 40
        plugin = make_plugin(
            version="0.6.344",
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "v0.6.344",
                "sha": sha,
            },
        )
        seen_urls: list[str] = []

        def fake_api_get(url: str, token: str | None):
            seen_urls.append(url)
            if url.endswith("/repos/mistakeknot/Clavain"):
                return 200, b"{}"
            if url.endswith("/commits/v0.6.344"):
                return 200, json.dumps({"sha": sha}).encode("utf-8")
            if url.endswith(f"/contents/.claude-plugin/plugin.json?ref={sha}"):
                return 200, self._encode_plugin_json("clavain", "0.6.344")
            return 404, b""

        f = vm.Findings()
        with mock.patch.object(vm, "_api_get", side_effect=fake_api_get):
            with mock.patch.dict("os.environ", {"GH_TOKEN": "dummy"}):
                vm.check_sources([plugin], f, strict_versions=True, require_visible=True)

        self.assertEqual(f.errors, [])
        self.assertTrue(any(f"?ref={sha}" in u for u in seen_urls))

    def test_pinned_ref_sha_mismatch_fails(self) -> None:
        pinned_sha = "a" * 40
        actual_sha = "b" * 40
        plugin = make_plugin(
            version="0.6.344",
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "v0.6.344",
                "sha": pinned_sha,
            },
        )

        def fake_api_get(url: str, token: str | None):
            if url.endswith("/repos/mistakeknot/Clavain"):
                return 200, b"{}"
            if url.endswith("/commits/v0.6.344"):
                return 200, json.dumps({"sha": actual_sha}).encode("utf-8")
            if url.endswith(f"/contents/.claude-plugin/plugin.json?ref={pinned_sha}"):
                return 200, self._encode_plugin_json("clavain", "0.6.344")
            return 404, b""

        f = vm.Findings()
        with mock.patch.object(vm, "_api_get", side_effect=fake_api_get):
            with mock.patch.dict("os.environ", {"GH_TOKEN": "dummy"}):
                vm.check_sources([plugin], f, strict_versions=True, require_visible=True)

        self.assertTrue(
            any("does not match source.sha" in e for e in f.errors),
            f"expected sha mismatch error, got {f.errors}",
        )

    def test_unresolvable_pinned_ref_honors_require_visible(self) -> None:
        sha = "a" * 40
        plugin = make_plugin(
            version="0.6.344",
            source={
                "source": "url",
                "url": "https://github.com/mistakeknot/Clavain.git",
                "ref": "v0.6.344",
                "sha": sha,
            },
        )

        def fake_api_get(url: str, token: str | None):
            if url.endswith("/repos/mistakeknot/Clavain"):
                return 200, b"{}"
            return 404, b""

        f_warn = vm.Findings()
        with mock.patch.object(vm, "_api_get", side_effect=fake_api_get):
            with mock.patch.dict("os.environ", {"GH_TOKEN": "dummy"}):
                vm.check_sources([plugin], f_warn, strict_versions=False, require_visible=False)
        self.assertEqual(f_warn.errors, [])
        self.assertTrue(any("unresolved" in w for w in f_warn.warnings))

        f_strict = vm.Findings()
        with mock.patch.object(vm, "_api_get", side_effect=fake_api_get):
            with mock.patch.dict("os.environ", {"GH_TOKEN": "dummy"}):
                vm.check_sources([plugin], f_strict, strict_versions=False, require_visible=True)
        self.assertTrue(any("unresolved" in e for e in f_strict.errors))


if __name__ == "__main__":
    unittest.main()
