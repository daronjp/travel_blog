// Uploads the chosen photo straight from the browser to S3 (via the
// Transfer Acceleration endpoint), then submits the form with just the S3 key.
// The photo never passes through the Heroku app, so Heroku's 30-second
// request limit no longer applies.

// Longest side of the uploaded photo in pixels. Big enough to look sharp
// full-screen on large monitors, but a fraction of a phone original's size.
// Set to 0 to upload untouched originals.
var MAX_DIMENSION = 3000;
var JPEG_QUALITY = 0.9;
var MAX_ATTEMPTS = 4;

(function () {
  var form = document.querySelector('form[data-presign-url]');
  if (!form) return;
  var fileInput = form.querySelector('input[type=file][name=user_file]');
  var keyInput = form.querySelector('input[name=s3_key]');
  var button = form.querySelector('button[type^=submit]');
  var status = document.getElementById('upload-status');

  function setStatus(text) { if (status) status.textContent = text; }

  function maybeResize(file) {
    if (!MAX_DIMENSION || file.type !== 'image/jpeg' || !window.createImageBitmap) {
      return Promise.resolve(file);
    }
    // imageOrientation applies the phone's EXIF rotation, so the saved
    // pixels are already the right way up.
    return createImageBitmap(file, { imageOrientation: 'from-image' }).then(function (bmp) {
      var scale = Math.min(1, MAX_DIMENSION / Math.max(bmp.width, bmp.height));
      var canvas = document.createElement('canvas');
      canvas.width = Math.round(bmp.width * scale);
      canvas.height = Math.round(bmp.height * scale);
      canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
      return new Promise(function (resolve) {
        canvas.toBlob(function (blob) {
          // Keep the original if re-encoding somehow made it bigger.
          resolve(blob && blob.size < file.size ? blob : file);
        }, 'image/jpeg', JPEG_QUALITY);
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
      setStatus('Upload failed: ' + err.message + '. Please try again.');
      if (button) button.disabled = false;
    });
  });
})();
