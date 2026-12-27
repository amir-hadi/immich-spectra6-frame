const $ = id => document.getElementById(id);
let selected, preview, mode;

async function request(path, changes) {
  const response = await fetch(path, changes && {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(changes)
  });
  if (response.status === 401) {
    $('schedule').hidden = $('editor').hidden = $('logout').hidden = true;
    $('signin').hidden = false;
    throw new Error(location.search.includes('login=error')
      ? 'Anmeldung fehlgeschlagen. Bitte prüfe deine Adminrechte und versuche es erneut.' : '');
  }
  if (response.status === 404) throw new Error('Das Foto ist nicht mehr verfügbar. Bitte lade die Seite neu.');
  if (!response.ok) throw new Error('Der Bilddienst ist gerade nicht erreichbar. Bitte versuche es erneut.');
  if (response.status !== 204) return response.json();
}

async function run(action) {
  $('error').textContent = '';
  try {
    await action();
  } catch (error) {
    $('error').textContent = error.message;
    if (error.message) $('error').scrollIntoView({block: 'nearest'});
  } finally {
    $('loading').hidden = true;
  }
}

function show(id) {
  if (id && preview !== id) $('preview').src = '/photos/' + encodeURIComponent(id);
  preview = id;
  for (const thumb of $('strip').children) {
    thumb.setAttribute('aria-pressed', thumb.dataset.id === id);
  }
  $('select').disabled = !id || id === selected || $('cancel').disabled;
  $('select').textContent = id && id === selected ? 'Vorgemerkt' : selected ? 'Vormerkung ändern' : 'Foto vormerken';
  $('cancel').hidden = !selected;
}

function schedule(timestamp) {
  $('remaining').textContent = '';
  if (!timestamp) {
    $('estimate').textContent = 'Warte auf den Rahmen …';
    return;
  }
  const now = new Date();
  const next = new Date(Math.round(timestamp / 60) * 60000);
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  const day = next.toDateString() === now.toDateString() ? 'Heute'
    : next.toDateString() === tomorrow.toDateString() ? 'Morgen'
    : next.toLocaleDateString('de-DE', {day: 'numeric', month: 'long'});
  const clock = next.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
  const minutes = Math.round((timestamp * 1000 - now) / 60000);
  $('estimate').textContent = day + ' gegen ' + clock + ' Uhr';
  if (minutes < 60) $('remaining').textContent = minutes > 0 ? 'in ' + minutes + ' Min.' : 'in Kürze';
}

function status(data) {
  schedule(data.next_change);
  selected = data.selected;
  $('message').textContent = !selected ? 'Zufallsauswahl aktiv.' : data.crc
    ? 'Foto gesendet. Die Bestätigung folgt beim nächsten Aufwachen.'
    : 'Ein Foto ist für den nächsten Wechsel vorgemerkt.';
}

async function refreshSchedule() {
  if (document.hidden || $('editor').hidden || $('cancel').disabled || $('save').disabled) return;
  try {
    const data = await request('/gallery/status');
    if (!$('strip').children.length) return schedule(data.next_change);
    const changed = selected !== data.selected;
    status(data);
    if (changed) show(preview);
  } catch {
    $('estimate').textContent = 'Zeit gerade nicht verfügbar';
    $('remaining').textContent = '';
  }
}

async function choose(id) {
  $('select').disabled = $('cancel').disabled = true;
  try {
    status(await request('/gallery', {selected: id}));
  } finally {
    $('cancel').disabled = false;
    show(preview);
  }
}

function timing() {
  $('saved').textContent = '';
  const minutes = $('minutes').valueAsNumber, check = $('check').valueAsNumber;
  $('hint').textContent = !$('timing').checkValidity() ? 'Bitte je 5 bis 43.200 Minuten eingeben.'
    : mode !== 'dev' ? 'Zusätzliche Checks sind nur im Entwicklungsmodus aktiv.'
    : check >= minutes ? 'Der Rahmen prüft bei jedem Bildwechsel auch auf Wartung.'
    : 'Beim Wartungscheck bleibt das Bild stehen, sofern kein Wechsel ansteht.';
}

$('timing').oninput = timing;
$('timing').onsubmit = event => {
  event.preventDefault();
  run(async () => {
    $('save').disabled = true;
    try {
      const data = await request('/gallery', {minutes: $('minutes').valueAsNumber, check: $('check').valueAsNumber});
      schedule(data.next_change);
      $('saved').textContent = 'Gespeichert. Gilt ab dem nächsten Aufwachen.';
    } finally {
      $('save').disabled = false;
    }
  });
};
$('select').onclick = () => run(() => choose(preview));
$('cancel').onclick = () => run(() => choose(null));
$('logout').onclick = () => run(async () => {
  await request('/logout', {});
  location.replace('/');
});

run(async () => {
  const data = await request('/gallery');
  status(data);
  mode = data.mode;
  $('minutes').value = data.minutes;
  $('check').value = data.check;
  $('check').disabled = mode !== 'dev';
  timing();
  const ids = data.ids;
  $('count').textContent = ids.length === 1 ? '1 Foto' : ids.length + ' Fotos';
  for (const [index, id] of ids.entries()) {
    const button = document.createElement('button');
    button.className = 'thumb';
    button.dataset.id = id;
    button.setAttribute('aria-label', 'Foto ' + (index + 1));
    button.onclick = () => show(id);
    const img = document.createElement('img');
    img.loading = 'lazy';
    img.alt = '';
    img.src = '/photos/' + encodeURIComponent(id);
    img.onerror = () => { button.disabled = true; img.alt = 'Nicht verfügbar'; };
    button.append(img);
    $('strip').append(button);
  }
  $('sample').hidden = $('select').hidden = !ids.length;
  if (!ids.length) $('message').textContent = 'Dieses Album enthält noch keine Hochkantfotos.';
  show(ids.includes(selected) ? selected : ids[0]);
  $('schedule').hidden = $('editor').hidden = $('logout').hidden = false;
  setInterval(refreshSchedule, 30000);
  document.addEventListener('visibilitychange', refreshSchedule);
  $('strip').querySelector('[aria-pressed=true]')?.scrollIntoView({block: 'nearest', inline: 'nearest'});
});
