const updated = document.querySelector('#updated');
const sites = document.querySelector('#sites');
const events = document.querySelector('#incidents');
const enable = document.querySelector('#enable');
const dateFormat = new Intl.DateTimeFormat('tr-TR', { dateStyle: 'short', timeStyle: 'short' });
const started = Date.now() / 1000;
const notified = new Set();

function item(tag, content, className) {
  const result = document.createElement(tag);
  result.textContent = content;
  if (className) result.className = className;
  return result;
}

if (window.isSecureContext && 'Notification' in window) {
  enable.hidden = Notification.permission !== 'default';
  enable.addEventListener('click', async () => {
    await Notification.requestPermission();
    enable.hidden = Notification.permission !== 'default';
  });
}

async function refresh() {
  try {
    const response = await fetch('/api/status', { cache: 'no-store' });
    if (!response.ok) throw new Error('status');
    const data = await response.json();
    const timestamp = data.updated ? dateFormat.format(new Date(data.updated * 1000)) : 'bekleniyor';
    updated.textContent = data.stale ? 'İzleyiciden güncel bilgi alınamıyor' : data.role + ' · Son kontrol ' + timestamp;
    sites.replaceChildren(...data.sites.map(site => {
      const card = document.createElement('article');
      const list = document.createElement('ul');
      card.append(item('h2', site.name), list);
      site.checks.forEach(check => {
        const row = item('li', check.name + ' · ');
        row.append(item('span', check.ok === true ? 'Çalışıyor' : check.ok === false ? 'Sorun var' : 'Bekleniyor',
          'state ' + (check.ok === true ? 'ok' : check.ok === false ? 'bad' : 'pending')));
        if (check.detail) row.append(item('span', check.detail, 'detail'));
        list.append(row);
      });
      return card;
    }));
    events.replaceChildren(...data.events.map(event => {
      const row = item('li', event.site + ' · ' + event.title + ' · ');
      row.append(item('span', event.resolved ? 'Kapandı' : event.alert_at ? 'Uyarı' : 'Takipte',
        'state ' + (event.resolved ? 'ok' : event.alert_at ? 'bad' : 'pending')));
      const time = dateFormat.format(new Date(event.started * 1000));
      const elapsed = Math.max(0, Math.round(((event.resolved || Date.now() / 1000) - event.started) / 60));
      row.append(item('span', [time, elapsed + ' dk', event.escalation, event.detail].filter(Boolean).join(' · '), 'detail'));
      if (!event.resolved && event.alert_at >= started && !notified.has(event.id) &&
          'Notification' in window && Notification.permission === 'granted') {
        new Notification('Syroce · ' + event.site, { body: event.title, tag: event.id });
        notified.add(event.id);
      }
      return row;
    }));
    if (!data.events.length) events.append(item('li', 'Kayıtlı uyarı yok.', 'detail'));
  } catch {
    updated.textContent = 'Durum panosuna ulaşılamıyor';
  } finally {
    setTimeout(refresh, 15000);
  }
}

refresh();
