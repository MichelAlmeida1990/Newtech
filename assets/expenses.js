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

  // Aviso (toast) compartilhado: usa o componente global de workspace.js;
  // se ele não existir, insere uma mensagem estática no topo do conteúdo.
  function toast(message, kind = 'ok') {
    if (window.NewTech?.toast) return window.NewTech.toast(message, kind);
    const main = document.querySelector('main');
    if (!main) return;
    const notice = document.createElement('p');
    notice.className = 'notice';
    notice.setAttribute('role', 'status');
    notice.textContent = message;
    main.prepend(notice);
  }

  function csrfToken() {
    return document.querySelector('input[name="csrf"]')?.value || '';
  }

  async function postJson(path, fields) {
    const response = await fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'},
      body: new URLSearchParams({csrf: csrfToken(), ...fields}),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || 'Não foi possível concluir a operação.');
    return payload;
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

  // --- Kanban da Revisão: drag-and-drop (I2) ---
  // Sem JS, cada cartão tem o menu "Mover para…" (formulário normal) e os
  // links de decisão — o arraste é só um atalho sobre o mesmo POST.
  const board = document.querySelector('[data-kanban]');
  if (board) {
    let dragged = null;

    function columnList(column) {
      return board.querySelector(`[data-kanban-list="${column}"]`);
    }

    function updateCounts() {
      for (const section of board.querySelectorAll('.kanban-column')) {
        const list = section.querySelector('[data-kanban-list]');
        const badge = section.querySelector('.kanban-count');
        if (list && badge) badge.textContent = list.children.length;
      }
    }

    function clearDragStyles() {
      for (const column of board.querySelectorAll('.kanban-column')) {
        column.classList.remove('dimmed', 'drop-target');
      }
    }

    async function moveCard(card, target) {
      const id = card.dataset.expenseId;
      const current = card.dataset.column;
      if (target === current) return;
      // Soltar em Decididas não decide sozinho: abre o detalhe, onde o
      // financeiro escolhe Aprovar ou Reprovar (fluxo atual).
      if (target === 'decided') {
        window.location.href = `/expenses/${id}`;
        return;
      }
      if (!csrfToken()) {
        toast('Sessão expirada. Recarregue a página e tente novamente.', 'error');
        return;
      }
      const origin = card.parentElement;
      const list = columnList(target);
      list.append(card);
      card.dataset.column = target;
      updateCounts();
      try {
        await postJson(`/review/${id}/triage`, {target});
        toast(`Despesa #${id} ${target === 'analysis' ? 'em análise' : 'em Recebidas'}.`, 'ok');
      } catch (error) {
        origin.append(card);
        card.dataset.column = current;
        updateCounts();
        toast(error.message, 'error');
      }
    }

    for (const card of board.querySelectorAll('[data-kanban-card]')) {
      const handle = card.querySelector('.kanban-handle');
      if (handle) {
        // Só a alça inicia o arraste: links e botões do cartão continuam
        // clicáveis e o menu "Mover para…" continua funcionando.
        handle.addEventListener('mousedown', () => { card.draggable = true; });
        handle.addEventListener('mouseup', () => { card.draggable = false; });
      }
      card.addEventListener('dragstart', (event) => {
        if (!card.draggable) {
          event.preventDefault();
          return;
        }
        dragged = card;
        card.classList.add('dragging');
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', card.dataset.expenseId);
        for (const column of board.querySelectorAll('.kanban-column')) column.classList.add('dimmed');
      });
      card.addEventListener('dragend', () => {
        dragged = null;
        card.classList.remove('dragging');
        card.draggable = false;
        clearDragStyles();
      });
      card.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          window.location.href = `/expenses/${card.dataset.expenseId}`;
          return;
        }
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        if (card.dataset.column === 'decided') return;
        event.preventDefault();
        const order = ['received', 'analysis', 'decided'];
        const next = order[order.indexOf(card.dataset.column) + (event.key === 'ArrowRight' ? 1 : -1)];
        if (next) moveCard(card, next);
      });
    }
    for (const list of board.querySelectorAll('[data-kanban-list]')) {
      list.addEventListener('dragover', (event) => {
        if (!dragged) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        const column = list.closest('.kanban-column');
        column.classList.add('drop-target');
        column.classList.remove('dimmed');
      });
      list.addEventListener('dragleave', () => {
        const column = list.closest('.kanban-column');
        column.classList.remove('drop-target');
        if (dragged) column.classList.add('dimmed');
      });
      list.addEventListener('drop', (event) => {
        event.preventDefault();
        clearDragStyles();
        if (dragged) moveCard(dragged, list.dataset.kanbanList);
      });
    }
  }

  // --- Edição inline de valor e categoria (I3) ---
  // Só as células marcadas com data-inline-edit são editáveis (financeiro,
  // despesas pendentes — o servidor marca; sem JS, nada muda e a edição
  // continua pelo fluxo atual de correção).
  const editableCells = document.querySelectorAll('[data-inline-edit]');
  if (editableCells.length && csrfToken()) {
    function formatCents(cents) {
      const value = Math.trunc(cents / 100);
      return `${value},${String(Math.abs(cents) % 100).padStart(2, '0')}`;
    }

    function renderValue(cell, text) {
      const label = cell.querySelector('.mobile-label');
      cell.textContent = '';
      if (label) cell.append(label);
      cell.append(document.createTextNode(text));
    }

    function startAmountEdit(cell) {
      if (cell.querySelector('input,select')) return;
      const id = cell.dataset.expenseId;
      const original = cell.innerHTML;
      const input = document.createElement('input');
      input.type = 'text';
      input.inputMode = 'decimal';
      input.value = formatCents(Number(cell.dataset.cents));
      input.setAttribute('aria-label', 'Novo valor em reais');
      cell.textContent = '';
      cell.append(input);
      input.focus();
      input.select();
      let done = false;
      function cancel() {
        if (done) return;
        done = true;
        cell.innerHTML = original;
      }
      async function save() {
        if (done) return;
        done = true;
        const value = input.value.trim();
        if (!/^[0-9]{1,8}(?:[,.][0-9]{1,2})?$/.test(value)) {
          cell.innerHTML = original;
          toast('Informe um valor válido em reais.', 'error');
          return;
        }
        try {
          const payload = await postJson(`/expenses/${id}/edit`, {amount: value});
          cell.dataset.cents = payload.cents;
          renderValue(cell, payload.value);
          toast(`Despesa #${id} atualizada para ${payload.value}.`, 'ok');
        } catch (error) {
          cell.innerHTML = original;
          toast(error.message, 'error');
        }
      }
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          save();
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          cancel();
        }
      });
      input.addEventListener('blur', save);
    }

    function startCategoryEdit(cell) {
      if (cell.querySelector('input,select')) return;
      const id = cell.dataset.expenseId;
      const original = cell.innerHTML;
      const categories = (cell.dataset.categories || '').split(',').filter(Boolean);
      const select = document.createElement('select');
      select.setAttribute('aria-label', 'Nova categoria');
      for (const name of categories) {
        const option = document.createElement('option');
        option.value = name;
        option.textContent = name;
        if (name === cell.dataset.category) option.selected = true;
        select.append(option);
      }
      cell.textContent = '';
      cell.append(select);
      select.focus();
      let done = false;
      function cancel() {
        if (done) return;
        done = true;
        cell.innerHTML = original;
      }
      async function save() {
        if (done) return;
        done = true;
        if (select.value === cell.dataset.category) {
          cancel();
          return;
        }
        try {
          const payload = await postJson(`/expenses/${id}/edit`, {category: select.value});
          cell.dataset.category = payload.category;
          cell.textContent = payload.category;
          toast(`Despesa #${id}: categoria alterada para ${payload.category}.`, 'ok');
        } catch (error) {
          cell.innerHTML = original;
          toast(error.message, 'error');
        }
      }
      select.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          save();
        }
        if (event.key === 'Escape') {
          event.preventDefault();
          cancel();
        }
      });
      select.addEventListener('change', save);
      select.addEventListener('blur', save);
    }

    for (const cell of editableCells) {
      const start = () => {
        if (cell.dataset.inlineEdit === 'amount') startAmountEdit(cell);
        else startCategoryEdit(cell);
      };
      cell.addEventListener('dblclick', start);
      cell.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          start();
        }
      });
    }
  }
  window.NewTech = window.NewTech || {};
  window.NewTech.initExpenseForm = initExpenseForm;
  window.NewTech.parseAmount = parseAmount;
  window.NewTech.formatMoney = formatMoney;
  initExpenseForm();
})();
