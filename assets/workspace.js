(() => {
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

  const shortcutsDialog = document.querySelector('[data-shortcuts-dialog]');
  if (shortcutsDialog) {
    configureDialog(shortcutsDialog);
    const trigger = document.querySelector('[data-shortcuts-trigger]');
    if (trigger) {
      trigger.addEventListener('click', () => {
        if (command.open) command.close();
        shortcutsDialog.showModal();
      });
    }
  }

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

  // I6 — atalhos de teclado: G + letra navega, ? abre a lista de atalhos.
  // Os destinos são lidos do menu e da busca, então respeitam o papel do usuário
  // (Fechamento só para o financeiro, Nova despesa só para o colaborador).
  const shortcutTargets = [
    ['d', '.main-nav a[href="/"]'],
    ['c', '.main-nav a[href="/wallets"]'],
    ['e', '.main-nav a[href="/expenses"]'],
    ['r', '[data-command-dialog] a[href^="/expenses?status=Pendente"]'],
    ['f', '.main-nav a[href="/closing"]'],
    ['n', '.main-nav a[href="/expenses/new"]'],
  ];
  let pendingG = 0;
  function isEditable(target) {
    return target instanceof HTMLElement && (target.isContentEditable ||
      ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));
  }
  document.addEventListener('keydown', (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (isEditable(event.target)) return;
    if (event.key === '?') {
      if (!shortcutsDialog) return;
      event.preventDefault();
      if (command.open) command.close();
      if (!shortcutsDialog.open) shortcutsDialog.showModal();
      return;
    }
    const now = Date.now();
    if (pendingG && now - pendingG < 1000) {
      pendingG = 0;
      const entry = shortcutTargets.find(([letter]) => letter === event.key.toLowerCase());
      if (!entry) return;
      const link = document.querySelector(entry[1]);
      if (!link) return;
      event.preventDefault();
      navigateTo(link.href);
      return;
    }
    if (event.key.toLowerCase() === 'g') {
      pendingG = now;
    }
  });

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
    openFull.href = button.dataset.peekFull;
    drawer.showModal();

    try {
      const response = await fetch(button.dataset.peek, {signal: controller.signal, mode: 'same-origin', redirect: 'error'});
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
      receipt.hidden = !expense.attachment;
      download.hidden = !expense.attachment;
      image.hidden = !expense.image;
      if (expense.image) image.src = expense.image;
      if (expense.attachment) download.href = expense.attachment;
      if (expense.review) {
        review.href = expense.review;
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

  function initPeekButtons(root) {
    for (const button of root.querySelectorAll('[data-peek]')) {
      if (button.dataset.peekBound) continue;
      button.dataset.peekBound = 'true';
      button.hidden = false;
      button.addEventListener('click', () => showExpense(button));
    }
  }

  drawer.addEventListener('close', () => {
    pending?.abort();
    pending = undefined;
    image.removeAttribute('src');
  });
  initPeekButtons(document);

  // I7 — skeleton loading: navegação interna sem recarregar a página inteira.
  // Mostra o esqueleto, busca a página e troca só o <main>; se algo falhar,
  // cai para a navegação normal. Downloads e anexos não passam por aqui.
  const main = document.querySelector('#conteudo');
  const skeletonTemplate = document.querySelector('[data-skeleton-template]');
  let slowTimer;

  function activeNavFor(path) {
    if (/^\/(wallets|credit|reversal)/.test(path)) return '/wallets';
    if (path.startsWith('/review/') || (path.startsWith('/expenses/') && path !== '/expenses/new')) return '/expenses';
    if (path === '/expense') return '/expenses/new';
    return path;
  }

  function syncNav(url) {
    const active = activeNavFor(new URL(url, window.location.origin).pathname);
    for (const link of document.querySelectorAll('.main-nav a')) {
      if (link.getAttribute('href') === active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  }

  function showSkeleton() {
    if (!main || !skeletonTemplate) return false;
    main.setAttribute('aria-busy', 'true');
    main.replaceChildren(skeletonTemplate.content.cloneNode(true));
    return true;
  }

  async function navigateTo(url, {push = true} = {}) {
    if (!showSkeleton()) {
      window.location.href = url;
      return;
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    slowTimer = setTimeout(() => {
      const status = main.querySelector('.skeleton-status');
      if (status) status.textContent = 'Carregando… (o servidor local pode estar acordando)';
    }, 3000);
    try {
      const response = await fetch(url, {credentials: 'same-origin', headers: {Accept: 'text/html'}, signal: controller.signal});
      if (!response.ok) throw new Error('resposta ' + response.status);
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = doc.querySelector('#conteudo');
      if (!next) throw new Error('sem conteúdo');
      main.replaceChildren(...next.childNodes);
      document.title = doc.title;
      syncNav(url);
      if (push) history.pushState(null, '', url);
      window.scrollTo(0, 0);
      main.classList.remove('content-fade');
      void main.offsetWidth;
      main.classList.add('content-fade');
      main.focus({preventScroll: true});
      window.NewTech.initDynamic(main);
    } catch (error) {
      window.location.href = url;
      return;
    } finally {
      clearTimeout(timeout);
      clearTimeout(slowTimer);
      main.removeAttribute('aria-busy');
    }
  }

  document.addEventListener('click', (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href^="/"]');
    if (!link || link.closest('dialog')) return;
    if (link.hasAttribute('data-command-link') || link.hasAttribute('data-drawer-open') ||
        link.hasAttribute('data-drawer-review')) return;
    const href = link.getAttribute('href');
    if (href.includes('/attachment/') || href.endsWith('.csv') || href.includes('.csv?')) return;
    event.preventDefault();
    navigateTo(link.href);
  });

  window.addEventListener('popstate', () => navigateTo(window.location.href, {push: false}));

  window.NewTech = window.NewTech || {};
  window.NewTech.initDynamic = (root = document) => {
    initPeekButtons(root);
    window.NewTech.initExpenseForm?.();
  };
})();
