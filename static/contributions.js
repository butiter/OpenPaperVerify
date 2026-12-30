// Server-rendered rows are usable independently of this progressive enhancement.
(() => {
  const form = document.getElementById('report-form');
  const editor = form?.querySelector('.contribution-editor');
  if (!editor) return;
  const list = editor.querySelector('.contribution-forms');
  const tabs = editor.querySelector('.contribution-tabs');
  const add = editor.querySelector('button[value=add]');
  const max = Number(editor.dataset.maximum);
  const count = form.elements['contributions-TOTAL_FORMS'];
  const initial = form.elements['contributions-INITIAL_FORMS'];
  const template = document.getElementById('contribution-template');
  const preview = document.querySelector('.preview');
  const rows = () => Array.from(list.querySelectorAll('[data-row]'));
  if (!template?.content || !count || !initial || !rows().length) return;
  if (preview) {
    // An edited report must not leave a stale result at the top of the page.
    const hide = () => { preview.hidden = true; };
    preview.querySelectorAll('a[href="#report-form"]').forEach(link => link.addEventListener('click', hide));
    form.addEventListener('input', hide, {once: true});
    form.addEventListener('click', event => {
      if (event.target.closest('button[value=add], .drop-row button')) hide();
    });
  }

  function select(index, focus = false) {
    const items = rows();
    const selected = Math.max(0, Math.min(items.length - 1, index));
    items.forEach((item, i) => {
      item.hidden = i !== selected;
      tabs.children[i].setAttribute('aria-pressed', String(i === selected));
      item.querySelector('.drop-row').open = false;
    });
    if (focus) items[selected].querySelector('[name$="-summary"]').focus();
  }

  function indexRows(active, focus = false) {
    const items = rows();
    tabs.replaceChildren();
    items.forEach((item, i) => {
      // Re-index only control attributes. Never rewrite a researcher's text or translated nodes.
      const prefix = 'contributions-' + i;
      for (const element of [item, ...item.querySelectorAll('[name],[id],[for],[aria-describedby]')]) {
        for (const attr of ['name', 'id', 'for', 'aria-describedby']) {
          const old = element.getAttribute(attr);
          if (old && old.includes('contributions-')) {
            element.setAttribute(attr, old.replace(/contributions-(?:[0-9]+|__prefix__)/g, prefix));
          }
        }
      }
      item.querySelector('.drop-row').hidden = items.length === 1;
      item.querySelector('.drop-row button').value = 'remove-' + i;
      const button = document.createElement('button');
      const invalid = item.hasAttribute('data-invalid');
      button.type = 'button';
      button.textContent = String(i + 1).padStart(2, '0');
      button.setAttribute('aria-label', 'Contribution ' + button.textContent + (invalid ? ', check errors' : ''));
      button.setAttribute('aria-controls', item.id);
      if (invalid) button.className = 'tab-error';
      button.addEventListener('click', () => select(i));
      tabs.append(button);
    });
    count.value = items.length;
    initial.value = Math.min(Number(initial.value), items.length);
    add.hidden = items.length >= max;
    editor.querySelector('.row-count').textContent = items.length + ' of ' + max + ' contributions';
    select(active, focus);
  }

  add.addEventListener('click', event => {
    event.preventDefault();
    if (rows().length >= max) return;
    list.append(template.content.cloneNode(true));
    indexRows(rows().length - 1, true);
  });
  list.addEventListener('click', event => {
    const button = event.target.closest('.drop-row button');
    if (!button || rows().length <= 1) return;
    event.preventDefault();
    const item = button.closest('[data-row]');
    const index = rows().indexOf(item);
    item.remove();
    indexRows(index, true);
  });
  list.addEventListener('change', event => {
    const el = event.target;
    if (!el.matches('.method-check input')) return;
    const box = el.closest('.method');
    const notes = box.querySelector('details');
    if (!el.checked) {
      notes.open = false;
      for (const radio of box.querySelectorAll('[type=radio]')) radio.checked = false;
    } else if (!box.classList.contains('reproduction')) {
      notes.open = true;
    }
  });
  // Make a hidden contribution visible for native validation and keyboard users.
  form.addEventListener('invalid', event => {
    const row = event.target.closest('[data-row]');
    if (row?.hidden) select(rows().indexOf(row));
  }, true);
  form.addEventListener('submit', event => {
    // Leave room for multipart field names and normalized line endings.
    let bytes = 0;
    const encoder = new TextEncoder();
    for (const value of new FormData(form).values()) {
      bytes += encoder.encode(String(value).replace(/\r?\n/g, '\r\n')).length;
    }
    if (bytes > 170000) {
      event.preventDefault();
      let error = form.querySelector('.size-error');
      if (!error) {
        error = document.createElement('div');
        error.setAttribute('role', 'alert');
        error.className = 'alert error size-error';
        form.prepend(error);
      }
      error.textContent = 'This report exceeds 170 KB of text. Shorten the notes and put extensive logs in the output repository.';
      error.scrollIntoView({block: 'center'});
    }
  });
  const failed = rows().findIndex(row => row.hasAttribute('data-invalid'));
  indexRows(failed < 0 ? Number(editor.dataset.active) : failed);
  tabs.hidden = false;
  editor.classList.add('tabbed');
})();
