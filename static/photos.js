// Photos for steps, on the editor and when building from a transcript.
// They are shrunk in the browser first, so a page of phone photos stays small enough for hosted sites.
// Choosing again adds to what was chosen before, because a phone camera hands over one picture at a time.
(function () {
  var script = document.currentScript, max = Number(script.dataset.max), limit = Number(script.dataset.limit);
  var form = document.getElementById(script.dataset.form), save = form.querySelector('button:not([type])'), working = 0;
  var canCollect = (function () { try { return !!new DataTransfer(); } catch (e) { return false; } })();

  function shrink(file) {
    if (!window.createImageBitmap) return Promise.resolve(file);
    return createImageBitmap(file).then(function (picture) {
      var scale = Math.min(1, 1280 / Math.max(picture.width, picture.height)), canvas = document.createElement('canvas');
      canvas.width = Math.round(picture.width * scale); canvas.height = Math.round(picture.height * scale);
      var draw = canvas.getContext('2d');
      draw.fillStyle = '#fff'; draw.fillRect(0, 0, canvas.width, canvas.height);
      draw.drawImage(picture, 0, 0, canvas.width, canvas.height);
      return new Promise(function (done) { canvas.toBlob(done, 'image/jpeg', .8); });
    }).then(function (blob) {
      return !blob || blob.size >= file.size ? file : new File([blob], file.name.replace(/\.\w+$/, '') + '.jpg', {type: 'image/jpeg'});
    }).catch(function () { return file; });  // the server checks the original instead
  }
  function field(input) { return input.closest('.photo-field'); }
  function check(input) {
    var kept = field(input).querySelectorAll('input[type=checkbox]:not(:checked)').length, over = kept + input.files.length - max;
    input.setCustomValidity(over > 0 ? 'A step can have up to ' + max + ' photos. Remove ' + over + ' first.' : '');
    return over <= 0;
  }
  function show(input) {
    var box = new DataTransfer(), strip = field(input).querySelector('.chosen');
    input.chosen.forEach(function (file) { box.items.add(file); });
    input.files = box.files;
    strip.querySelectorAll('img').forEach(function (img) { URL.revokeObjectURL(img.src); });
    strip.replaceChildren();
    input.chosen.forEach(function (file, n) {
      var item = document.createElement('li'), img = document.createElement('img'), remove = document.createElement('button');
      img.src = URL.createObjectURL(file); img.alt = 'New photo ' + (n + 1) + ', not saved yet'; img.className = 'step-photo small';
      remove.type = 'button'; remove.className = 'link'; remove.textContent = 'Remove photo'; remove.setAttribute('aria-label', 'Remove new photo ' + (n + 1));
      remove.addEventListener('click', function () {
        input.chosen.splice(n, 1); show(input);
        var left = strip.querySelectorAll('button'); (left[Math.min(n, left.length - 1)] || input).focus();
      });
      item.append(img, remove); strip.append(item);
    });
    if (!check(input)) input.reportValidity();
  }
  form.addEventListener('change', function (event) {
    var input = event.target;
    if (input.type === 'checkbox' && /^remove_photo_/.test(input.name)) return check(field(input).querySelector('[type=file]'));
    if (input.type !== 'file') return;
    if (!canCollect) return check(input);
    var files = Array.from(input.files);
    working++; save.disabled = true;
    input.queue = (input.queue || Promise.resolve()).then(function () { return Promise.all(files.map(shrink)); }).then(function (small) {
      input.chosen = (input.chosen || []).concat(small); show(input);
    }).finally(function () { working--; save.disabled = working > 0; });
  });
  form.addEventListener('submit', function (event) {
    var size = 0, note = form.querySelector('.photo-limit');
    form.querySelectorAll('input[type=file]:enabled').forEach(function (input) { Array.from(input.files).forEach(function (file) { size += file.size; }); });
    note.hidden = size <= limit;
    if (size > limit) { event.preventDefault(); note.focus(); }
  });
})();
