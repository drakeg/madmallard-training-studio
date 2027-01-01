// Add, remove and reorder steps. Step keys stay with their step, so sources, photos and exceptions follow it.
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
    form.querySelectorAll('select[name=exception_next]').forEach(function (select) {
      var chosen = select.value;
      select.length = 0;
      select.add(new Option('Stop the procedure', 'stop'));
      rows.forEach(function (row, n) {
        select.add(new Option('Continue at step ' + (n + 1) + ': ' + row.querySelector('textarea').value.slice(0, 80), row.querySelector('[name=step_key]').value));
      });
      select.value = chosen;
      if (select.selectedIndex < 0) {  // never turn "continue" into "stop" silently
        select.add(new Option('Choose again: that step was removed', ''), 0);
        select.value = '';
      }
      select.required = select.value === '';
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
  list.addEventListener('change', function (event) { if (event.target.name === 'step') refresh(); });
  add.addEventListener('click', function () {
    var row = document.getElementById('new-step').content.firstElementChild.cloneNode(true);
    row.querySelector('[name=step_key]').value = 'n' + next;
    row.querySelector('[type=file]').name = 'photo_n' + next++;
    list.append(row); refresh(); row.querySelector('textarea').focus();
  });
  refresh();
})();
