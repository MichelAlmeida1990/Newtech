(() => {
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

  // --- Formulário de nova despesa (comportamento atual, sem mudanças) ---
  const form = document.querySelector('#nova-despesa form');
  if (form) {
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
})();
