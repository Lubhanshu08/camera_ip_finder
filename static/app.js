const $ = id => document.getElementById(id);
let scanId = null, seen = new Set(), pollTimer, streamTimer, streamController, frameUrl;
async function api(path, data) {
  const response = await fetch(path, data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || 'Request failed.');
  return body;
}
function scanBusy(busy) { $('scan-button').disabled = busy; $('cancel').hidden = !busy; }
function endpoint(item) {
  const key = `${item.ip}:${item.port}`;
  if (seen.has(key)) return;
  if (!seen.size) $('results').replaceChildren();
  seen.add(key);
  const row = document.createElement('div'); row.className = 'endpoint';
  const info = document.createElement('div'), title = document.createElement('strong'), detail = document.createElement('small');
  title.textContent = key; detail.textContent = 'TCP open · camera not yet verified'; info.append(title, detail);
  const button = document.createElement('button'); button.textContent = 'Use IP';
  button.onclick = () => { $('camera-ip').value = item.ip; $('camera-port').value = [322,554,8554].includes(item.port) ? item.port : 554; $('protocol').value = item.port === 322 ? 'rtsps' : 'rtsp'; $('path').focus(); };
  row.append(info, button); $('results').append(row); $('result-count').textContent = seen.size;
}
async function poll() {
  try {
    const job = await api(`/api/scans/${scanId}`);
    job.results.forEach(endpoint);
    $('progress').max = job.total; $('progress').value = job.checked;
    $('count').textContent = `${job.checked} / ${job.total}`;
    $('scan-status').textContent = {running:'Scanning your network…', complete:'Scan complete', cancelled:'Scan stopped', failed:'Scan failed'}[job.status];
    if (job.status === 'running') pollTimer = setTimeout(poll, 500);
    else { scanBusy(false); if (!seen.size) $('results').textContent = 'No open ports found. Check the IP range, ports and network connection.'; }
  } catch (error) { $('scan-error').textContent = error.message; scanBusy(false); }
}
$('scan-form').onsubmit = async event => {
  event.preventDefault(); scanBusy(true); clearTimeout(pollTimer); $('scan-error').textContent = '';
  try {
    const result = await api('/api/scans', {range:$('range').value, ports:$('ports').value, timeout:Number($('timeout').value)});
    scanId = result.id; seen.clear(); $('results').textContent = 'Looking for reachable endpoints…'; $('result-count').textContent = '0'; await poll();
  } catch (error) { $('scan-error').textContent = error.message; scanBusy(false); }
};
$('cancel').onclick = async () => { try { await api(`/api/scans/${scanId}/cancel`, {}); } catch (error) { $('scan-error').textContent = error.message; } };
function disconnect() {
  clearTimeout(streamTimer);
  if (streamController) streamController.abort();
  streamController = null;
  if (frameUrl) URL.revokeObjectURL(frameUrl);
  frameUrl = null;
  $('stream').onload = null; $('stream').onerror = null;
  $('stream').removeAttribute('src'); $('stream').hidden = true; $('placeholder').hidden = false;
  $('live-view').classList.remove('is-live');
  $('stream-status').textContent = 'Disconnected'; $('disconnect').disabled = true; $('connect').disabled = false;
}
$('disconnect').onclick = disconnect;
document.querySelectorAll('[data-path]').forEach(button => button.onclick = () => {
  $('path').value = button.dataset.path;
  if (button.dataset.protocol) $('protocol').value = button.dataset.protocol;
  if (button.dataset.port) $('camera-port').value = button.dataset.port;
});
$('protocol').onchange = () => {
  if (['554', '322'].includes($('camera-port').value)) $('camera-port').value = $('protocol').value === 'rtsps' ? 322 : 554;
};
// Parse individual JPEGs so HTTP errors are readable and first-frame timing
// does not depend on a browser firing load for an endless multipart response.
async function showFrames(response, controller) {
  const reader = response.body.getReader();
  let pending = new Uint8Array(0);
  try {
    while (!controller.signal.aborted) {
      const {value, done} = await reader.read();
      if (done) throw new Error('Camera stream ended. Reconnect to try again.');
      const bytes = new Uint8Array(pending.length + value.length);
      bytes.set(pending); bytes.set(value, pending.length); pending = bytes;
      let start = -1, consumed = 0;
      for (let i = 0; i < pending.length - 1; i++) {
        if (start < 0 && pending[i] === 255 && pending[i + 1] === 216) start = i;
        if (start >= 0 && pending[i] === 255 && pending[i + 1] === 217) {
          if (controller.signal.aborted) return;
          const next = URL.createObjectURL(new Blob([pending.slice(start, i + 2)], {type:'image/jpeg'}));
          const previous = frameUrl; frameUrl = next; $('stream').src = next;
          if (previous) URL.revokeObjectURL(previous);
          clearTimeout(streamTimer);
          $('live-view').classList.add('is-live');
          $('stream-status').textContent = 'Live'; $('placeholder').hidden = true; $('stream').hidden = false;
          consumed = i + 2; start = -1; i++;
        }
      }
      pending = pending.slice(consumed);
      if (pending.length > 8 * 1024 * 1024) throw new Error('Invalid or oversized video frame received.');
    }
  } finally { await reader.cancel().catch(() => {}); }
}
$('stream-form').onsubmit = async event => {
  event.preventDefault(); disconnect(); $('stream-error').textContent = '';
  const controller = new AbortController(); streamController = controller;
  $('connect').disabled = true; $('disconnect').disabled = false; $('stream-status').textContent = 'Connecting...';
  streamTimer = setTimeout(() => {
    if (streamController !== controller) return;
    disconnect(); $('stream-error').textContent = 'No video received within 25 seconds. Check camera reachability, protocol and path.';
  }, 25000);
  try {
    const result = await api('/api/streams', {protocol:$('protocol').value, ip:$('camera-ip').value.trim(), port:Number($('camera-port').value), path:$('path').value, username:$('username').value, password:$('password').value});
    if (controller.signal.aborted) return;
    const response = await fetch(result.url, {signal:controller.signal});
    if (!response.ok) {
      const body = await response.json();
      throw new Error(body.error || `Playback failed (HTTP ${response.status}).`);
    }
    await showFrames(response, controller);
  } catch (error) {
    if (controller.signal.aborted || streamController !== controller) return;
    disconnect(); $('stream-error').textContent = error.message;
  }
};
api('/api/status').then(status => { $('ffmpeg').textContent = status.ffmpeg ? 'FFmpeg ready · up to 4 concurrent viewers' : 'FFmpeg is missing. Install it and add it to PATH to view streams.'; }).catch(() => $('ffmpeg').textContent = 'Unable to reach the local server.');

$('fullscreen').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await $('screen').requestFullscreen();
  } catch {
    $('stream-error').textContent = 'Fullscreen is unavailable in this browser.';
  }
};

// Gallery links contain connection settings only, never credentials.
const cameraSelection = new URLSearchParams(location.search);
for (const [parameter, id] of [['ip','camera-ip'], ['port','camera-port'], ['protocol','protocol'], ['path','path']]) {
  if (cameraSelection.has(parameter)) $(id).value = cameraSelection.get(parameter);
}
