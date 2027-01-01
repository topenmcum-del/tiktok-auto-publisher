(function () {
  'use strict';

  var modal = document.getElementById('composerModal');
  if (!modal) return;

  var csrf = (document.querySelector('meta[name="csrf"]') || {}).content || '';
  var cfg = { maxMb: Number(modal.dataset.maxMb) || 1024, maxDays: Number(modal.dataset.maxDays) || 30, audited: modal.dataset.audited === '1' };
  var LABELS = { PUBLIC_TO_EVERYONE: 'Everyone', MUTUAL_FOLLOW_FRIENDS: 'Friends', FOLLOWER_OF_CREATOR: 'Followers', SELF_ONLY: 'Only me' };
  var MUSIC_URL = 'https://www.tiktok.com/legal/page/global/music-usage-confirmation/en';
  var BRAND_URL = 'https://www.tiktok.com/legal/page/global/bc-policy/en';
  var CIRC = 2 * Math.PI * 18;

  function $(id) { return document.getElementById(id); }
  var title = $('composerTitle'), errorBox = $('composerError'), caption = $('caption'), counter = $('captionCount');
  var fileInput = $('video'), dropzone = $('dropzone'), tile = $('mediaTile'), tileVideo = $('tileVideo');
  var ringWrap = $('ringWrap'), ringFg = $('ringFg'), ringPct = $('ringPct'), removeBtn = $('removeMedia');
  var mediaName = $('mediaName'), videoInfo = $('videoInfo'), preview = $('preview'), phoneEmpty = $('phoneEmpty');
  var phoneUser = $('phoneUser'), phoneCaption = $('phoneCaption'), modeNote = $('modeNote');
  var directBox = $('directOptions'), privacy = $('privacy'), privacyNote = $('privacyNote');
  var commercial = $('commercial'), commercialBox = $('commercialOptions'), commercialNote = $('commercialNote');
  var organic = $('brand_organic'), branded = $('brand_content'), declaration = $('declaration'), consent = $('consent');
  var whenSelect = $('whenSelect'), scheduled = $('scheduled_local');
  var submitBtn = $('submitBtn'), reasonEl = $('submitReason'), another = $('createAnother'), acctPick = $('acctPick');

  var state = {};
  function freshState() {
    return { editId: null, accountId: null, creator: null, creatorError: '', loadingCreator: false,
             uploadId: null, uploading: false, xhr: null, hasExisting: false, existingRemoved: false,
             blobUrl: '', duration: null, submitting: false, committed: false, opener: null };
  }
  state = freshState();

  ringFg.setAttribute('stroke-dasharray', String(CIRC));

  // ---------- допоміжне ----------
  function mode() { return modal.querySelector('input[name="mode"]:checked').value; }
  function selectedAccount() { var r = acctPick.querySelector('input[name="account"]:checked'); return r ? Number(r.value) : null; }
  function pad(n) { return String(n).padStart(2, '0'); }
  function toLocalInput(d) {
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function showMessage(text, ok) {
    errorBox.textContent = text || '';
    errorBox.className = ok ? 'success-text' : 'error-text';
    errorBox.hidden = !text;
    if (text) errorBox.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function api(method, url, body) {
    var opts = { method: method, headers: { 'X-CSRF-Token': csrf }, credentials: 'same-origin' };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    return fetch(url, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, data: d }; });
    });
  }

  // ---------- прогрес завантаження ----------
  function setProgress(pct) {
    var p = Math.max(0, Math.min(100, pct));
    ringFg.setAttribute('stroke-dashoffset', String(CIRC * (1 - p / 100)));
    ringPct.textContent = Math.round(p) + '%';
    ringPct.setAttribute('aria-valuenow', String(Math.round(p)));
  }

  function revokeBlob() {
    if (state.blobUrl) { URL.revokeObjectURL(state.blobUrl); state.blobUrl = ''; }
  }

  function showVideo(url, name) {
    tile.hidden = false;
    dropzone.hidden = true;
    tileVideo.src = url;
    preview.src = url;
    preview.hidden = false;
    phoneEmpty.hidden = true;
    mediaName.textContent = name || '';
    preview.onloadedmetadata = function () {
      if (isFinite(preview.duration)) state.duration = preview.duration;
      updateVideoInfo();
      updateSubmit();
    };
  }

  function clearVideo() {
    tile.hidden = true;
    dropzone.hidden = false;
    ringWrap.hidden = false;
    tileVideo.removeAttribute('src');
    preview.removeAttribute('src');
    preview.hidden = true;
    phoneEmpty.hidden = false;
    mediaName.textContent = '';
    videoInfo.textContent = '';
    state.duration = null;
    fileInput.value = '';
  }

  function startUpload(file) {
    showMessage('');
    if (!/\.(mp4|mov)$/i.test(file.name)) { showMessage('Unsupported file type. Upload an MP4 or MOV video.'); return; }
    if (file.size > cfg.maxMb * 1024 * 1024) { showMessage('File is too large. The limit is ' + cfg.maxMb + ' MB.'); return; }
    discardUpload();
    revokeBlob();
    state.blobUrl = URL.createObjectURL(file);
    showVideo(state.blobUrl, file.name);
    ringWrap.hidden = false;
    setProgress(0);
    state.uploading = true;
    updateSubmit();

    var fd = new FormData();
    fd.append('video', file);
    var xhr = new XMLHttpRequest();
    state.xhr = xhr;
    xhr.open('POST', '/api/uploads');
    xhr.setRequestHeader('X-CSRF-Token', csrf);
    xhr.upload.onprogress = function (e) { if (e.lengthComputable) setProgress(e.loaded / e.total * 100); };
    xhr.onload = function () {
      state.uploading = false; state.xhr = null;
      var data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* ignore */ }
      if (xhr.status === 200 && data.id) {
        state.uploadId = data.id;
        setProgress(100);
        ringWrap.hidden = true;
      } else {
        showMessage(data.error || 'The upload failed. Please try again.');
        clearVideo(); revokeBlob();
      }
      updateSubmit();
    };
    xhr.onerror = function () {
      state.uploading = false; state.xhr = null;
      showMessage('Network error while uploading. Please try again.');
      clearVideo(); revokeBlob(); updateSubmit();
    };
    xhr.onabort = function () { state.uploading = false; state.xhr = null; };
    xhr.send(fd);
  }

  function discardUpload() {
    if (state.xhr) { state.xhr.abort(); state.xhr = null; }
    state.uploading = false;
    if (state.uploadId) { api('DELETE', '/api/uploads/' + state.uploadId); state.uploadId = null; }
  }

  function removeMedia() {
    discardUpload();
    if (state.hasExisting) state.existingRemoved = true;
    clearVideo(); revokeBlob();
    updateSubmit();
  }

  function updateVideoInfo() {
    var max = state.creator && state.creator.max_video_post_duration_sec;
    var msg = state.duration !== null ? 'Duration: ' + Math.round(state.duration) + ' s.' : '';
    if (state.duration !== null && mode() === 'direct' && max && state.duration > max) {
      msg += ' Too long: your TikTok account allows at most ' + max + ' s.';
    }
    videoInfo.textContent = msg;
  }

  // ---------- налаштування автора (creator_info) ----------
  function lock(id, disabled) {
    var box = $(id);
    box.disabled = disabled;
    if (disabled) box.checked = false;
    box.closest('.switch-row').classList.toggle('is-disabled', disabled);
  }

  function populateCreator() {
    var c = state.creator;
    var keep = privacy.value;
    while (privacy.options.length > 1) privacy.remove(1);
    ((c && c.privacy_level_options) || []).forEach(function (v) {
      var o = document.createElement('option');
      o.value = v; o.textContent = LABELS[v] || v;
      privacy.appendChild(o);
    });
    if (keep && Array.prototype.some.call(privacy.options, function (o) { return o.value === keep; })) privacy.value = keep;

    lock('allow_comment', !!(c && c.comment_disabled));
    lock('allow_duet', !!(c && c.duet_disabled));
    lock('allow_stitch', !!(c && c.stitch_disabled));
    var locked = [];
    if (c && c.comment_disabled) locked.push('comments');
    if (c && c.duet_disabled) locked.push('duets');
    if (c && c.stitch_disabled) locked.push('stitches');
    $('interactionNote').textContent = locked.length ? 'Disabled in your TikTok settings: ' + locked.join(', ') + '.' : '';

    if (c && c.username) phoneUser.textContent = '@' + c.username;
    var directRadio = modal.querySelector('input[name="mode"][value="direct"]');
    directRadio.disabled = !c;
    if (!c) modal.querySelector('input[name="mode"][value="draft"]').checked = true;
    privacyNote.textContent = cfg.audited ? '' : 'Currently only “Only me” is available for posts made through this app.';
    updateMode(); updateVideoInfo(); updateSubmit();
  }

  function loadCreator(accountId) {
    state.accountId = accountId;
    state.creator = null; state.creatorError = ''; state.loadingCreator = true;
    updateSubmit();
    return api('GET', '/api/creator?account_id=' + accountId).then(function (res) {
      if (state.accountId !== accountId) return;
      state.loadingCreator = false;
      if (res.status === 401) { window.location.href = '/'; return; }
      state.creator = res.data.creator || null;
      state.creatorError = res.data.error || res.data.detail || '';
      populateCreator();
    }).catch(function () {
      state.loadingCreator = false;
      state.creatorError = 'Network error.';
      populateCreator();
    });
  }

  // ---------- логіка полів ----------
  function updateMode() {
    var direct = mode() === 'direct';
    directBox.hidden = !direct;
    var note = '';
    if (!state.creator && !state.loadingCreator) {
      note = 'Could not load your TikTok posting settings' + (state.creatorError ? ': ' + state.creatorError : '.') +
        ' You can still send the video to your drafts.';
    } else if (!direct) {
      note = 'The video will appear in your TikTok drafts and you finish posting in the TikTok app.';
    }
    modeNote.textContent = note;
    updateVideoInfo(); updateSubmit();
  }

  function updateCommercial() {
    commercialBox.hidden = !commercial.checked;
    var msg = '';
    if (commercial.checked) {
      if (!organic.checked && !branded.checked) msg = 'You need to indicate if your content promotes yourself, a third party, or both.';
      else if (branded.checked) msg = 'Your video will be labeled as “Paid partnership”.';
      else msg = 'Your video will be labeled as “Promotional content”.';
    }
    commercialNote.textContent = msg;
    var selfOnly = privacy.querySelector('option[value="SELF_ONLY"]');
    if (selfOnly) {
      var block = commercial.checked && branded.checked;
      selfOnly.disabled = block;
      selfOnly.title = block ? 'Branded content visibility cannot be private.' : '';
      if (block && privacy.value === 'SELF_ONLY') privacy.value = '';
    }
    updateDeclaration(); updateSubmit();
  }

  function updateDeclaration() {
    var useBrand = commercial.checked && branded.checked;
    declaration.textContent = '';
    declaration.appendChild(document.createTextNode('By posting, you agree to TikTok’s '));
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

  function updateCaption() {
    counter.textContent = caption.value.length + ' / 2200';
    phoneCaption.textContent = caption.value;
  }

  function updateWhen() {
    var later = whenSelect.value === 'later';
    scheduled.hidden = !later;
    if (later && !scheduled.value) {
      var d = new Date(Date.now() + 3600 * 1000);
      d.setMinutes(0, 0, 0);
      scheduled.value = toLocalInput(d);
    }
    updateSubmit();
  }

  // ---------- кнопка: чому вона неактивна ----------
  function blockingReason() {
    if (state.uploading) return 'Uploading the video…';
    var hasMedia = !!state.uploadId || (state.editId && state.hasExisting && !state.existingRemoved);
    if (!hasMedia) return 'Add a video to continue.';
    if (state.loadingCreator) return 'Loading your TikTok settings…';
    if (mode() === 'direct') {
      var c = state.creator;
      if (!c) return 'Your TikTok posting settings could not be loaded. Use drafts or try again later.';
      if (!privacy.value) return 'Select who can view the video.';
      if (!cfg.audited && privacy.value !== 'SELF_ONLY') return 'Currently only “Only me” can be used for posts made through this app.';
      if (commercial.checked && !organic.checked && !branded.checked) return 'You need to indicate if your content promotes yourself, a third party, or both.';
      if (commercial.checked && branded.checked && privacy.value === 'SELF_ONLY') return 'Branded content visibility cannot be private.';
      if (c.max_video_post_duration_sec && state.duration !== null && state.duration > c.max_video_post_duration_sec) {
        return 'The video is longer than the ' + c.max_video_post_duration_sec + ' s allowed for your TikTok account.';
      }
      if (!consent.checked) return 'Confirm the declaration to post.';
    }
    if (whenSelect.value === 'later' && !scheduled.value) return 'Choose a date and time.';
    return '';
  }

  function updateSubmit() {
    var reason = blockingReason();
    var label = state.editId ? 'Save changes' : (mode() === 'draft' ? 'Send to drafts' : (whenSelect.value === 'later' ? 'Schedule post' : 'Post now'));
    submitBtn.textContent = state.submitting ? 'Saving…' : label;
    submitBtn.disabled = !!reason || state.submitting;
    reasonEl.textContent = reason;
    $('submitWrap').title = reason;
    another.closest('label').hidden = !!state.editId;
  }

  function payload() {
    return {
      account_id: state.accountId, upload_id: state.uploadId, mode: mode(), caption: caption.value,
      privacy_level: privacy.value, allow_comment: $('allow_comment').checked, allow_duet: $('allow_duet').checked,
      allow_stitch: $('allow_stitch').checked, commercial: commercial.checked, brand_organic: organic.checked,
      brand_content: branded.checked, consent: consent.checked, when: whenSelect.value,
      scheduled_local: scheduled.value, tz: (Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
    };
  }

  function submit() {
    if (blockingReason() || state.submitting) return;
    state.submitting = true; showMessage(''); updateSubmit();
    var req = state.editId ? api('PUT', '/api/posts/' + state.editId, payload()) : api('POST', '/api/posts', payload());
    req.then(function (res) {
      state.submitting = false;
      if (!res.ok) {
        if (res.status === 401) { window.location.href = '/'; return; }
        showMessage(res.data.error || 'Something went wrong. Please try again.');
        updateSubmit();
        return;
      }
      state.committed = true;
      if (!state.editId && another.checked) {
        var acc = state.accountId;
        resetForm(true);
        state.accountId = acc;
        var r = acctPick.querySelector('input[value="' + acc + '"]');
        if (r) r.checked = true;
        loadCreator(acc);
        showMessage('Done! Your post was added to the queue. Create the next one.', true);
        caption.focus();
      } else {
        closeComposer(true);
        window.location.reload();
      }
    }).catch(function () {
      state.submitting = false;
      showMessage('Network error. Please check your connection and try again.');
      updateSubmit();
    });
  }

  // ---------- відкриття, скидання, закриття ----------
  function resetForm(keepAnother) {
    discardUpload();
    clearVideo(); revokeBlob();
    var keep = another.checked;
    state = freshState();
    caption.value = ''; updateCaption();
    modal.querySelector('input[name="mode"][value="direct"]').checked = true;
    modal.querySelector('input[name="mode"][value="direct"]').disabled = false;
    privacy.value = '';
    ['allow_comment', 'allow_duet', 'allow_stitch', 'commercial', 'brand_organic', 'brand_content', 'consent'].forEach(function (id) {
      $(id).checked = false; $(id).disabled = false; $(id).closest('.switch-row') && $(id).closest('.switch-row').classList.remove('is-disabled');
    });
    whenSelect.value = 'now'; scheduled.value = ''; scheduled.hidden = true;
    another.checked = !!keepAnother && keep;
    showMessage('');
    acctPick.classList.remove('single');
    Array.prototype.forEach.call(acctPick.querySelectorAll('input'), function (i) { i.disabled = false; });
    var first = acctPick.querySelector('input[name="account"]');
    if (first) first.checked = true;
    phoneUser.textContent = '@your_account';
    modeNote.textContent = ''; privacyNote.textContent = ''; $('interactionNote').textContent = '';
    updateCommercial(); updateMode(); updateSubmit();
  }

  function applyPost(p) {
    state.hasExisting = !!p.video_url;
    caption.value = p.caption || ''; updateCaption();
    modal.querySelector('input[name="mode"][value="' + (p.mode === 'draft' ? 'draft' : 'direct') + '"]').checked = true;
    if (p.privacy_level && Array.prototype.some.call(privacy.options, function (o) { return o.value === p.privacy_level; })) privacy.value = p.privacy_level;
    if (!$('allow_comment').disabled) $('allow_comment').checked = !!p.allow_comment;
    if (!$('allow_duet').disabled) $('allow_duet').checked = !!p.allow_duet;
    if (!$('allow_stitch').disabled) $('allow_stitch').checked = !!p.allow_stitch;
    commercial.checked = !!p.commercial; organic.checked = !!p.brand_organic; branded.checked = !!p.brand_content;
    var when = new Date(p.scheduled_at);
    if (when.getTime() > Date.now() + 2 * 60 * 1000) { whenSelect.value = 'later'; scheduled.value = toLocalInput(when); }
    if (p.video_url) { showVideo(p.video_url, p.filename); ringWrap.hidden = true; state.duration = p.duration || null; }
    updateCommercial(); updateMode(); updateWhen(); updateSubmit();
  }

  function openComposer(opts) {
    opts = opts || {};
    state.opener = document.activeElement;
    var opener = state.opener;
    resetForm(false);
    state.opener = opener;
    state.editId = opts.editId || null;
    title.textContent = state.editId ? 'Edit post' : 'Create post';
    modal.hidden = false;
    document.body.classList.add('modal-open');

    if (state.editId) {
      api('GET', '/api/posts/' + state.editId).then(function (res) {
        if (!res.ok) { showMessage(res.data.error || 'Could not load this post.'); return; }
        var p = res.data;
        if (!p.editable) { showMessage('This post is already being sent and can no longer be edited.'); return; }
        acctPick.classList.add('single');
        Array.prototype.forEach.call(acctPick.querySelectorAll('input'), function (i) { i.checked = Number(i.value) === p.account_id; i.disabled = Number(i.value) !== p.account_id; });
        loadCreator(p.account_id).then(function () { applyPost(p); });
      });
    } else {
      loadCreator(selectedAccount());
      if (opts.date && /^\d{4}-\d{2}-\d{2}$/.test(opts.date)) {
        whenSelect.value = 'later'; scheduled.value = opts.date + 'T12:00'; updateWhen();
      }
    }
    updateSubmit();
    setTimeout(function () { caption.focus(); }, 30);
  }

  function dirty() {
    if (state.committed) return false;
    return !!(caption.value.trim() || state.uploadId || state.uploading) && !state.editId || (state.editId && !!state.uploadId);
  }

  function closeComposer(force) {
    if (modal.hidden) return;
    if (!force && dirty() && !window.confirm('Discard this post? An uploaded video will be removed.')) return;
    if (!state.committed) discardUpload();
    else if (state.xhr) { state.xhr.abort(); }
    revokeBlob();
    modal.hidden = true;
    document.body.classList.remove('modal-open');
    preview.pause(); tileVideo.pause();
    var opener = state.opener;
    if (opener && opener.focus && document.contains(opener)) opener.focus();
  }

  // ---------- події ----------
  document.addEventListener('click', function (e) {
    var edit = e.target.closest('[data-edit]');
    if (edit) {
      e.preventDefault();
      var det = edit.closest('details'); if (det) det.open = false;
      openComposer({ editId: edit.getAttribute('data-edit') });
      return;
    }
    var opener = e.target.closest('[data-open-composer]');
    if (opener) { e.preventDefault(); openComposer({ date: opener.getAttribute('data-date') }); }
  });
  $('composerClose').addEventListener('click', function () { closeComposer(false); });
  modal.querySelector('[data-close-composer]').addEventListener('click', function () { closeComposer(false); });

  document.addEventListener('keydown', function (e) {
    if (modal.hidden) return;
    if (e.key === 'Escape') { e.preventDefault(); closeComposer(false); return; }
    if (e.key !== 'Tab') return;
    var items = Array.prototype.filter.call(
      modal.querySelectorAll('button, input, select, textarea, a[href]'),
      function (el) { return !el.disabled && el.offsetParent !== null && !el.classList.contains('sr-only') || el.id === 'video'; });
    if (!items.length) return;
    var first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  caption.addEventListener('input', updateCaption);
  fileInput.addEventListener('change', function () { if (fileInput.files && fileInput.files[0]) startUpload(fileInput.files[0]); });
  removeBtn.addEventListener('click', removeMedia);

  ['dragenter', 'dragover'].forEach(function (ev) {
    modal.addEventListener(ev, function (e) {
      if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') !== -1) {
        e.preventDefault();
        if (!dropzone.hidden) dropzone.classList.add('drag');
      }
    });
  });
  ['dragleave', 'drop'].forEach(function (ev) {
    modal.addEventListener(ev, function () { dropzone.classList.remove('drag'); });
  });
  modal.addEventListener('drop', function (e) {
    if (!e.dataTransfer || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
    e.preventDefault();
    if (state.uploading) return;
    startUpload(e.dataTransfer.files[0]);
  });

  Array.prototype.forEach.call(acctPick.querySelectorAll('input[name="account"]'), function (r) {
    r.addEventListener('change', function () { if (!state.editId) { privacy.value = ''; loadCreator(Number(r.value)); } });
  });
  Array.prototype.forEach.call(modal.querySelectorAll('input[name="mode"]'), function (r) { r.addEventListener('change', updateMode); });
  [privacy, consent, $('allow_comment'), $('allow_duet'), $('allow_stitch'), scheduled].forEach(function (el) {
    el.addEventListener('change', function () { if (el === privacy) updateCommercial(); updateSubmit(); });
  });
  [commercial, organic, branded].forEach(function (el) { el.addEventListener('change', updateCommercial); });
  whenSelect.addEventListener('change', updateWhen);
  submitBtn.addEventListener('click', submit);

  window.MGComposer = { open: openComposer, openEdit: function (id) { openComposer({ editId: id }); } };

  // Перехід із /compose або календаря: /dashboard?new=1&date=YYYY-MM-DD
  var params = new URLSearchParams(window.location.search);
  if (params.get('new') === '1') {
    openComposer({ date: params.get('date') });
    if (window.history.replaceState) window.history.replaceState(null, '', window.location.pathname);
  }

  updateDeclaration();
})();
