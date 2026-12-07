import threading
import unittest
from unittest.mock import patch
import socket
import server


class ValidationTests(unittest.TestCase):
    def test_supported_ranges(self):
        self.assertEqual(server.targets('192.168.1.0/30'), ['192.168.1.1', '192.168.1.2'])
        self.assertEqual(server.targets('10.0.0.1-10.0.0.2'), ['10.0.0.1', '10.0.0.2'])
        self.assertEqual(server.targets('172.16.2.3'), ['172.16.2.3'])

    def test_reject_public_loopback_and_oversized_ranges(self):
        for value in ['8.8.8.8', '127.0.0.1', '169.254.169.254', '::1', '10.0.0.0/8', '10.0.0.2-10.0.0.1', '192.168.255.255-192.169.0.1']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                server.targets(value)

    def test_stream_protocol_paths_and_credentials(self):
        for path in ['/ch01.264?dev=1', '/ch01.264', '/avstream/channel=1/stream=0.sdp', '/ch01_sub.26', '/ch01_sub.264']:
            data = {'ip': '192.168.1.10', 'port': 554, 'path': path,
                    'username': 'test', 'password': 'example@password'}
            self.assertEqual(server.stream_url(data), f'rtsp://test:example%40password@192.168.1.10:554{path}')
        data.update(ip='100.81.66.132', port=322, protocol='rtsps')
        self.assertTrue(server.stream_url(data).startswith('rtsps://test:example%40password@100.81.66.132:322/'))
        with self.assertRaises(ValueError):
            server.targets('100.81.66.132')

    def test_invalid_streams(self):
        base = {'ip': '192.168.1.10', 'port': 554, 'path': '/ch01.264'}
        for change in [{'protocol': 'https'}, {'ip': '8.8.8.8'}, {'ip': '127.0.0.1'},
                       {'port': 0}, {'path': '/bad path'}, {'path': '/bad#fragment'},
                       {'path': 'missing-slash'}, {'path': '/bad' + chr(92)}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                server.stream_url(base | change)

    def test_ports(self):
        self.assertEqual(server.ports('554,80,554'), [80, 554])
        for value in ['0', '65536', '', 'abc', ','.join(str(i) for i in range(1,18))]:
            with self.assertRaises(ValueError):
                server.ports(value)

    def test_real_tcp_probe(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertEqual(server.probe('127.0.0.1', port, .2, threading.Event())['port'], port)
        self.assertIsNone(server.probe('127.0.0.1', port, .2, threading.Event()))

    def test_cancelled_probe(self):
        cancel = threading.Event(); cancel.set()
        with patch('server.socket.create_connection') as connect:
            self.assertIsNone(server.probe('10.0.0.1', 554, .2, cancel))
            connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
