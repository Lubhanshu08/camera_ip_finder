const $ = id => document.getElementById(id);
let jobId = null, timer, records = new Map();
async function api(path, data) {
  const response = await fetch(path, data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed.');
  return result;
}
function busy(value) {
  $('capture-start').disabled = value;
  $('capture-stop').disabled = !value;
}
function remember(id) { try { sessionStorage.setItem('capture-job', id); } catch {} }
function restore() { try { return sessionStorage.getItem('capture-job'); } catch { return null; } }
function filterCards() {
  const query = $('camera-filter').value.trim();
  let visible = 0;
  for (const [ip, entry] of records) {
    entry.card.hidden = !ip.includes(query) || (entry.result.status !== 'captured' && !$('show-failed').checked);
    if (!entry.card.hidden) visible++;
  }
  $('capture-empty').hidden = visible > 0;
  if (records.size) $('capture-empty').textContent = 'No snapshots match this view. Enable unsuccessful addresses to inspect connection errors.';
}
function addCard(result) {
  if (records.has(result.ip)) return;
  const card = document.createElement('article'); card.className = 'panel contact-card';
  card.style.order = Number(result.ip.split('.').pop());
  const imageUrl = `/api/captures/${jobId}/images/${result.ip}`;
  if (result.status === 'captured') {
    const preview = document.createElement('button'); preview.type = 'button'; preview.className = 'snapshot-preview';
    preview.setAttribute('aria-label', `Enlarge snapshot from ${result.ip}`);
    const image = document.createElement('img'); image.src = imageUrl; image.loading = 'lazy'; image.alt = `Snapshot from camera ${result.ip}`;
    preview.append(image); preview.onclick = () => {
      $('snapshot-title').textContent = `${result.ip}:${result.port}`;
      $('snapshot-image').src = imageUrl;
      $('snapshot-time').textContent = `Captured ${new Date(result.captured_at * 1000).toLocaleString()}`;
      $('snapshot-download').href = imageUrl; $('snapshot-download').download = `camera-${result.ip}.jpg`;
      $('snapshot-dialog').showModal();
    };
    card.append(preview);
  }
  const content = document.createElement('div'); content.className = 'contact-card-content';
  const title = document.createElement('h3'); title.textContent = result.ip;
  const description = document.createElement('p'); description.className = 'hint';
  description.textContent = result.status === 'captured' ? `${result.protocol.toUpperCase()} / Port ${result.port} / ${new Date(result.captured_at * 1000).toLocaleTimeString()}` : result.error;
  content.append(title, description);
  if (result.port) {
    const link = document.createElement('a'); link.className = 'button secondary'; link.textContent = 'Open live viewer';
    const query = new URLSearchParams({ip:result.ip, port:result.port, protocol:result.protocol, path:result.path});
    link.href = `/?${query}#connection`; link.target = '_blank'; link.rel = 'noopener'; content.append(link);
    const note = document.createElement('p'); note.className = 'hint'; note.textContent = 'Enter credentials in the live viewer.'; content.append(note);
  }
  card.append(content); $('contact-grid').append(card); records.set(result.ip, {card, result});
}
async function poll() {
  clearTimeout(timer);
  try {
    const job = await api(`/api/captures/${jobId}`);
    $('capture-resume').hidden = true;
    job.results.forEach(addCard); filterCards();
    $('capture-progress').value = job.checked;
    $('capture-count').textContent = `${job.checked} / ${job.total} addresses checked`;
    $('captured-count').textContent = job.captured;
    $('failure-count').textContent = `${job.checked - job.captured} without a snapshot`;
    $('capture-status').textContent = {running:'Scanning and capturing camera frames...', complete:'Scan complete', cancelled:'Scan stopped. Captured frames are still available.', failed:'Scan failed. Captured frames are still available.'}[job.status];
    busy(job.status === 'running');
    if (job.status === 'running') timer = setTimeout(poll, 1000);
  } catch (error) {
    $('capture-error').textContent = error.message;
    $('capture-resume').hidden = false;
    // Keep Stop available because a failed poll does not mean the job stopped.
    $('capture-start').disabled = false;
  }
}
$('capture-form').onsubmit = async event => {
  event.preventDefault(); $('capture-error').textContent = ''; busy(true);
  try {
    const job = await api('/api/captures', {subnet:$('subnet').value, ports:$('capture-ports').value, protocol:$('capture-protocol').value, path:$('capture-path').value, username:$('capture-user').value, password:$('capture-password').value});
    clearTimeout(timer); jobId = job.id; remember(jobId); records.clear(); $('contact-grid').replaceChildren();
    $('snapshot-dialog').close(); $('snapshot-image').removeAttribute('src');
    $('capture-empty').textContent = 'Looking for cameras. Snapshots will appear as each stream responds.';
    $('capture-password').value = ''; await poll();
  } catch (error) { $('capture-error').textContent = error.message; busy(false); }
};
$('capture-stop').onclick = async () => {
  try { await api(`/api/captures/${jobId}/cancel`, {}); $('capture-status').textContent = 'Stopping capture workers...'; await poll(); }
  catch (error) { $('capture-error').textContent = error.message; }
};
$('capture-resume').onclick = poll;
$('show-failed').onchange = filterCards; $('camera-filter').oninput = filterCards;
$('snapshot-close').onclick = () => $('snapshot-dialog').close();
document.querySelectorAll('[data-path]').forEach(button => button.onclick = () => $('capture-path').value = button.dataset.path);
$('capture-protocol').onchange = () => {
  if (['554', '322'].includes($('capture-ports').value.trim())) $('capture-ports').value = $('capture-protocol').value === 'rtsps' ? '322' : '554';
};
jobId = restore(); if (jobId) poll();
