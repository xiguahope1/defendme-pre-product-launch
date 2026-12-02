// DefendMe recording session: one question at a time, each answer uploaded straight after Stop.
(() => {
  const DM = window.DM, $ = id => document.getElementById(id);
  const qs = DM.qs; let i = DM.start;
  let stream = null, rec = null, chunks = [], t0 = 0, tick = null, secs = 0, audioOnly = false;
  const pending = {}; // qid -> {blob, duration} kept in memory until upload succeeds
  const LIMIT = 180, WARN = 150;

  document.addEventListener('click', e => {
    const o = e.target.closest('[data-dialog]'); if (o) $(o.dataset.dialog).showModal();
    const c = e.target.closest('[data-close]'); if (c) c.closest('dialog').close();
  });

  const fmt = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  const pickMime = () => {
    const opts = audioOnly
      ? ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']
      : ['video/webm;codecs=vp8,opus', 'video/webm', 'video/mp4'];
    if (!window.MediaRecorder) return '';
    return opts.find(m => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) || '';
  };

  function meter(s) {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const an = ctx.createAnalyser(); an.fftSize = 256;
      ctx.createMediaStreamSource(s).connect(an);
      const buf = new Uint8Array(an.frequencyBinCount);
      const loop = () => { an.getByteFrequencyData(buf); const v = buf.reduce((a, b) => a + b, 0) / buf.length;
        $('lvl').style.width = Math.min(100, v * 1.6) + '%'; requestAnimationFrame(loop); };
      loop();
    } catch (_) {}
  }

  async function getMedia(wantVideo) {
    $('permerr').textContent = '';
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      $('permerr').textContent = 'This browser can’t record. Use the latest Chrome, Edge, Firefox or Safari on a laptop.';
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: wantVideo ? { width: 640, height: 480 } : false });
      audioOnly = !wantVideo;
      if (wantVideo) { $('preview').srcObject = stream; $('preview').classList.remove('hidden'); $('cam').srcObject = stream; }
      meter(stream);
      $('allow').classList.add('hidden'); $('audioonly').classList.add('hidden'); $('ready').classList.remove('hidden');
    } catch (err) {
      if (wantVideo && err && (err.name === 'NotFoundError' || err.name === 'OverconstrainedError' || err.name === 'NotReadableError')) {
        $('permerr').textContent = 'We couldn’t find a working camera. You can answer with your mic only.';
        return;
      }
      $('permerr').innerHTML = 'Your browser blocked the camera or microphone. Click the camera icon in the address bar, choose <b>Allow</b>, then try again. On a Mac, also check System Settings → Privacy & Security → Camera and Microphone.';
    }
  }
  $('allow').onclick = () => getMedia(true);
  $('audioonly').onclick = () => getMedia(false);
  $('ready').onclick = () => {
    $('check').classList.add('hidden'); $('stage').classList.remove('hidden');
    if (!audioOnly) $('cam').classList.remove('hidden');
    show();
  };

  function show() {
    const q = qs[i];
    $('qn').textContent = i + 1; $('qtext').textContent = q.text; $('qref').textContent = q.ref ? 'From your file: ' + q.ref : '';
    [...$('prog').children].forEach((el, k) => el.classList.toggle('on', k <= i));
    $('clock').textContent = q.answered ? 'Recorded ' + fmt(q.duration || 0) : '0:00';
    $('err').textContent = ''; $('up').textContent = '';
    $('rec').textContent = q.answered ? 'Re-record' : 'Record answer';
    $('rec').classList.remove('hidden'); $('stop').classList.add('hidden');
    $('next').textContent = i < qs.length - 1 ? 'Next question' : 'Finish and get feedback';
    $('next').classList.toggle('hidden', !q.answered);
  }

  $('rec').onclick = () => {
    const mime = pickMime();
    try { rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined); }
    catch (_) { rec = new MediaRecorder(stream); }
    chunks = []; secs = 0; t0 = Date.now();
    rec.ondataavailable = e => { if (e.data && e.data.size) chunks.push(e.data); };
    rec.onstop = onStop;
    rec.start(1000);
    $('slate').classList.add('recording');
    $('rec').classList.add('hidden'); $('next').classList.add('hidden'); $('stop').classList.remove('hidden');
    $('err').textContent = '';
    $('clock').textContent = '● Recording 0:00';
    tick = setInterval(() => {
      secs = Math.floor((Date.now() - t0) / 1000);
      $('clock').textContent = '● Recording ' + fmt(secs);
      if (secs === WARN) $('up').textContent = '30 seconds left. Wrap up your answer.';
      if (secs >= LIMIT) $('stop').click();
    }, 250);
  };

  $('stop').onclick = () => { if (rec && rec.state !== 'inactive') rec.stop(); clearInterval(tick); };

  function onStop() {
    $('slate').classList.remove('recording');
    const dur = Math.max(1, Math.round((Date.now() - t0) / 1000));
    const type = (rec.mimeType || (audioOnly ? 'audio/webm' : 'video/webm')).split(';')[0];
    const blob = new Blob(chunks, { type });
    const q = qs[i];
    pending[q.id] = { blob, duration: dur, type };
    $('stop').classList.add('hidden');
    upload(q, 0);
  }

  function upload(q, tries) {
    const p = pending[q.id]; if (!p) return;
    const fd = new FormData();
    const ext = p.type.includes('mp4') ? 'mp4' : 'webm';
    fd.append('audio', p.blob, `answer-${q.n}.${ext}`); fd.append('duration', p.duration);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', DM.uploadUrl.replace('QID', q.id));
    xhr.setRequestHeader('X-CSRFToken', DM.csrf);
    xhr.timeout = 180000;
    xhr.upload.onprogress = ev => { if (ev.lengthComputable) $('up').textContent = 'Saving your answer… ' + Math.round(ev.loaded / ev.total * 100) + '%'; };
    const retry = msg => {
      if (tries < 4) {
        $('up').textContent = msg + ' Retrying…';
        setTimeout(() => upload(q, tries + 1), 1500 * Math.pow(2, tries));
      } else {
        $('err').textContent = 'We couldn’t save this answer. Check your connection, then record it again.';
        $('rec').textContent = 'Re-record'; $('rec').classList.remove('hidden');
      }
    };
    xhr.onload = () => {
      if (xhr.status === 200) {
        delete pending[q.id];
        q.answered = true; q.duration = p.duration;
        if (qs[i] === q) { $('up').textContent = 'Answer saved (' + fmt(p.duration) + ').'; $('rec').textContent = 'Re-record';
          $('rec').classList.remove('hidden'); $('next').classList.remove('hidden'); }
      } else if (xhr.status === 409 || xhr.status === 400) {
        let m = 'We couldn’t save this answer.'; try { m = JSON.parse(xhr.responseText).error || m; } catch (_) {}
        $('err').textContent = m; $('rec').classList.remove('hidden');
      } else retry('Upload interrupted.');
    };
    xhr.onerror = xhr.ontimeout = () => retry('Connection dropped.');
    xhr.send(fd);
  }

  $('next').onclick = () => {
    if (!qs[i].answered) { $('err').textContent = 'Record an answer first.'; return; }
    if (Object.keys(pending).length) { $('err').textContent = 'Still saving your last answer. One moment.'; return; }
    if (i < qs.length - 1) { i++; show(); return; }
    const missing = qs.findIndex(q => !q.answered);
    if (missing >= 0) { i = missing; show(); $('err').textContent = 'Record an answer to this question first.'; return; }
    if (stream) stream.getTracks().forEach(t => t.stop());
    $('next').disabled = true; $('finish').submit();
  };

  window.addEventListener('beforeunload', e => {
    if ((rec && rec.state === 'recording') || Object.keys(pending).length) { e.preventDefault(); e.returnValue = ''; }
  });
})();
