(function () {
  var csrf = document.querySelector('meta[name=csrf]').content;
  var $ = function (s) { return document.querySelector(s); };

  // copy invite link
  var copy = $('#copy');
  if (copy) copy.onclick = function () {
    var i = $('#inv'); i.select();
    (navigator.clipboard ? navigator.clipboard.writeText(i.value) : Promise.resolve(document.execCommand('copy')))
      .then(function () { copy.textContent = 'Copied!'; setTimeout(function () { copy.textContent = 'Copy'; }, 1500); });
  };

  // multi-file upload with progress, 3 at a time, 3 retries per file
  var input = $('#file');
  if (input) input.addEventListener('change', function () { run(Array.prototype.slice.call(input.files)); });
  function run(files) {
    if (!files.length) return;
    var total = files.reduce(function (a, f) { return a + f.size; }, 0), done = 0, ok = 0, dup = 0, fail = [];
    var loaded = {}, idx = 0, active = 0;
    var box = $('#prog'), bar = $('#progbar'), txt = $('#progtxt');
    box.hidden = false;
    function paint() {
      var cur = done + Object.keys(loaded).reduce(function (a, k) { return a + loaded[k]; }, 0);
      bar.style.width = Math.min(100, cur / total * 100) + '%';
      txt.textContent = 'Uploading ' + (ok + fail.length) + '/' + files.length + (dup ? ' · ' + dup + ' duplicate(s) spotted' : '');
    }
    function send(f, i, tries, cb) {
      var x = new XMLHttpRequest(), fd = new FormData();
      fd.append('file', f);
      x.open('POST', input.dataset.url);
      x.setRequestHeader('X-CSRFToken', csrf);
      x.upload.onprogress = function (e) { loaded[i] = e.loaded; paint(); };
      x.onload = function () {
        delete loaded[i];
        if (x.status === 200) { done += f.size; var r = JSON.parse(x.responseText); ok++; if (r.duplicate) dup++; cb(); }
        else if (x.status >= 500 && tries < 3) send(f, i, tries + 1, cb);
        else { done += f.size; fail.push(f.name); cb(); }
      };
      x.onerror = function () { delete loaded[i]; if (tries < 3) setTimeout(function () { send(f, i, tries + 1, cb); }, 1000 * tries); else { done += f.size; fail.push(f.name); cb(); } };
      x.send(fd);
    }
    function next() {
      while (active < 3 && idx < files.length) {
        (function (f, i) { active++; send(f, i, 1, function () { active--; paint(); if (idx >= files.length && active === 0) finish(); else next(); }); })(files[idx], idx); idx++;
      }
    }
    function finish() {
      txt.textContent = 'Done: ' + ok + ' uploaded' + (fail.length ? ', ' + fail.length + ' failed (' + fail.join(', ') + ')' : '');
      setTimeout(function () { location.reload(); }, fail.length ? 3500 : 700);
    }
    paint(); next();
  }

  // poll while photos are processing
  var cfg = $('#cfg');
  if (cfg && +cfg.dataset.pending > 0) {
    var t = setInterval(function () {
      fetch(cfg.dataset.status, { credentials: 'same-origin' }).then(function (r) { return r.json(); })
        .then(function (d) { if (d.pending === 0) { clearInterval(t); location.reload(); } });
    }, 4000);
  }

  // lightbox
  var lb = $('#lb');
  if (lb) {
    var cur = null;
    document.addEventListener('click', function (e) {
      var tile = e.target.closest('.ph[data-preview]');
      if (tile) {
        cur = tile;
        $('#lbimg').src = tile.dataset.preview; $('#lbinfo').textContent = tile.dataset.info;
        $('#lbdl').href = tile.dataset.dl; $('#lbdel').hidden = !tile.dataset.del; lb.hidden = false;
      }
    });
    $('#lbx').onclick = function () { lb.hidden = true; };
    lb.addEventListener('click', function (e) { if (e.target === lb) lb.hidden = true; });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') lb.hidden = true; });
    $('#lbdel').onclick = function () {
      if (!cur || !confirm('Delete this photo for everyone?')) return;
      var f = document.createElement('form'); f.method = 'post'; f.action = cur.dataset.del;
      f.innerHTML = '<input type="hidden" name="csrfmiddlewaretoken" value="' + csrf + '"><input type="hidden" name="next" value="' + location.pathname + location.search + '">';
      document.body.appendChild(f); f.submit();
    };
  }
})();
