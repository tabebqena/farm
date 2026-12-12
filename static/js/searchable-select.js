/**
 * searchable-select.js — type-to-filter dropdown for <select> fields.
 *
 * Usage: add `data-searchable="true"` to a <select>. The native element keeps
 * its name and value (so the form posts exactly what Django expects) but is
 * hidden; a text input and a Bootstrap dropdown menu are rendered in front of
 * it. Typing filters the options (case-insensitive substring match) in the
 * order Django rendered them, so server-side ordering (e.g. alphabetical
 * categories) is preserved.
 *
 * Public API (window.SearchableSelect):
 *   enhance(root) — initialise every select[data-searchable] inside root.
 *
 * Formset rows are cloned with cloneNode(), which copies attributes but not JS
 * state, so enhance() rebuilds a cloned row's UI from scratch.
 */
(function () {
  'use strict';

  const instances = new WeakMap();
  const boundForms = new WeakSet();

  function optionLabel(select) {
    const option = select.options[select.selectedIndex];
    return option ? option.textContent.trim() : '';
  }

  function selectedValue(select) {
    return String(select.value);
  }

  function placeholderFor(select) {
    if (select.dataset.placeholder) return select.dataset.placeholder;
    for (let i = 0; i < select.options.length; i += 1) {
      if (String(select.options[i].value) === '') {
        return select.options[i].textContent.trim();
      }
    }
    return '';
  }

  function closeMenu(state) {
    state.menu.classList.remove('show');
    state.input.setAttribute('aria-expanded', 'false');
    state.highlight = -1;
    state.menu.querySelectorAll('.searchable-select-option').forEach(function (item) {
      item.classList.remove('active');
    });
  }

  /** Put the text input back to the select's current value. */
  function restoreSelection(state) {
    state.dirty = false;
    state.input.value =
      selectedValue(state.select) === '' ? '' : optionLabel(state.select);
    state.input.setCustomValidity('');
  }

  function setHighlight(state, index) {
    const items = Array.prototype.slice.call(
      state.menu.querySelectorAll('.searchable-select-option')
    );
    if (!items.length) {
      state.highlight = -1;
      return;
    }
    if (index < 0) index = items.length - 1;
    if (index >= items.length) index = 0;
    items.forEach(function (item, i) {
      item.classList.toggle('active', i === index);
    });
    state.highlight = index;
    items[index].scrollIntoView({ block: 'nearest' });
  }

  function choose(state, option) {
    state.select.value = option.value;
    state.select.dispatchEvent(new Event('change', { bubbles: true }));
    state.input.value =
      String(option.value) === '' ? '' : option.textContent.trim();
    state.input.setCustomValidity('');
    state.dirty = false;
    closeMenu(state);
  }

  function renderMenu(state, query) {
    const select = state.select;
    const menu = state.menu;
    const normalized = String(query || '').trim().toLowerCase();
    menu.innerHTML = '';
    let shown = 0;

    Array.prototype.forEach.call(select.options, function (option) {
      if (option.disabled || option.hidden) return;
      const label = option.textContent.trim();
      if (normalized && label.toLowerCase().indexOf(normalized) === -1) return;

      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'dropdown-item searchable-select-option';
      item.textContent = label;
      item.setAttribute('tabindex', '-1');
      if (
        String(option.value) === selectedValue(select) &&
        selectedValue(select) !== ''
      ) {
        item.classList.add('is-selected');
      }
      // Keep focus on the text input while clicking an option.
      item.addEventListener('mousedown', function (event) {
        event.preventDefault();
      });
      item.addEventListener('click', function () {
        choose(state, option);
      });
      menu.appendChild(item);
      shown += 1;
    });

    if (!shown) {
      const empty = document.createElement('div');
      empty.className = 'searchable-select-empty';
      empty.textContent = select.dataset.noResults || 'No matches';
      menu.appendChild(empty);
    }

    state.highlight = -1;
    menu.classList.add('show');
    state.input.setAttribute('aria-expanded', 'true');
  }

  function bindForm(state) {
    const form = state.select.form;
    if (!form || boundForms.has(form)) return;
    boundForms.add(form);

    form.addEventListener('submit', function (event) {
      form.querySelectorAll('select[data-searchable]').forEach(function (select) {
        const current = instances.get(select);
        if (!current) return;

        if (current.hadRequired && selectedValue(select) === '') {
          current.input.setCustomValidity(
            select.dataset.requiredMessage ||
              'Please select an option from the list.'
          );
          event.preventDefault();
          current.input.reportValidity();
          current.input.focus();
        } else {
          current.input.setCustomValidity('');
        }
      });
    });
  }

  function setup(select) {
    const hadRequired = select.dataset.ssRequired
      ? select.dataset.ssRequired === '1'
      : select.required;

    select.dataset.ssRequired = hadRequired ? '1' : '0';
    // The visible input takes over constraint validation (the native select is
    // hidden with d-none, and a hidden required field cannot be focused).
    select.required = false;

    const shell = document.createElement('div');
    shell.className = 'dropdown searchable-select';
    shell.dataset.ssShell = 'true';

    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'form-control form-control-sm searchable-select-input';
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.setAttribute('autocapitalize', 'off');
    input.placeholder = placeholderFor(select);
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-haspopup', 'listbox');
    input.required = hadRequired;

    const menu = document.createElement('div');
    menu.className = 'dropdown-menu w-100 searchable-select-menu';
    menu.setAttribute('role', 'listbox');

    const state = {
      select: select,
      shell: shell,
      input: input,
      menu: menu,
      hadRequired: hadRequired,
      highlight: -1,
      dirty: false,
    };

    input.value = selectedValue(select) === '' ? '' : optionLabel(select);

    input.addEventListener('focus', function () {
      input.select();
      renderMenu(state, '');
    });

    input.addEventListener('input', function () {
      state.dirty = input.value.trim() !== optionLabel(select);
      input.setCustomValidity('');
      renderMenu(state, input.value);
    });

    input.addEventListener('keydown', function (event) {
      const isOpen = menu.classList.contains('show');

      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (!isOpen) {
          renderMenu(state, '');
          setHighlight(state, event.key === 'ArrowDown' ? 0 : -1);
          return;
        }
        setHighlight(state, state.highlight + (event.key === 'ArrowDown' ? 1 : -1));
        return;
      }

      if (event.key === 'Enter') {
        if (!isOpen) return;
        event.preventDefault();
        const items = menu.querySelectorAll('.searchable-select-option');
        const target =
          state.highlight >= 0
            ? items[state.highlight]
            : items.length === 1
              ? items[0]
              : null;
        if (target) target.click();
        return;
      }

      if (event.key === 'Escape') {
        event.preventDefault();
        restoreSelection(state);
        closeMenu(state);
      }
    });

    input.addEventListener('blur', function () {
      // A tap on an option may blur the input before the click lands (iOS in
      // particular). Give the click a beat, then restore/close if focus truly
      // left the widget.
      window.setTimeout(function () {
        if (document.activeElement === input) return;
        restoreSelection(state);
        closeMenu(state);
      }, 150);
    });

    // Tapping anywhere outside closes the menu immediately, which also keeps
    // the on-screen keyboard from staying open over a stale list.
    document.addEventListener('pointerdown', function (event) {
      if (state.shell.contains(event.target)) return;
      restoreSelection(state);
      closeMenu(state);
    });

    // Move the native select inside the shell, hidden but still posting its value.
    select.parentNode.insertBefore(shell, select);
    shell.appendChild(input);
    shell.appendChild(menu);
    shell.appendChild(select);
    select.classList.add('d-none');

    bindForm(state);
    return state;
  }

  function enhance(root) {
    const scope = root && root.querySelectorAll ? root : document;
    const selects = [];
    if (scope.matches && scope.matches('select[data-searchable]')) {
      selects.push(scope);
    }
    scope.querySelectorAll('select[data-searchable]').forEach(function (select) {
      selects.push(select);
    });

    selects.forEach(function (select) {
      if (instances.has(select)) return;

      // A cloned formset row carries the previous row's generated markup;
      // unwrap it so this select gets a fresh, correctly-bound UI.
      const clonedShell = select.closest('[data-ss-shell]');
      if (clonedShell) {
        clonedShell.parentNode.insertBefore(select, clonedShell);
        clonedShell.remove();
      }

      instances.set(select, setup(select));
    });
  }

  window.SearchableSelect = { enhance: enhance };

  document.addEventListener('DOMContentLoaded', function () {
    enhance(document);
  });
})();
