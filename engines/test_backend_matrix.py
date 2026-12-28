"""Offline contract probe. The two HTTP roles use a local double, no model."""
import unittest

from engines.test_http_vendor import FakeVendor, read_wav
from engines.base import EngineInputError, SynthesisRequest, TtsEngine
from engines.http_vendor import HttpVendorEngine
from engines.mock import MockEngine


class BackendMatrix(unittest.TestCase):
    def test_shared_contract(self):
        vendor = FakeVendor()
        self.addCleanup(vendor.close)
        for engine in (MockEngine(), HttpVendorEngine(vendor.base_url, engine_id="local-stub"),
                       HttpVendorEngine(vendor.base_url, engine_id="managed-stub")):
            with self.subTest(engine=engine.engine_id):
                self.assertIsInstance(engine, TtsEngine)
                self.assertTrue(engine.health()["ok"])
                caps = engine.capabilities()
                self.assertIn(caps["default_style"], caps["styles"])
                audio = read_wav(engine.synthesize(SynthesisRequest(text="안녕하세요")))
                self.assertGreater(audio["frames"], 0)
                self.assertTrue(any(audio["samples"]))
                with self.assertRaises(EngineInputError):
                    engine.synthesize(SynthesisRequest(text=" "))
