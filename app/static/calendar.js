(function () {
  'use strict';

  var grid = document.getElementById('calGrid');
  if (!grid) return;

  var posts = JSON.parse(document.getElementById('calendar-data').textContent) || [];
  var title = document.getElementById('calTitle');
  var DOW = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  var MAX_CHIPS = 3;
  var ACTIVE = { scheduled: 1, publishing: 1, processing: 1 };

  var today = new Date();
  var view = new Date(today.getFullYear(), today.getMonth(), 1);

  // Групуємо пости за локальною датою браузера
  function key(d) {
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  var byDay = {};
  posts.forEach(function (p) {
    var d = new Date(p.at);
    if (isNaN(d.getTime())) return;
    (byDay[key(d)] = byDay[key(d)] || []).push({ post: p, date: d });
  });
  Object.keys(byDay).forEach(function (k) {
    byDay[k].sort(function (a, b) { return a.date - b.date; });
  });

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function render() {
    grid.textContent = '';
    title.textContent = view.toLocaleString([], { month: 'long', year: 'numeric' });

    DOW.forEach(function (d) { grid.appendChild(el('div', 'cal-dow', d)); });

    // Понеділок як перший день тижня
    var first = new Date(view.getFullYear(), view.getMonth(), 1);
    var offset = (first.getDay() + 6) % 7;
    var start = new Date(first.getFullYear(), first.getMonth(), 1 - offset);
    var todayKey = key(today);

    for (var i = 0; i < 42; i++) {
      var day = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
      var k = key(day);
      var cls = 'cal-day';
      if (day.getMonth() !== view.getMonth()) cls += ' other';
      if (k === todayKey) cls += ' today';
      if (i % 7 === 6) cls += ' last-col';
      var cell = el('div', cls);
      cell.appendChild(el('span', 'cal-num', String(day.getDate())));

      if (k >= todayKey) {
        var add = el('a', 'cal-add', '+');
        add.href = '/compose?date=' + k;
        add.setAttribute('data-open-composer', '');
        add.setAttribute('data-date', k);
        add.setAttribute('aria-label', 'Schedule a post on ' + k);
        cell.appendChild(add);
      }

      var items = byDay[k] || [];
      items.slice(0, MAX_CHIPS).forEach(function (it) {
        var time = it.date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        var label = it.post.caption || it.post.file || '(no caption)';
        var chip = el('a', 'cal-chip s-' + it.post.status, time + ' ' + label);
        chip.href = ACTIVE[it.post.status] ? '/dashboard' : '/history';
        if (it.post.status === 'scheduled') { chip.setAttribute('data-edit', it.post.id); chip.href = '#'; }
        chip.title = it.post.status + ': ' + label;
        cell.appendChild(chip);
      });
      if (items.length > MAX_CHIPS) {
        cell.appendChild(el('span', 'cal-more', '+' + (items.length - MAX_CHIPS) + ' more'));
      }
      grid.appendChild(cell);
    }
  }

  document.getElementById('calPrev').addEventListener('click', function () {
    view = new Date(view.getFullYear(), view.getMonth() - 1, 1); render();
  });
  document.getElementById('calNext').addEventListener('click', function () {
    view = new Date(view.getFullYear(), view.getMonth() + 1, 1); render();
  });
  document.getElementById('calToday').addEventListener('click', function () {
    view = new Date(today.getFullYear(), today.getMonth(), 1); render();
  });

  render();
})();
