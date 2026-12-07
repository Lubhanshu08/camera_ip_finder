import http.client
import json
import shutil
import socket
import threading
import time
import unittest
from unittest.mock import patch
import server


class PlaybackTests(unittest.TestCase):
    def test_error_messages_do_not_expose_credentials(self):
        for text, expected in [('401 Unauthorized', 'login'), ('404 Not Found', 'path'),
                               ('Connection refused', 'refused'), ('timed out', 'timed out'),
                               ('TLS error', 'TLS'), ('Option unrecognized', 'option')]:
            result = server.playback_error(text + ' rtsp://secret:password@host/path')
            self.assertIn(expected, result)
            self.assertNotIn('secret', result)
            self.assertNotIn('password@', result)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_real_ffmpeg_auth_failure_reaches_browser(self):
        camera = socket.socket()
        camera.bind(('127.0.0.1', 0))
        camera.listen()
        camera.settimeout(8)
        camera_port = camera.getsockname()[1]
        def serve_camera():
            try:
                # The first connection is the TCP preflight; the second is FFmpeg.
                for _ in range(2):
                    connection, _ = camera.accept()
                    with connection:
                        connection.settimeout(5)
                        request = connection.recv(8192)
                        if request:
                            connection.sendall(b'RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\nContent-Length: 0\r\n\r\n')
            finally:
                camera.close()
        thread = threading.Thread(target=serve_camera, daemon=True)
        thread.start()
        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        token = 'test-auth-failure'
        with server.lock:
            server.streams[token] = (f'rtsp://127.0.0.1:{camera_port}/test', time.monotonic() + 60)
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=25)
        try:
            connection.request('GET', '/api/streams/' + token)
            response = connection.getresponse()
            body = json.loads(response.read())
            self.assertEqual(response.status, 502)
            self.assertIn('401', body['error'])
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=8)
