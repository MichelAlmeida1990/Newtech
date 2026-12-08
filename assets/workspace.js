(() => {
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* I5 — toasts: avisos de operação ([data-toast]) viram toasts fixos. */
  function setupToasts() {
    const notices = [...document.querySelectorAll('[data-toast]')];
    if (!notices.length) return;
    const stack = document.createElement('div');
    stack.className = 'toast-stack';
    stack.setAttribute('aria-live', 'polite');
    document.body.appendChild(stack);
    for (const notice of notices) {
      const toast = document.createElement('div');
      toast.className = 'toast' + (notice.dataset.toast === 'error' ? ' toast-error' : '');
      toast.setAttribute('role', 'status');
      const dot = document.createElement('span');
      dot.className = 'toast-dot';
      dot.setAttribute('aria-hidden', 'true');
      const text = document.createElement('span');
      text.className = 'toast-text';
      text.textContent = notice.textContent.trim();
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'toast-close';
      close.setAttribute('aria-label', 'Fechar aviso');
      close.textContent = '×';
      toast.append(dot, text, close);
      stack.appendChild(toast);
      notice.remove();
      const dismiss = () => {
        toast.classList.add('toast-leaving');
        window.setTimeout(() => toast.remove(), 220);
      };
      close.addEventListener('click', dismiss);
      window.setTimeout(dismiss, 6000);
    }
  }

  /* I4 — KPIs animados na carga (contagem progressiva), com fallback estático. */
  function formatMoney(cents) {
    return 'R$ ' + (cents / 100).toLocaleString('pt-BR', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  }
  function setupCountUp() {
    const nodes = [...document.querySelectorAll('[data-count-up]')];
    if (!nodes.length || reduceMotion) return;
    for (const node of nodes) {
      const target = Number(node.dataset.value);
      if (!Number.isFinite(target)) continue;
      const format = node.dataset.format === 'money'
        ? formatMoney
        : (value) => value.toLocaleString('pt-BR');
      const duration = 650;
      const start = performance.now();
      const tick = (now) => {
        const progress = Math.min((now - start) / duration, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        node.textContent = format(Math.round(target * eased));
        if (progress < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }
  }

  setupToasts();
  setupCountUp();

  /* Diálogo de comando (Ctrl K) e prévia da despesa (drawer). */
  const command = document.querySelector('[data-command-dialog]');
  const drawer = document.querySelector('[data-expense-drawer]');
  if (!command || !drawer || typeof command.showModal !== 'function') return;

  function configureDialog(dialog) {
    dialog.querySelector('[data-dialog-close]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', (event) => {
      if (event.target !== dialog) return;
      const bounds = dialog.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom) {
        dialog.close();
      }
    });
  }

  configureDialog(command);
  configureDialog(drawer);

  const trigger = document.querySelector('[data-command-trigger]');
  const search = command.querySelector('input[type=search]');
  const form = search.form;
  const result = command.querySelector('[data-command-result]');
  const resultLink = result.querySelector('a');
  const resultText = result.querySelector('[data-command-text]');
  const commands = [...command.querySelectorAll('[data-command-link]')];
  const normalize = (value) => value.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase('pt-BR');
  const visibleLinks = () => commands.filter((link) => !link.parentElement.hidden);

  function filterCommands() {
    const typed = search.value.trim();
    const needle = normalize(typed);
    for (const link of commands) {
      if (link === resultLink) continue;
      link.parentElement.hidden = !normalize(link.textContent).includes(needle);
    }
    result.hidden = !typed;
    resultLink.href = '/expenses?' + new URLSearchParams({q: typed});
    resultText.textContent = 'Buscar despesas por “' + typed + '”';
  }

  function openCommands() {
    if (command.open || drawer.open) return;
    search.value = '';
    filterCommands();
    command.showModal();
    search.focus();
  }

  trigger.hidden = false;
  trigger.addEventListener('click', openCommands);
  search.addEventListener('input', filterCommands);
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k' && !drawer.open) {
      event.preventDefault();
      openCommands();
    }
  });
  form.addEventListener('submit', (event) => {
    const match = visibleLinks().find((link) => link !== resultLink);
    if (!match) return;
    event.preventDefault();
    match.click();
  });
  command.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const links = visibleLinks();
    if (!links.length) return;
    event.preventDefault();
    const index = links.indexOf(document.activeElement);
    const next = event.key === 'ArrowDown' ? (index + 1) % links.length : (index <= 0 ? links.length - 1 : index - 1);
    links[next].focus();
  });

  // Aceita só URLs relativas ou http(s):// vindas do servidor; qualquer outro
  // esquema (javascript:, data:, ...) é descartado antes de chegar a href/src.
  const safeUrl = (value) => (typeof value === 'string'
    && (value.startsWith('/') || value.startsWith('http://') || value.startsWith('https://')) ? value : '');
  const caption = drawer.querySelector('[data-drawer-caption]');
  const title = drawer.querySelector('[data-drawer-title]');
  const feedback = drawer.querySelector('[data-drawer-feedback]');
  const content = drawer.querySelector('[data-drawer-content]');
  const amount = drawer.querySelector('[data-drawer-amount]');
  const facts = drawer.querySelector('[data-drawer-facts]');
  const image = drawer.querySelector('[data-drawer-image]');
  const receipt = drawer.querySelector('[data-drawer-receipt]');
  const download = drawer.querySelector('[data-drawer-download]');
  const openFull = drawer.querySelector('[data-drawer-open]');
  const review = drawer.querySelector('[data-drawer-review]');
  let pending;

  async function showExpense(button) {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    title.textContent = 'Prévia da despesa';
    caption.textContent = 'Despesa';
    feedback.textContent = 'Carregando despesa…';
    content.hidden = true;
    review.hidden = true;
    openFull.href = safeUrl(button.dataset.peekFull) || '/expenses';
    drawer.showModal();

    try {
      const response = await fetch(button.dataset.peek, {signal: controller.signal, mode: 'same-origin', redirect: 'manual'});
      if (response.type === 'opaqueredirect' || response.status === 401 || response.status === 403) {
        // Sessão expirada: o servidor redireciona para o login.
        window.location.assign('/login');
        return;
      }
      if (!response.ok) throw new Error('Prévia indisponível');
      const expense = await response.json();
      if (pending !== controller || !drawer.open) return;

      caption.textContent = 'Despesa #' + expense.id;
      title.textContent = expense.description;
      amount.textContent = expense.value;
      facts.replaceChildren(...expense.facts.flatMap(([label, value]) => {
        const term = document.createElement('dt');
        const detail = document.createElement('dd');
        term.textContent = label;
        detail.textContent = value;
        return [term, detail];
      }));
      const imageUrl = safeUrl(expense.image);
      const attachmentUrl = safeUrl(expense.attachment);
      const reviewUrl = safeUrl(expense.review);
      receipt.hidden = !attachmentUrl;
      download.hidden = !attachmentUrl;
      image.hidden = !imageUrl;
      if (imageUrl) image.src = imageUrl;
      if (attachmentUrl) download.href = attachmentUrl;
      if (reviewUrl) {
        review.href = reviewUrl;
        review.hidden = false;
      }
      content.hidden = false;
      feedback.textContent = '';
    } catch (error) {
      if (!controller.signal.aborted) {
        feedback.textContent = 'A prévia está indisponível. Você pode abrir a despesa completa.';
      }
    }
  }

  drawer.addEventListener('close', () => {
    pending?.abort();
    pending = undefined;
    image.removeAttribute('src');
  });
  for (const button of document.querySelectorAll('[data-peek]')) {
    button.hidden = false;
    button.addEventListener('click', () => showExpense(button));
  }
})();

// Toasts de confirmação/erro (I5, dependência de I2/I3): escuros, no canto
// inferior direito, até 3 empilhados, 4 s. Sem JS, a mensagem estática do
// servidor continua sendo o feedback (comportamento atual).
(() => {
  function showToast(message, kind = 'ok') {
    let box = document.querySelector('[data-toasts]');
    if (!box) {
      box = document.createElement('div');
      box.className = 'toasts';
      box.setAttribute('data-toasts', '');
      box.setAttribute('aria-live', 'polite');
      document.body.append(box);
    }
    while (box.children.length >= 3) box.firstChild.remove();
    const toast = document.createElement('div');
    toast.className = 'toast toast-' + (['ok', 'info', 'error'].includes(kind) ? kind : 'ok');
    toast.setAttribute('role', 'status');
    const dot = document.createElement('span');
    dot.className = 'toast-dot';
    dot.setAttribute('aria-hidden', 'true');
    const text = document.createElement('span');
    text.textContent = message;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', 'Fechar aviso');
    close.textContent = '×';
    close.addEventListener('click', () => toast.remove());
    toast.append(dot, text, close);
    box.append(toast);
    setTimeout(() => toast.remove(), 4000);
  }
  window.NewTech = window.NewTech || {};
  window.NewTech.toast = showToast;
})();
