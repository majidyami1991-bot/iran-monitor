import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

import collector
import content_intelligence as ci
import content_validator as cv
import ai_gateway as gw
import article_extract as ae


class TestFixes(unittest.TestCase):
    def test_sitemap_urlset_parsing(self):
        xml = b'''<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://www.brookings.edu/articles/middle-east-security-outlook/</loc>
            <lastmod>2026-11-28T15:33:26+00:00</lastmod>
          </url>
        </urlset>'''
        items, observed, rejected, meta = collector.parse(xml, 'sid-1', datetime.now(timezone.utc).isoformat())
        self.assertEqual(observed, 1)
        self.assertEqual(rejected, 0)
        self.assertEqual(items[0]['title'], 'Middle East Security Outlook')
        self.assertIsNone(items[0]['summary_text'])

    def test_waf_challenge_raises_waf_blocked(self):
        html = b'<html><head><script src="/_Incapsula_Resource?x=1"></script></head></html>'
        with self.assertRaises(ValueError) as ctx:
            collector.parse(html, 'sid-2', datetime.now(timezone.utc).isoformat())
        self.assertIn('waf_blocked', str(ctx.exception))

    def test_output_too_short_hard_fails(self):
        src = 'The ministry announced a major strategic defense agreement between three allied nations today.'
        res = cv.validate_translation(src, 'وزارت دفاع امروز')
        self.assertFalse(res.passed)
        self.assertIn('output_too_short', res.flags)

    def test_long_translation_chunking_and_fail_closed(self):
        p1 = ('First paragraph about regional security and defense coordination. ' * 12).strip()
        p2 = ('Second paragraph about naval exercises and radar modernization. ' * 12).strip()
        long_text = p1 + '\n\n' + p2
        chunks = ci._chunk_text(long_text, max_chars=900)
        self.assertGreaterEqual(len(chunks), 2)

        fake_gw = MagicMock()
        fake_gw.run.side_effect = [
            gw.GatewayResult(
                status='available', task_type='translation', prompt_version='v1',
                content_hash='h1', payload={'text': 'پاراگراف اول درباره امنیت منطقه‌ای و هماهنگی دفاعی.' * 6},
                provider='test', model='test', latency_ms=10, tokens_in=50, tokens_out=40,
            ),
            gw.GatewayResult(
                status='error', task_type='translation', prompt_version='v1',
                content_hash='h2', payload=None, error='output_truncated_num_predict',
                provider='test', model='test', latency_ms=10, tokens_in=50, tokens_out=40,
            ),
        ]
        res = ci.translate_to_persian(long_text, gateway=fake_gw)
        self.assertEqual(res['status'], 'error')
        self.assertIsNone(res['text'])
        self.assertEqual(res['error'], 'output_truncated_num_predict')

    def test_article_circuit_breaker_uses_article_scope(self):
        cb = ae.SourceCircuitBreaker()
        self.assertEqual(cb._extract_domain('https://www.realcleardefense.com/articles/123'), 'article:www.realcleardefense.com')
        cb.record_failure('https://www.realcleardefense.com/articles/123', 'http_403')
        cb.record_failure('https://www.realcleardefense.com/articles/123', 'http_403')
        cb.record_failure('https://www.realcleardefense.com/articles/123', 'http_403')
        blocked, reason = cb.is_blocked('https://www.realcleardefense.com/articles/456')
        self.assertTrue(blocked)
        self.assertIn('circuit_open:', reason)


if __name__ == '__main__':
    unittest.main()
