(() => {
  /* I1 — busca/filtro instantâneo nas listas (Despesas e Revisão): filtra os
     itens já renderizados, sem recarregar a página. */
  const normalize = (value) => value.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase('pt-BR');

  function setupInstantFilter(list) {
    const key = list.dataset.filterList;
    const inputs = [...document.querySelectorAll(`[data-instant-search][data-filter-for="${key}"]`)];
    const chips = [...document.querySelectorAll(`[data-status-filter][data-filter-for="${key}"]`)];
    const counter = document.querySelector(`[data-filter-count="${key}"]`);
    const empty = document.querySelector(`[data-filter-empty="${key}"]`);
    const hint = document.querySelector(`[data-filter-hint="${key}"]`);
    const statusInput = document.querySelector(`[data-status-input][data-filter-for="${key}"]`);
    const clears = [...document.querySelectorAll(`[data-filter-clear="${key}"]`)];
    let status = 'Todas';
    let needle = '';
    let timer;

    function visibleItems() {
      return [...list.querySelectorAll('[data-search]')].filter((item) => !item.hidden);
    }

    function apply() {
      const rows = [...list.querySelectorAll('[data-search]')];
      let shown = 0;
      for (const row of rows) {
        const matchesStatus = status === 'Todas' || row.dataset.status === status;
        const matchesText = !needle || normalize(row.dataset.search).includes(needle);
        row.hidden = !(matchesStatus && matchesText);
        if (!row.hidden) shown += 1;
      }
      const columns = [...list.querySelectorAll('[data-column]')];
      for (const column of columns) {
        const cards = [...column.querySelectorAll('[data-search]')];
        const visible = cards.filter((card) => !card.hidden);
        const count = column.querySelector('.kanban-count');
        if (count) count.textContent = String(visible.length);
        column.hidden = !visible.length;
      }
      if (counter) {
        counter.hidden = !(needle || status !== 'Todas');
        counter.textContent = shown === 1
          ? '1 resultado'
          : `${shown} resultados`;
      }
      if (empty) empty.hidden = shown !== 0;
      if (hint) hint.hidden = needle !== '' || status !== 'Todas';
    }

    function syncChips() {
      for (const chip of chips) {
        const active = chip.dataset.statusFilter === status;
        if (active) chip.setAttribute('aria-current', 'true');
        else chip.removeAttribute('aria-current');
      }
    }

    function onInput(event) {
      needle = normalize(event.target.value.trim());
      window.clearTimeout(timer);
      timer = window.setTimeout(apply, 150);
    }

    for (const input of inputs) input.addEventListener('input', onInput);
    for (const chip of chips) {
      chip.addEventListener('click', (event) => {
        event.preventDefault();
        status = chip.dataset.statusFilter;
        if (statusInput) statusInput.value = status;
        const url = new URL(window.location.href);
        if (status === 'Todas') url.searchParams.delete('status');
        else url.searchParams.set('status', status);
        window.history.replaceState(null, '', url);
        syncChips();
        apply();
      });
    }
    for (const clear of clears) {
      clear.addEventListener('click', () => {
        status = 'Todas';
        needle = '';
        for (const input of inputs) input.value = '';
        if (statusInput) statusInput.value = 'Todas';
        const url = new URL(window.location.href);
        url.searchParams.delete('status');
        window.history.replaceState(null, '', url);
        syncChips();
        apply();
      });
    }
    if (statusInput && statusInput.value) status = statusInput.value;
    syncChips();
  }

  for (const list of document.querySelectorAll('[data-filter-list]')) {
    setupInstantFilter(list);
  }

  /* Formulário de nova despesa (campos por categoria, upload e prévia). */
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
