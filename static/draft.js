// Build from a transcript: a line is a step, part of the step above, or left out. Only ticked lines are sent.
(function () {
  var form = document.getElementById('from-transcript'), sheets = Array.from(form.querySelectorAll('.cue-sheet'));
  function ticked(sheet) { return sheet.querySelector('[name=cue]').checked; }
  function photos(sheet) { sheet.querySelector('[type=file]').disabled = !ticked(sheet); }
  form.addEventListener('change', function (event) {
    var box = event.target;
    if (!/^(cue|join)$/.test(box.name)) return;
    var sheet = box.closest('fieldset'), other = sheet.querySelector('[name=' + (box.name === 'cue' ? 'join' : 'cue') + ']');
    if (box.checked && other) other.checked = false;
    photos(sheet);
  });
  form.addEventListener('submit', function (event) {
    if (event.defaultPrevented) return;
    var spare = sheets.filter(function (sheet) { return !ticked(sheet); }).map(function (sheet) { return sheet.querySelector('textarea'); });
    spare.forEach(function (text) { text.disabled = true; });
    setTimeout(function () { spare.forEach(function (text) { text.disabled = false; }); });  // still there after Back
  });
  sheets.forEach(photos);
  window.addEventListener('pageshow', function () { sheets.forEach(photos); });
})();
