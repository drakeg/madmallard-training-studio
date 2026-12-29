// Sends a recording or backup straight to object storage with a short-lived signed link, so it skips the web server's size limit.
document.querySelectorAll('form[data-direct-upload]').forEach(form => {
  const button = form.querySelector('button'), bar = form.querySelector('progress'), status = form.querySelector('[role=status]');
  const base = form.dataset.directUpload || '/recordings/uploads';
  let busy = false;
  const post = async (url, fields) => {
    const response = await fetch(url, {method: 'POST', headers: {Accept: 'application/json'}, body: new URLSearchParams({csrf: form.elements.csrf.value, ...fields})});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'The server could not accept this upload. Reload the page and try again.');
    return data;
  };
  const send = (url, file) => new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('PUT', url);
    request.upload.onprogress = event => {
      if (!event.lengthComputable) return;
      bar.value = event.loaded / event.total * 100;
      bar.textContent = Math.round(bar.value) + '%';
    };
    request.onload = () => request.status < 300 ? resolve() : reject(new Error('Storage refused the file. Ask an admin to open Recording storage and run the check.'));
    request.onerror = () => reject(new Error('The upload was interrupted. Check your connection and try again. If it keeps happening, ask an admin to run the check under Recording storage.'));
    request.send(file);
  });
  addEventListener('beforeunload', event => { if (busy) event.preventDefault(); });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const file = form.querySelector('input[type=file]').files[0];
    if (!file || busy) return;
    busy = button.disabled = true;
    bar.hidden = false; bar.value = 0;
    status.textContent = 'Uploading. Keep this page open.';
    try {
      const {key, url} = await post(base, {name: file.name, size: file.size});
      await send(url, file);
      status.textContent = 'Checking the file.';
      const {next} = await post(base + '/finish', {key});
      busy = false;
      location.assign(next);
    } catch (error) {
      busy = button.disabled = false;
      bar.hidden = true;
      status.textContent = error.message;
    }
  });
});
