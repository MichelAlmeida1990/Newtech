(() => {
  const form = document.querySelector('#nova-despesa form');
  if (!form) return;

  const category = form.elements.category;
  const categoryFields = form.querySelectorAll('[data-expense-category]');
  const upload = form.elements.attachment;
  const camera = form.elements.camera_attachment;
  const preview = form.querySelector('[data-upload-preview]');
  const feedback = form.querySelector('[data-file-feedback]');
  let previewUrl;

  function showCategoryFields() {
    for (const group of categoryFields) {
      const active = group.dataset.expenseCategory === category.value;
      group.hidden = !active;
      group.disabled = !active;
      for (const field of group.querySelectorAll('[data-required]')) {
        field.required = active;
      }
    }
  }

  function chooseFile(source, other) {
    const file = source.files[0];
    if (file) other.value = '';
    upload.setCustomValidity('');
    if (previewUrl) {
      URL.revokeObjectURL(previewUrl);
      previewUrl = undefined;
    }
    preview.hidden = true;
    preview.removeAttribute('src');
    feedback.textContent = '';
    if (!file) return;
    if (file.size > 5_000_000) {
      const message = 'O comprovante precisa ter até 5 MB.';
      source.value = '';
      feedback.textContent = message;
      upload.setCustomValidity(message);
      return;
    }
    if (file.type === 'image/jpeg' || file.type === 'image/png') {
      previewUrl = URL.createObjectURL(file);
      preview.src = previewUrl;
      preview.hidden = false;
    }
    feedback.textContent = `Comprovante selecionado: ${file.name}`;
  }

  showCategoryFields();
  category.addEventListener('change', showCategoryFields);
  upload.addEventListener('change', () => chooseFile(upload, camera));
  camera.addEventListener('change', () => chooseFile(camera, upload));
  form.addEventListener('submit', (event) => {
    if (upload.files.length || camera.files.length) return;
    event.preventDefault();
    upload.setCustomValidity('Escolha um arquivo ou tire uma foto do comprovante.');
    upload.reportValidity();
  });
})();
