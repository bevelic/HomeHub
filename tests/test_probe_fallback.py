"""Synthetic public TLS handshake failures; no external requests."""
import http.client
import socket
import ssl
import unittest
from unittest.mock import MagicMock, patch

import collector


class PublicProbeTests(unittest.TestCase):
    def setUp(self):
        self.addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('1.1.1.1', 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443)),
        ]
        self.raw = [MagicMock(), MagicMock()]
        self.tls = MagicMock()
        self.context = MagicMock()
        self.context.wrap_socket.side_effect = [ConnectionResetError(), self.tls]
        self.connection = MagicMock()
        self.connection.getresponse.return_value.status = 302
        self.stack = []
        for target, kwargs in [
            ('PROBE_VIA', {'new': ''}),
            ('socket.getaddrinfo', {'return_value': self.addresses}),
            ('socket.socket', {'side_effect': self.raw}),
            ('ssl.create_default_context', {'return_value': self.context}),
            ('http.client.HTTPSConnection', {'return_value': self.connection}),
        ]:
            owner, _, attr = target.rpartition('.')
            obj = collector
            for part in owner.split('.') if owner else []:
                obj = getattr(obj, part)
            p = patch.object(obj, attr, **kwargs)
            self.stack.append(p)
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.stack)])

    def test_tls_reset_uses_next_address_before_one_get(self):
        result = collector.Prober.probe_once('https://public.example/path?q=1')
        self.assertTrue(result['ok'])
        self.raw[0].close.assert_called_once()
        self.raw[1].connect.assert_called_once_with(('8.8.8.8', 443))
        for call in self.context.wrap_socket.call_args_list:
            self.assertEqual(call.kwargs['server_hostname'], 'public.example')
        self.assertNotIn('check_hostname', self.context.__dict__)
        self.assertNotIn('verify_mode', self.context.__dict__)
        self.connection.request.assert_called_once_with('GET', '/path?q=1', headers={})
        self.connection.close.assert_called_once()
        self.tls.close.assert_not_called()
        collector.socket.getaddrinfo.assert_called_once()

    def test_certificate_error_stops_and_closes_socket(self):
        self.context.wrap_socket.side_effect = ssl.SSLCertVerificationError('untrusted')
        self.assertFalse(collector.Prober.probe_once('https://public.example/')['ok'])
        self.raw[0].close.assert_called_once()
        self.raw[1].connect.assert_not_called()
        self.connection.request.assert_not_called()

    def test_received_http_failure_does_not_retry(self):
        self.context.wrap_socket.side_effect = [self.tls]
        self.connection.getresponse.return_value.status = 503
        result = collector.Prober.probe_once('https://public.example/')
        self.assertEqual(result['code'], 503)
        self.assertFalse(result['ok'])
        self.raw[1].connect.assert_not_called()
        self.connection.request.assert_called_once()

    def test_error_after_get_does_not_replay(self):
        self.context.wrap_socket.side_effect = [self.tls]
        self.connection.getresponse.side_effect = ConnectionResetError()
        self.assertFalse(collector.Prober.probe_once('https://public.example/')['ok'])
        self.connection.request.assert_called_once()
        self.connection.close.assert_called_once()
        self.raw[1].connect.assert_not_called()

    def test_expired_budget_never_opens_socket(self):
        with patch.object(collector.time, 'monotonic', return_value=10):
            with self.assertRaises(TimeoutError):
                collector.connect_public_probe('public.example', None, 9)
        collector.socket.socket.assert_not_called()

    def test_timeout_consumes_shared_budget(self):
        clock = [0.0]
        def connect(_):
            clock[0] = 6.0
            raise TimeoutError()
        self.raw[0].connect.side_effect = connect
        with patch.object(collector.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(TimeoutError):
                collector.connect_public_probe('public.example', None, 5)
        self.raw[0].settimeout.assert_called_once_with(2.5)
        self.raw[0].close.assert_called_once()
        self.raw[1].connect.assert_not_called()

    def test_duplicate_addresses_and_limit(self):
        self.addresses[:] = [self.addresses[0]] * 3 + [self.addresses[1]]
        self.assertTrue(collector.Prober.probe_once('https://public.example/')['ok'])
        self.assertEqual(collector.socket.socket.call_count, 2)

    def test_private_address_keeps_legacy_transport(self):
        self.addresses[:] = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.1.2.3', 443))]
        self.assertTrue(collector.Prober.probe_once('https://internal.example/')['ok'])
        collector.socket.socket.assert_not_called()
        self.assertEqual(self.context.verify_mode, ssl.CERT_NONE)

    def test_explicit_upstream_keeps_legacy_transport(self):
        with patch.object(collector, 'PROBE_VIA', 'https://gateway.example:8443'):
            self.assertTrue(collector.Prober.probe_once('https://public.example/')['ok'])
        collector.socket.getaddrinfo.assert_not_called()
        self.assertEqual(self.context.verify_mode, ssl.CERT_NONE)

    def test_maximum_four_different_addresses(self):
        self.addresses[:] = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (f'8.8.8.{i}', 443)) for i in range(1, 7)]
        collector.socket.socket.side_effect = lambda *args: MagicMock()
        self.context.wrap_socket.side_effect = ConnectionResetError()
        self.assertFalse(collector.Prober.probe_once('https://public.example/')['ok'])
        self.assertEqual(collector.socket.socket.call_count, 4)
        self.connection.request.assert_not_called()

    def test_tls_finishes_after_budget_closes_both_sockets(self):
        clock = [0.0]
        def wrap(*args, **kwargs):
            clock[0] = 6.0
            return self.tls
        self.context.wrap_socket.side_effect = wrap
        with patch.object(collector.time, 'monotonic', side_effect=lambda: clock[0]):
            with self.assertRaises(TimeoutError):
                collector.connect_public_probe('public.example', None, 5)
        self.raw[0].close.assert_called_once()
        self.tls.close.assert_called_once()
        self.connection.request.assert_not_called()
