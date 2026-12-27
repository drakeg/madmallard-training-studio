// Add, remove and reorder steps. Step keys stay with their step, so sources and exceptions follow it.
// Photos are shrunk in the browser first, so a page of phone photos stays small enough for hosted sites.
function shrinkPhoto(input) {
  var file = input.files[0];
  if (!file || !window.createImageBitmap || !window.DataTransfer) return Promise.resolve();
  return createImageBitmap(file).then(function (picture) {
    var scale = Math.min(1, 1280 / Math.max(picture.width, picture.height)), canvas = document.createElement('canvas');
    canvas.width = Math.round(picture.width * scale); canvas.height = Math.round(picture.height * scale);
    var draw = canvas.getContext('2d');
    draw.fillStyle = '#fff'; draw.fillRect(0, 0, canvas.width, canvas.height);
    draw.drawImage(picture, 0, 0, canvas.width, canvas.height);
    return new Promise(function (done) { canvas.toBlob(done, 'image/jpeg', .8); });
  }).then(function (blob) {
    if (!blob || input.files[0] !== file || blob.size >= file.size) return;
    var box = new DataTransfer();
    box.items.add(new File([blob], 'photo.jpg', {type: 'image/jpeg'}));
    input.files = box.files;
  }).catch(function () {});  // the server checks the original instead
}
(function () {
  var form = document.getElementById('editor'), list = document.getElementById('steps'), add = document.getElementById('add-step');
  var max = Number(form.dataset.max), next = 1;
  function refresh() {
    var rows = Array.from(list.children);
    rows.forEach(function (row, n) {
      row.querySelector('.step-label').textContent = 'Step ' + (n + 1);
      row.querySelector('.step-tools').hidden = false;
      row.querySelector('[data-move="-1"]').disabled = n === 0;
      row.querySelector('[data-move="1"]').disabled = n === rows.length - 1;
      row.querySelector('[data-remove]').disabled = rows.length === 1;
      row.querySelectorAll('.step-tools button').forEach(function (b) { b.setAttribute('aria-label', b.textContent + ' step ' + (n + 1)); });
    });
    add.hidden = rows.length >= max;
    form.querySelectorAll('select[name=exception_step]').forEach(function (select) {
      var chosen = select.value;
      select.length = 1;
      rows.forEach(function (row, n) {
        select.add(new Option('Step ' + (n + 1) + ': ' + row.querySelector('textarea').value.slice(0, 80), row.querySelector('[name=step_key]').value));
      });
      select.value = chosen;
      if (select.selectedIndex < 0) select.value = '';
    });
  }
  list.addEventListener('click', function (event) {
    var button = event.target.closest('button'), row = event.target.closest('.step-row');
    if (!button || !row) return;
    if ('remove' in button.dataset) {
      var focus = row.nextElementSibling || row.previousElementSibling;
      row.remove(); refresh(); focus.querySelector('textarea').focus();
    } else {
      if (button.dataset.move === '-1') list.insertBefore(row, row.previousElementSibling);
      else list.insertBefore(row.nextElementSibling, row);
      refresh(); (button.disabled ? row.querySelector('textarea') : button).focus();
    }
  });
  var working = 0, save = form.querySelector('button:not([type])');
  list.addEventListener('change', function (event) {
    if (event.target.type !== 'file') return refresh();
    working++; save.disabled = true;
    shrinkPhoto(event.target).then(function () { working--; save.disabled = working > 0; });
  });
  add.addEventListener('click', function () {
    var row = document.getElementById('new-step').content.firstElementChild.cloneNode(true);
    row.querySelector('[name=step_key]').value = 'n' + next;
    row.querySelector('[type=file]').name = 'photo_n' + next++;
    list.append(row); refresh(); row.querySelector('textarea').focus();
  });
  refresh();
})();
