(() => {
  const MAX_BYTES = 5_000_000;
  const RECEIPT_TYPES = ['image/jpeg', 'image/png', 'application/pdf'];

  // Aceita "120", "120,50", "1.234,56" e "120.50"; devolve centavos ou null.
  function parseAmount(text) {
    if (typeof text !== 'string') return null;
    const cleaned = text.trim().replace(/\s/g, '');
    if (!cleaned) return null;
    const normalized = cleaned.includes(',') ? cleaned.replace(/\./g, '').replace(',', '.') : cleaned;
    if (!/^\d+(?:\.\d{1,2})?$/.test(normalized)) return null;
    const cents = Math.round(parseFloat(normalized) * 100);
    return cents > 0 ? cents : null;
  }

  function formatMoney(cents) {
    return (cents / 100).toLocaleString('pt-BR', {style: 'currency', currency: 'BRL'});
  }

  function initExpenseForm() {
    const form = document.querySelector('#nova-despesa form');
    if (!form || form.dataset.bound) return;
    form.dataset.bound = 'true';

    const category = form.elements.category;
    const categoryFields = form.querySelectorAll('[data-expense-category]');
    const upload = form.elements.attachment;
    const camera = form.elements.camera_attachment;
    const preview = form.querySelector('[data-upload-preview]');
    const feedback = form.querySelector('[data-file-feedback]');
    const zone = form.querySelector('[data-drop-zone]');
    const hint = form.querySelector('[data-drop-hint]');
    const defaultHint = hint ? hint.textContent : '';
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
      feedback.classList.remove('file-error');
      if (!file) return;
      if (!RECEIPT_TYPES.includes(file.type)) {
        const message = 'O comprovante precisa ser JPEG, PNG ou PDF.';
        source.value = '';
        feedback.textContent = message;
        feedback.classList.add('file-error');
        upload.setCustomValidity(message);
        return;
      }
      if (file.size > MAX_BYTES) {
        const message = 'O comprovante precisa ter até 5 MB.';
        source.value = '';
        feedback.textContent = message;
        feedback.classList.add('file-error');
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

    function initLiveSummary() {
      const summary = document.querySelector('[data-live-summary]');
      if (!summary) return;
      const available = Number(summary.dataset.availableCents || 0);
      const reserved = Number(summary.dataset.reservedCents || 0);
      const amountField = form.elements.amount;
      const amountOut = summary.querySelector('[data-summary-amount]');
      const afterOut = summary.querySelector('[data-summary-after]');
      const reservedOut = summary.querySelector('[data-summary-reserved]');
      const note = summary.querySelector('[data-summary-note]');
      const queueMessage = 'Vai para a fila de Revisão assim que enviar.';
      const overMessage = 'Valor acima do saldo disponível — revise o valor ou peça adiantamento.';
      function update() {
        const cents = parseAmount(amountField.value);
        if (cents === null) {
          amountOut.textContent = '—';
          afterOut.textContent = formatMoney(available);
          reservedOut.textContent = formatMoney(reserved);
          summary.classList.remove('over-balance');
          note.textContent = queueMessage;
          return;
        }
        amountOut.textContent = formatMoney(cents);
        afterOut.textContent = formatMoney(available - cents);
        reservedOut.textContent = formatMoney(reserved + cents);
        const over = cents > available;
        summary.classList.toggle('over-balance', over);
        note.textContent = over ? overMessage : queueMessage;
      }
      amountField.addEventListener('input', update);
      update();
    }

    function initDropZone() {
      if (!zone) return;
      function setDragOver(active) {
        zone.classList.toggle('drop-active', active);
        if (hint) hint.textContent = active ? 'Solte para anexar' : defaultHint;
      }
      zone.addEventListener('dragenter', (event) => {
        event.preventDefault();
        setDragOver(true);
      });
      zone.addEventListener('dragover', (event) => {
        event.preventDefault();
        setDragOver(true);
      });
      zone.addEventListener('dragleave', (event) => {
        if (zone.contains(event.relatedTarget)) return;
        setDragOver(false);
      });
      zone.addEventListener('drop', (event) => {
        event.preventDefault();
        setDragOver(false);
        const file = event.dataTransfer.files[0];
        if (!file) return;
        if (!RECEIPT_TYPES.includes(file.type)) {
          const message = 'O comprovante precisa ser JPEG, PNG ou PDF.';
          feedback.textContent = message;
          feedback.classList.add('file-error');
          upload.setCustomValidity(message);
          return;
        }
        try {
          const transfer = new DataTransfer();
          transfer.items.add(file);
          upload.files = transfer.files;
        } catch (error) {
          feedback.textContent = 'Não foi possível anexar por arraste neste navegador — use Escolher arquivo.';
          feedback.classList.add('file-error');
          return;
        }
        chooseFile(upload, camera);
      });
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
    initLiveSummary();
    initDropZone();
  }

  window.NewTech = window.NewTech || {};
  window.NewTech.initExpenseForm = initExpenseForm;
  window.NewTech.parseAmount = parseAmount;
  window.NewTech.formatMoney = formatMoney;
  initExpenseForm();
})();
