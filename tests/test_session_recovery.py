import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from stockreview.server import make_server


class SessionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = make_server(0, Path(self.temp.name) / 'session.db')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def request(self, path, body=None, headers=None):
        request = Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response), dict(response.headers)

    def test_session_read_is_lightweight_and_not_cacheable(self):
        with patch('stockreview.knowledge.stats', side_effect=AssertionError('No corpus scan')):
            status, data, headers = self.request('/api/session')
        self.assertEqual(status, 200)
        self.assertEqual(data, {'token': self.server.app.token})
        self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_bootstrap_does_not_wait_for_full_corpus_statistics(self):
        with patch('stockreview.knowledge.stats', side_effect=AssertionError('Full statistics must be on demand')):
            status, data, _ = self.request('/api/bootstrap')
        self.assertEqual(status, 200)
        self.assertEqual(data['stats']['articles'], 0)
        self.assertEqual(data['stats']['cases'], 0)
        self.assertTrue(data['stats']['summary_only'])
        self.assertIn('reviews', data)
        self.assertIn('rules', data)

    def test_detailed_library_statistics_remain_available_on_demand(self):
        status, data, _ = self.request('/api/library/stats')
        self.assertEqual(status, 200)
        self.assertIn('themes', data)
        self.assertIn('sources', data)

    def test_expired_session_is_rejected_before_any_action(self):
        with patch.object(self.server.app.advisor, 'start', side_effect=AssertionError('No model action')):
            status, data, _ = self.request('/api/advisor/jobs', {'mode': 'creed'},
                                           {'X-StockReview-Token': 'old-session'})
        self.assertEqual(status, 403)
        self.assertEqual(data['code'], 'session_expired')
        self.assertEqual(self.server.app.records('advisor_jobs'), [])

    def test_session_rotation_rejects_old_token_and_accepts_current_token(self):
        old = self.server.app.token
        self.server.app.token = 'rotated-test-session'
        self.assertEqual(self.request('/api/session')[1]['token'], 'rotated-test-session')
        status, error, _ = self.request('/api/advisor/consent', {'enabled': True},
                                       {'X-StockReview-Token': old})
        self.assertEqual((status, error['code']), (403, 'session_expired'))
        self.assertIsNone(self.server.app.get('settings', 'advisor_consent'))
        status, _, _ = self.request('/api/advisor/consent', {'enabled': True},
                                    {'X-StockReview-Token': self.server.app.token})
        self.assertEqual(status, 200)

    def test_foreign_origin_and_host_never_request_session_refresh(self):
        status, error, _ = self.request('/api/advisor/jobs', {'mode': 'creed'},
                                       {'Origin': 'https://untrusted.example', 'X-StockReview-Token': 'old'})
        self.assertEqual(status, 403)
        self.assertNotIn('code', error)
        status, error, _ = self.request('/api/session', headers={'Host': 'untrusted.example'})
        self.assertEqual(status, 403)
        self.assertNotIn('token', error)


if __name__ == '__main__':
    unittest.main()
