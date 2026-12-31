(function () {
  'use strict';

  var form = document.getElementById('composeForm');
  if (!form) return;

  var data = JSON.parse(document.getElementById('compose-data').textContent);
  var creator = data.creator;
  var pre = data.prefill || {};

  var LABELS = {
    PUBLIC_TO_EVERYONE: 'Everyone',
    MUTUAL_FOLLOW_FRIENDS: 'Friends',
    FOLLOWER_OF_CREATOR: 'Followers',
    SELF_ONLY: 'Only me'
  };
  var MUSIC_URL = 'https://www.tiktok.com/legal/page/global/music-usage-confirmation/en';
  var BRAND_URL = 'https://www.tiktok.com/legal/page/global/bc-policy/en';

  function $(id) { return document.getElementById(id); }
  var fileInput = $('video'), preview = $('preview'), videoInfo = $('videoInfo');
  var caption = $('caption'), captionCount = $('captionCount');
  var directBox = $('directOptions'), privacy = $('privacy'), privacyNote = $('privacyNote');
  var commercial = $('commercial'), commercialBox = $('commercialOptions'), commercialNote = $('commercialNote');
  var organic = $('brand_organic'), branded = $('brand_content');
  var declaration = $('declaration'), consent = $('consent');
  var submitBtn = $('submitBtn'), errorBox = $('clientError');
  var scheduled = $('scheduled_local'), scheduleRow = $('scheduleRow');
  var phoneEmpty = $('phoneEmpty'), phoneCaption = $('phoneCaption'), modeNote = $('modeNote');
  var videoDuration = null;

  function mode() { return form.querySelector('input[name="mode"]:checked').value; }
  function when() { return form.querySelector('input[name="when"]:checked').value; }

  function showError(msg) {
    errorBox.textContent = msg;
    errorBox.hidden = !msg;
    if (msg) errorBox.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // ----- часовий пояс -----
  var tz = 'UTC';
  try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch (e) {}
  $('tz').value = tz;
  $('tzLabel').textContent = tz;

  // ----- рівні приватності -----
  var options = (creator && creator.privacy_level_options) || [];
  options.forEach(function (value) {
    var o = document.createElement('option');
    o.value = value;
    o.textContent = LABELS[value] || value;
    privacy.appendChild(o);
  });

  // ----- налаштування взаємодії (вимкнені автором у TikTok не можна змінити) -----
  function lockInteraction(id, rowId, disabled) {
    if (!disabled) return false;
    var box = $(id);
    box.checked = false;
    box.disabled = true;
    $(rowId).classList.add('is-disabled');
    return true;
  }
  var locked = [];
  if (creator) {
    if (lockInteraction('allow_comment', 'rowComment', creator.comment_disabled)) locked.push('comments');
    if (lockInteraction('allow_duet', 'rowDuet', creator.duet_disabled)) locked.push('duets');
    if (lockInteraction('allow_stitch', 'rowStitch', creator.stitch_disabled)) locked.push('stitches');
  }
  $('interactionNote').textContent = locked.length
    ? 'Disabled in your TikTok settings: ' + locked.join(', ') + '.'
    : '';

  // ----- режим -----
  function updateMode() {
    var direct = mode() === 'direct';
    directBox.hidden = !direct;
    submitBtn.textContent = direct ? 'Post to TikTok' : 'Send to TikTok drafts';
    modeNote.textContent = direct ? '' : 'The video will appear in your TikTok drafts and you finish posting in the TikTok app.';
    checkDuration();
  }

  // ----- комерційний контент -----
  function updateCommercial() {
    commercialBox.hidden = !commercial.checked;
    var msg = '';
    if (commercial.checked) {
      if (!organic.checked && !branded.checked) {
        msg = 'Select at least one option to continue.';
      } else if (branded.checked) {
        msg = 'Your video will be labeled as "Paid partnership".';
      } else {
        msg = 'Your video will be labeled as "Promotional content".';
      }
    }
    commercialNote.textContent = msg;

    // Брендований контент не може бути приватним
    var selfOnly = privacy.querySelector('option[value="SELF_ONLY"]');
    if (selfOnly) {
      var block = commercial.checked && branded.checked;
      selfOnly.disabled = block;
      selfOnly.title = block ? 'Branded content visibility cannot be private.' : '';
      if (block && privacy.value === 'SELF_ONLY') privacy.value = '';
    }
    updateDeclaration();
  }

  function updateDeclaration() {
    var useBrand = commercial.checked && branded.checked;
    declaration.textContent = '';
    declaration.appendChild(document.createTextNode("By posting, you agree to TikTok's "));
    if (useBrand) {
      var a1 = document.createElement('a');
      a1.href = BRAND_URL; a1.target = '_blank'; a1.rel = 'noopener'; a1.textContent = 'Branded Content Policy';
      declaration.appendChild(a1);
      declaration.appendChild(document.createTextNode(' and '));
    }
    var a2 = document.createElement('a');
    a2.href = MUSIC_URL; a2.target = '_blank'; a2.rel = 'noopener'; a2.textContent = 'Music Usage Confirmation';
    declaration.appendChild(a2);
    declaration.appendChild(document.createTextNode('.'));
  }

  function updatePrivacyNote() {
    privacyNote.textContent = (!data.audited)
      ? 'Pending TikTok audit: only "Only me" can be used for now.'
      : '';
  }

  // ----- відео -----
  function checkDuration() {
    var max = creator && creator.max_video_post_duration_sec;
    var msg = '';
    if (videoDuration !== null) {
      msg = 'Duration: ' + Math.round(videoDuration) + ' s.';
      if (mode() === 'direct' && max && videoDuration > max) {
        msg += ' Too long: your TikTok account allows at most ' + max + ' s.';
      }
    }
    videoInfo.textContent = msg;
  }

  fileInput.addEventListener('change', function () {
    videoDuration = null;
    var f = fileInput.files && fileInput.files[0];
    if (!f) { preview.hidden = true; preview.removeAttribute('src'); phoneEmpty.hidden = false; checkDuration(); return; }
    if (preview.src) URL.revokeObjectURL(preview.src);
    preview.src = URL.createObjectURL(f);
    preview.hidden = false;
    phoneEmpty.hidden = true;
    preview.onloadedmetadata = function () {
      if (isFinite(preview.duration)) videoDuration = preview.duration;
      checkDuration();
    };
  });

  function updateCaption() {
    captionCount.textContent = String(caption.value.length);
    phoneCaption.textContent = caption.value;
  }
  caption.addEventListener('input', updateCaption);
  updateCaption();
  if (data.username) $('phoneUser').textContent = '@' + data.username;

  commercial.addEventListener('change', updateCommercial);
  organic.addEventListener('change', updateCommercial);
  branded.addEventListener('change', updateCommercial);
  Array.prototype.forEach.call(form.querySelectorAll('input[name="mode"]'), function (r) {
    r.addEventListener('change', updateMode);
  });

  // ----- відновлення значень після помилки сервера -----
  function restore() {
    if (pre.mode === 'draft') form.querySelector('input[name="mode"][value="draft"]').checked = true;
    if (pre.when === 'later') form.querySelector('input[name="when"][value="later"]').checked = true;
    if (pre.scheduled_local) scheduled.value = pre.scheduled_local;
    if (pre.privacy_level && options.indexOf(pre.privacy_level) !== -1) privacy.value = pre.privacy_level;
    if (pre.allow_comment && !$('allow_comment').disabled) $('allow_comment').checked = true;
    if (pre.allow_duet && !$('allow_duet').disabled) $('allow_duet').checked = true;
    if (pre.allow_stitch && !$('allow_stitch').disabled) $('allow_stitch').checked = true;
    commercial.checked = !!pre.commercial;
    organic.checked = !!pre.brand_organic;
    branded.checked = !!pre.brand_content;
  }
  restore();

  // ----- якщо налаштування автора не завантажились, лишаємо тільки чернетки -----
  if (!creator) {
    form.querySelector('input[name="mode"][value="direct"]').disabled = true;
    form.querySelector('input[name="mode"][value="draft"]').checked = true;
  }

  updatePrivacyNote();
  updateCommercial();
  updateMode();

  // ----- розклад -----
  function updateWhen() {
    scheduleRow.hidden = when() !== 'later';
  }
  Array.prototype.forEach.call(form.querySelectorAll('input[name="when"]'), function (r) {
    r.addEventListener('change', updateWhen);
  });

  // Перехід із календаря: /compose?date=YYYY-MM-DD
  (function applyDateParam() {
    var m = /^(\d{4}-\d{2}-\d{2})$/.exec(new URLSearchParams(window.location.search).get('date') || '');
    if (!m || scheduled.value) return;
    form.querySelector('input[name="when"][value="later"]').checked = true;
    scheduled.value = m[1] + 'T12:00';
  })();
  updateWhen();

  // ----- перевірка перед відправкою -----
  form.addEventListener('submit', function (e) {
    var problem = '';
    if (!fileInput.files || !fileInput.files[0]) {
      problem = 'Choose a video to upload.';
    } else if (mode() === 'direct') {
      var max = creator && creator.max_video_post_duration_sec;
      if (!privacy.value) problem = 'Select who can view the video.';
      else if (commercial.checked && !organic.checked && !branded.checked) problem = 'Select at least one commercial content option, or turn the disclosure off.';
      else if (max && videoDuration !== null && videoDuration > max) problem = 'The video is longer than the ' + max + ' s allowed for your TikTok account.';
      else if (!consent.checked) problem = 'Please confirm the declaration before posting.';
    }
    if (!problem && when() === 'later' && !scheduled.value) problem = 'Choose a date and time for scheduling.';
    if (problem) {
      e.preventDefault();
      showError(problem);
      return;
    }
    showError('');
    submitBtn.disabled = true;
    submitBtn.textContent = 'Uploading…';
  });
})();
