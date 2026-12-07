"""Local camera discovery and RTSP viewer. Python 3.10+, FFmpeg."""
from collections import deque
import concurrent.futures
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).parent / 'static'
NETWORKS = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
jobs, streams = {}, {}
capture_jobs = {}
lock = threading.Lock()
stream_slots = threading.BoundedSemaphore(4)


def private_ip(value, allow_shared=False):
    address = ipaddress.ip_address(value)
    allowed = NETWORKS + ([ipaddress.ip_network('100.64.0.0/10')] if allow_shared else [])
    if address.version != 4 or not any(address in n for n in allowed):
        raise ValueError('Use a private IPv4 address (10.x, 172.16–31.x, or 192.168.x).')
    return str(address)


def targets(value):
    value = value.strip()
    if '/' in value:
        network = ipaddress.ip_network(value, strict=False)
        if network.num_addresses > 1024:
            raise ValueError('Choose a range containing at most 1,024 addresses.')
        values = list(network.hosts())
    elif '-' in value:
        first, last = [ipaddress.ip_address(v.strip()) for v in value.split('-', 1)]
        if first.version != 4 or last.version != 4 or not 0 <= int(last) - int(first) < 1024:
            raise ValueError('Use an ascending IPv4 range of at most 1,024 addresses.')
        values = [ipaddress.ip_address(i) for i in range(int(first), int(last) + 1)]
    else:
        values = [value]
    return [private_ip(str(v)) for v in values]


def ports(value):
    result = sorted(set(int(p.strip()) for p in value.split(',')))
    if not result or len(result) > 16 or any(not 1 <= p <= 65535 for p in result):
        raise ValueError('Enter up to 16 comma-separated ports between 1 and 65535.')
    return result


def probe(address, port, timeout, cancel):
    if cancel.is_set():
        return None
    try:
        with socket.create_connection((address, port), timeout):
            return {'ip': address, 'port': port}
    except OSError:
        return None


def scan(job, addresses, selected_ports, timeout):
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
            futures = [pool.submit(probe, a, p, timeout, job['cancel']) for a in addresses for p in selected_ports]
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                with lock:
                    job['checked'] += 1
                    if result:
                        job['results'].append(result)
        with lock:
            job['status'] = 'cancelled' if job['cancel'].is_set() else 'complete'
    except Exception:
        with lock:
            job['status'] = 'failed'


def stream_url(data):
    address = private_ip(data['ip'], allow_shared=True)
    protocol = data.get('protocol', 'rtsp')
    if protocol not in ('rtsp', 'rtsps'):
        raise ValueError('Select RTSP or RTSPS.')
    port = int(data['port'])
    if not 1 <= port <= 65535:
        raise ValueError('Invalid stream port.')
    path = data.get('path', '/').strip()
    if not path.startswith('/') or any(c.isspace() or ord(c) < 32 or c in '#\\' for c in path):
        raise ValueError('Invalid stream path.')
    user, password = data.get('username', ''), data.get('password', '')
    auth = f'{quote(user, safe="")}:{quote(password, safe="")}@' if user else ''
    return f'{protocol}://{auth}{address}:{port}{path}'


def playback_error(details):
    text = details.lower()
    if '401' in text or 'unauthorized' in text:
        return 'Camera rejected the login (401). Check username and actual password; use @ rather than %40 in the password field.'
    if '403' in text or 'forbidden' in text:
        return 'Camera denied access (403). Check this account has permission to view the stream.'
    if '404' in text or 'stream not found' in text:
        return 'Camera could not find the stream (404). Check the exact path for this camera model.'
    if '461' in text or 'unsupported transport' in text:
        return 'Camera rejected TCP streaming. Enable RTSP over TCP in the camera settings.'
    if 'refused' in text:
        return 'Connection refused. Check the camera port and that RTSP is enabled.'
    if 'timed out' in text or 'timeout' in text or 'unreachable' in text or 'no route' in text:
        return 'Camera connection timed out or is unreachable. Check the IP, port, camera power and LAN/VPN connection.'
    if 'tls' in text or 'ssl' in text or 'certificate' in text:
        return 'TLS connection failed. Check that this port supports RTSPS and that the camera TLS settings are compatible.'
    if 'option' in text and ('not found' in text or 'unrecognized' in text):
        return 'FFmpeg rejected a playback option. Check the installed FFmpeg version.'
    return 'FFmpeg could not decode this stream. Check the RTSP/RTSPS protocol, camera path and video encoding.'


def capture_targets(prefix):
    prefix = prefix.strip().rstrip('.')
    parts = prefix.split('.')
    if len(parts) != 3:
        raise ValueError('Enter the first three IP octets, for example 192.168.20.')
    return [private_ip(f'{prefix}.{host}') for host in range(1, 256)]


def capture_frame(url, cancel):
    process = subprocess.Popen([
        shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error',
        '-rtsp_transport', 'tcp', '-timeout', '8000000', '-i', url,
        '-an', '-frames:v', '1', '-vf', "scale='min(640,iw)':-2",
        '-q:v', '6', '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1'
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    deadline = time.monotonic() + 15
    try:
        while True:
            if cancel.is_set() or time.monotonic() >= deadline:
                process.kill()
                process.communicate()
                return None, 'Capture cancelled.' if cancel.is_set() else 'Timed out waiting for a video frame.'
            try:
                output, errors = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode == 0 and output.startswith(b'\xff\xd8') and output.endswith(b'\xff\xd9'):
            if len(output) > 512 * 1024:
                return None, 'Snapshot exceeds the thumbnail size limit.'
            return output, None
        return None, playback_error(errors.decode('utf-8', errors='replace'))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()


def capture_address(address, selected_ports, settings, cancel):
    result = {'ip': address, 'status': 'unreachable', 'error': 'No selected port is reachable.'}
    for port in selected_ports:
        if cancel.is_set():
            return None, None
        if not probe(address, port, 0.6, cancel):
            continue
        result.update(port=port, protocol=settings['protocol'], path=settings['path'], status='failed')
        picture, error = capture_frame(stream_url(dict(settings, ip=address, port=port)), cancel)
        if picture:
            result.update(status='captured', captured_at=time.time(), error=None)
            return result, picture
        result['error'] = error
        # Avoid repeating a rejected login against other ports on the same device.
        if '401' in error or '403' in error:
            break
    return result, None


def capture_network(job, addresses, selected_ports, settings):
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            pending = {pool.submit(capture_address, address, selected_ports, settings, job['cancel']): address for address in addresses}
            for future in concurrent.futures.as_completed(pending):
                if job['cancel'].is_set():
                    for queued in pending:
                        queued.cancel()
                if future.cancelled():
                    continue
                try:
                    result, picture = future.result()
                except Exception:
                    result, picture = {'ip': pending[future], 'status': 'failed', 'error': 'Unable to capture this camera.'}, None
                if result is None:
                    continue
                with lock:
                    job['checked'] += 1
                    if picture:
                        if job['image_bytes'] + len(picture) > 64 * 1024 * 1024:
                            result.update(status='failed', error='Snapshot memory limit reached. Start a new scan.')
                        else:
                            job['images'][result['ip']] = picture
                            job['image_bytes'] += len(picture)
                            job['captured'] += 1
                    job['results'].append(result)
        with lock:
            job['status'] = 'cancelled' if job['cancel'].is_set() else 'complete'
    except Exception:
        with lock:
            job['status'] = 'failed'
    finally:
        settings.clear()  # Do not retain the shared credentials after this job.


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *args):
        pass  # Do not log camera credentials or stream tokens.

    def reply(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def trusted(self):
        expected = f'127.0.0.1:{self.server.server_port}'
        return self.headers.get('Host') == expected and self.headers.get('Origin', f'http://{expected}') == f'http://{expected}'

    def do_GET(self):
        if not self.trusted():
            return self.reply({'error': 'Open this application using its 127.0.0.1 address.'}, 403)
        path = urlsplit(self.path).path
        if path == '/api/status':
            return self.reply({'ffmpeg': bool(shutil.which('ffmpeg'))})
        if path.startswith('/api/captures/'):
            parts = path.strip('/').split('/')
            with lock:
                job = capture_jobs.get(parts[2]) if len(parts) >= 3 else None
                if not job:
                    return self.reply({'error': 'Snapshot scan expired. Start a new scan.'}, 404)
                if len(parts) == 5 and parts[3] == 'images':
                    picture = job['images'].get(parts[4])
                    if not picture:
                        return self.reply({'error': 'Snapshot not found.'}, 404)
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/jpeg')
                    self.send_header('Content-Length', str(len(picture)))
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    self.wfile.write(picture)
                    return
                result = {key: job[key] for key in ('status', 'checked', 'total', 'captured')}
                result['results'] = list(job['results'])
            return self.reply(result)
        if path.startswith('/api/scans/'):
            with lock:
                job = jobs.get(path.rsplit('/', 1)[-1])
                data = {k: v for k, v in job.items() if k != 'cancel'} if job else None
            return self.reply(data or {'error': 'Scan not found.'}, 200 if data else 404)
        if path.startswith('/api/streams/'):
            return self.stream(path.rsplit('/', 1)[-1])
        files = {'/cameras': ('cameras.html', 'text/html'), '/cameras.js': ('cameras.js', 'text/javascript'), '/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css'), '/chevron.svg': ('chevron.svg', 'image/svg+xml')}
        if path not in files:
            return self.reply({'error': 'Not found.'}, 404)
        name, content_type = files[path]
        body = (ROOT / name).read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', content_type + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.trusted() or self.headers.get('Content-Type') != 'application/json':
            return self.reply({'error': 'Same-origin JSON requests required.'}, 403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192:
                raise ValueError('Invalid request size.')
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError('Expected a JSON object.')
            if self.path == '/api/captures':
                if not shutil.which('ffmpeg'):
                    return self.reply({'error': 'FFmpeg is required for snapshots.'}, 400)
                addresses = capture_targets(data['subnet'])
                selected = ports(data['ports'])
                if len(selected) > 4:
                    return self.reply({'error': 'Choose up to four stream ports.'}, 400)
                settings = {key: data.get(key, '') for key in ('protocol', 'path', 'username', 'password')}
                stream_url(dict(settings, ip=addresses[0], port=selected[0]))
                with lock:
                    if any(job['status'] == 'running' for job in capture_jobs.values()):
                        return self.reply({'error': 'A camera capture scan is already running.'}, 409)
                    capture_jobs.clear()
                    key = secrets.token_urlsafe(16)
                    job = {'status': 'running', 'checked': 0, 'total': len(addresses), 'captured': 0,
                           'results': [], 'images': {}, 'image_bytes': 0, 'cancel': threading.Event()}
                    capture_jobs[key] = job
                threading.Thread(target=capture_network, args=(job, addresses, selected, settings), daemon=True).start()
                return self.reply({'id': key}, 202)
            if self.path.startswith('/api/captures/') and self.path.endswith('/cancel'):
                with lock:
                    job = capture_jobs.get(self.path.split('/')[3])
                    if job:
                        job['cancel'].set()
                return self.reply({'ok': bool(job)})
            if self.path == '/api/scans':
                addresses, selected = targets(data['range']), ports(data['ports'])
                timeout = float(data.get('timeout', 0.6))
                if not 0.1 <= timeout <= 3:
                    raise ValueError('Timeout must be between 0.1 and 3 seconds.')
                with lock:
                    if any(j['status'] == 'running' for j in jobs.values()):
                        return self.reply({'error': 'A scan is already running.'}, 409)
                    jobs.clear()
                    key = secrets.token_urlsafe(16)
                    job = {'status': 'running', 'checked': 0, 'total': len(addresses) * len(selected), 'results': [], 'cancel': threading.Event()}
                    jobs[key] = job
                threading.Thread(target=scan, args=(job, addresses, selected, timeout), daemon=True).start()
                return self.reply({'id': key}, 202)
            if self.path.endswith('/cancel') and self.path.startswith('/api/scans/'):
                with lock:
                    job = jobs.get(self.path.split('/')[3])
                    if job:
                        job['cancel'].set()
                return self.reply({'ok': bool(job)})
            if self.path == '/api/streams':
                if not shutil.which('ffmpeg'):
                    raise ValueError('Install FFmpeg and add it to PATH, then restart the app.')
                url = stream_url(data)
                token = secrets.token_urlsafe(24)
                with lock:
                    for old in list(streams):
                        if streams[old][1] < time.monotonic():
                            del streams[old]
                    if len(streams) >= 32:
                        raise ValueError('Too many pending streams; try again in a minute.')
                    streams[token] = (url, time.monotonic() + 60)
                return self.reply({'url': '/api/streams/' + token})
            return self.reply({'error': 'Not found.'}, 404)
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply({'error': 'Invalid input. Check the IP address, port, protocol and stream path. Enter a path starting with / without spaces or backslashes.'}, 400)

    def stream(self, token):
        with lock:
            entry = streams.pop(token, None)
        if not entry or entry[1] < time.monotonic():
            return self.reply({'error': 'Stream session expired. Connect again.'}, 404)
        if not stream_slots.acquire(blocking=False):
            return self.reply({'error': 'Four streams are already active.'}, 429)
        process = None
        watchdog = None
        reader = None
        errors = deque(maxlen=40)
        try:
            target = urlsplit(entry[0])
            try:
                with socket.create_connection((target.hostname, target.port), timeout=3):
                    pass
            except OSError as exc:
                return self.reply({'error': playback_error(str(exc))}, 502)
            process = subprocess.Popen([
                shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error',
                '-rtsp_transport', 'tcp', '-timeout', '10000000', '-i', entry[0],
                '-an', '-vf', "fps=30,scale='min(1280,iw)':-2", '-q:v', '5',
                '-f', 'mpjpeg', '-boundary_tag', 'frame', 'pipe:1'
            ], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            def collect_errors():
                while True:
                    line = process.stderr.readline(2048)
                    if not line:
                        break
                    errors.append(line.decode('utf-8', errors='replace'))
            reader = threading.Thread(target=collect_errors, daemon=True)
            reader.start()
            def startup_timeout():
                if process.poll() is None:
                    errors.append('Startup timeout')
                    process.kill()
            watchdog = threading.Timer(18, startup_timeout)
            watchdog.start()
            chunk = process.stdout.read1(65536)
            if not chunk:
                process.wait()
                reader.join(timeout=1)
                return self.reply({'error': playback_error(''.join(errors))}, 502)
            watchdog.cancel()
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            while chunk:
                self.wfile.write(chunk)
                self.wfile.flush()
                chunk = process.stdout.read1(65536)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if watchdog:
                watchdog.cancel()
            if process:
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()
                if reader:
                    reader.join(timeout=1)
                process.stderr.close()
            stream_slots.release()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'Camera Finder: http://127.0.0.1:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
