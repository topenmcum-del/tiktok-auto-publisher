(function () {
  'use strict';

  var toggle = document.getElementById('navToggle');
  var nav = document.getElementById('mainNav');

  function closeMenu() {
    if (!nav || !toggle) return;
    nav.classList.remove('open');
    toggle.setAttribute('aria-expanded', 'false');
  }

  if (toggle && nav) {
    toggle.addEventListener('click', function () {
      var open = nav.classList.toggle('open');
      toggle.setAttribute('aria-expanded', String(open));
    });
    document.addEventListener('click', function (e) {
      if (!nav.contains(e.target) && !toggle.contains(e.target)) closeMenu();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeMenu();
    });
  }


  // Бічна панель на мобільних
  var sideToggle = document.getElementById('sideToggle');
  var sidebar = document.getElementById('sidebar');
  if (sideToggle && sidebar) {
    sideToggle.addEventListener('click', function () {
      var open = sidebar.classList.toggle('open');
      sideToggle.setAttribute('aria-expanded', String(open));
    });
    document.addEventListener('click', function (e) {
      if (sidebar.classList.contains('open') && !sidebar.contains(e.target) && !sideToggle.contains(e.target)) {
        sidebar.classList.remove('open');
        sideToggle.setAttribute('aria-expanded', 'false');
      }
    });
  }

  // Копіювання email на сторінці контактів
  var copyBtn = document.getElementById('copyEmail');
  if (copyBtn) {
    copyBtn.addEventListener('click', function () {
      var email = copyBtn.getAttribute('data-email') || '';
      var done = function () {
        copyBtn.textContent = 'Copied!';
        setTimeout(function () { copyBtn.textContent = 'Copy'; }, 1800);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(email).then(done, function () {});
      }
    });
  }


  // Аватарки з TikTok мають посилання з обмеженим строком дії: якщо не завантажилась, показуємо літеру
  var avatars = document.querySelectorAll('img.avatar');
  Array.prototype.forEach.call(avatars, function (img) {
    function fallback() {
      var span = document.createElement('span');
      span.className = 'avatar avatar-fallback';
      span.setAttribute('aria-hidden', 'true');
      span.textContent = img.getAttribute('data-initial') || 'T';
      if (img.parentNode) img.parentNode.replaceChild(span, img);
    }
    img.addEventListener('error', fallback);
    if (img.complete && img.naturalWidth === 0) fallback();
  });

  // Час у кабінеті показуємо в часовому поясі браузера
  var times = document.querySelectorAll('time.local-time');
  Array.prototype.forEach.call(times, function (t) {
    var d = new Date(t.getAttribute('datetime'));
    if (isNaN(d.getTime())) return;
    if (t.getAttribute('data-format') === 'time') {
      t.textContent = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    } else {
      t.textContent = d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    }
  });

  // «Створено 2 години тому»
  var rtf = (typeof Intl !== 'undefined' && Intl.RelativeTimeFormat) ? new Intl.RelativeTimeFormat([], { numeric: 'auto' }) : null;
  Array.prototype.forEach.call(document.querySelectorAll('time.rel-time'), function (t) {
    var d = new Date(t.getAttribute('datetime'));
    if (isNaN(d.getTime()) || !rtf) return;
    var sec = Math.round((d.getTime() - Date.now()) / 1000), abs = Math.abs(sec);
    if (abs < 60) t.textContent = rtf.format(sec, 'second');
    else if (abs < 3600) t.textContent = rtf.format(Math.round(sec / 60), 'minute');
    else if (abs < 86400) t.textContent = rtf.format(Math.round(sec / 3600), 'hour');
    else t.textContent = rtf.format(Math.round(sec / 86400), 'day');
  });

  // Групування стрічки за днями («Today, 31 December»)
  var feed = document.getElementById('feed');
  if (feed) {
    var rows = feed.querySelectorAll('.feed-row');
    var last = '';
    var startOfDay = function (d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()); };
    Array.prototype.forEach.call(rows, function (row) {
      var d = new Date(row.getAttribute('data-at'));
      if (isNaN(d.getTime())) return;
      var key = d.getFullYear() + '-' + d.getMonth() + '-' + d.getDate();
      if (key === last) return;
      last = key;
      var diff = Math.round((startOfDay(d) - startOfDay(new Date())) / 86400000);
      var short = d.toLocaleDateString([], { day: 'numeric', month: 'long' });
      var label;
      if (diff === 0) label = 'Today, ' + short;
      else if (diff === 1) label = 'Tomorrow, ' + short;
      else if (diff === -1) label = 'Yesterday, ' + short;
      else label = d.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }) +
        (d.getFullYear() !== new Date().getFullYear() ? ' ' + d.getFullYear() : '');
      var h = document.createElement('h3');
      h.className = 'day-head';
      h.textContent = label;
      feed.insertBefore(h, row);
    });
  }

  // Підтвердження небезпечних дій: <form data-confirm="...">
  document.addEventListener('submit', function (e) {
    var msg = e.target && e.target.getAttribute && e.target.getAttribute('data-confirm');
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Закриваємо відкриті меню «⋮» при кліку поза ними
  document.addEventListener('click', function (e) {
    Array.prototype.forEach.call(document.querySelectorAll('details.menu[open]'), function (d) {
      if (!d.contains(e.target)) d.removeAttribute('open');
    });
  });
})();
