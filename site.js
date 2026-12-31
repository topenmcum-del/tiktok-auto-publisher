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
  for (var i = 0; i < times.length; i++) {
    var d = new Date(times[i].getAttribute('datetime'));
    if (!isNaN(d.getTime())) {
      times[i].textContent = d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    }
  }
})();
