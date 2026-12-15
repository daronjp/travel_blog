// Uploads the chosen photo straight from the browser to S3 (via the
// Transfer Acceleration endpoint), then submits the form with just the S3 key.
// The photo never passes through the Heroku app, so Heroku's 30-second
// request limit no longer applies.

// Size choices shown in the "Upload size" dropdown. maxDimension is the
// longest side in pixels (0 = upload the untouched original); quality is
// JPEG compression from 0 to 1. Edit or add presets here.
var PRESETS = {
  original: { label: 'Original (full quality)', maxDimension: 0,    quality: 1 },
  high:     { label: 'High – 3000px',           maxDimension: 3000, quality: 0.9 },
  medium:   { label: 'Medium – 2000px',         maxDimension: 2000, quality: 0.85 },
  small:    { label: 'Small – 1400px (bad connection)', maxDimension: 1400, quality: 0.8 }
};
var DEFAULT_PRESET = 'original';
var MAX_ATTEMPTS = 4;

(function () {
  var form = document.querySelector('form[data-presign-url]');
  if (!form) return;
  var fileInput = form.querySelector('input[type=file][name=user_file]');
  var keyInput = form.querySelector('input[name=s3_key]');
  var button = form.querySelector('button[type^=submit]');
  var status = document.getElementById('upload-status');

  function setStatus(text) { if (status) status.textContent = text; }

  // Build the "Upload size" dropdown and remember the last choice on this device.
  var sizeSelect = document.getElementById('upload-size');
  if (sizeSelect) {
    Object.keys(PRESETS).forEach(function (k) {
      var opt = document.createElement('option');
      opt.value = k; opt.textContent = PRESETS[k].label;
      sizeSelect.appendChild(opt);
    });
    var saved = null;
    try { saved = localStorage.getItem('uploadSize'); } catch (e) {}
    sizeSelect.value = PRESETS[saved] ? saved : DEFAULT_PRESET;
    sizeSelect.addEventListener('change', function () {
      try { localStorage.setItem('uploadSize', sizeSelect.value); } catch (e) {}
    });
  }

  function currentPreset() {
    return PRESETS[sizeSelect && sizeSelect.value] || PRESETS[DEFAULT_PRESET];
  }

  function maybeResize(file) {
    var preset = currentPreset();
    if (!preset.maxDimension || file.type !== 'image/jpeg' || !window.createImageBitmap) {
      return Promise.resolve(file);
    }
    // imageOrientation applies the phone's EXIF rotation, so the saved
    // pixels are already the right way up.
    return createImageBitmap(file, { imageOrientation: 'from-image' }).then(function (bmp) {
      var scale = Math.min(1, preset.maxDimension / Math.max(bmp.width, bmp.height));
      var canvas = document.createElement('canvas');
      canvas.width = Math.round(bmp.width * scale);
      canvas.height = Math.round(bmp.height * scale);
      canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
      return new Promise(function (resolve) {
        canvas.toBlob(function (blob) {
          // Keep the original if re-encoding somehow made it bigger.
          resolve(blob && blob.size < file.size ? blob : file);
        }, 'image/jpeg', preset.quality);
      });
    }).catch(function () { return file; });
  }

  function getUploadUrl(contentType) {
    var nameField = form.querySelector('[name=photo_url]');
    return fetch(form.dataset.presignUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        content_type: contentType,
        photo_name: nameField ? nameField.value.split('/').pop() : ''
      })
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || 'Could not start upload');
        return j;
      });
    });
  }

  function putOnce(url, blob, contentType) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open('PUT', url);
      xhr.setRequestHeader('Content-Type', contentType);
      xhr.upload.onprogress = function (e) {
        if (e.lengthComputable) setStatus('Uploading… ' + Math.round(100 * e.loaded / e.total) + '%');
      };
      xhr.onload = function () {
        xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error('S3 returned ' + xhr.status));
      };
      xhr.onerror = function () { reject(new Error('Network error')); };
      xhr.send(blob);
    });
  }

  function putWithRetry(url, blob, contentType, attempt) {
    attempt = attempt || 1;
    return putOnce(url, blob, contentType).catch(function (err) {
      if (attempt >= MAX_ATTEMPTS) throw err;
      var wait = 2000 * attempt;
      setStatus('Connection hiccup, retrying in ' + wait / 1000 + 's…');
      return new Promise(function (r) { setTimeout(r, wait); })
        .then(function () { return putWithRetry(url, blob, contentType, attempt + 1); });
    });
  }

  form.addEventListener('submit', function (e) {
    var file = fileInput && fileInput.files[0];
    if (!file || keyInput.value) return;  // nothing to upload, or already done
    e.preventDefault();
    if (button) button.disabled = true;
    setStatus('Preparing photo…');

    maybeResize(file).then(function (blob) {
      var contentType = blob.type || file.type;
      return getUploadUrl(contentType).then(function (info) {
        return putWithRetry(info.url, blob, contentType).then(function () { return info.key; });
      });
    }).then(function (key) {
      keyInput.value = key;
      fileInput.disabled = true;  // don't send the file to the app as well
      setStatus('Saving…');
      form.submit();
    }).catch(function (err) {
      var tip = sizeSelect && sizeSelect.value !== 'small'
        ? ' Try again, or pick a smaller upload size.' : ' Please try again.';
      setStatus('Upload failed: ' + err.message + '.' + tip);
      if (button) button.disabled = false;
    });
  });
})();
