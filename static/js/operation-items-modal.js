/* Operation list: lazy "Show Items" modal + inline description expand.
 *
 * Items are fetched from the server only when a Show Items button is
 * clicked (GET the operation_items_fragment endpoint, which returns a
 * modal-content fragment) — the list page itself never loads invoice
 * items or expense lines.
 *
 * Description toggles need no request at all: both the truncated and the
 * full text are rendered server-side and this script just swaps their
 * visibility.
 *
 * Delegated on `document`, so one copy of this file serves both
 * operation list templates.
 */
(function () {
  'use strict'

  function initItemsModal() {
    var modalEl = document.getElementById('operationItemsModal')
    if (!modalEl) return
    var contentEl = modalEl.querySelector('.modal-content')
    var spinnerHtml = contentEl.innerHTML
    var modal = window.bootstrap.Modal.getOrCreateInstance(modalEl)

    modalEl.addEventListener('hidden.bs.modal', function () {
      contentEl.innerHTML = spinnerHtml
    })

    document.addEventListener('click', function (event) {
      var button = event.target.closest('[data-operation-items-url]')
      if (!button) return
      event.preventDefault()

      contentEl.innerHTML = spinnerHtml
      modal.show()

      fetch(button.dataset.operationItemsUrl, {
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      })
        .then(function (response) {
          if (!response.ok) throw new Error('HTTP ' + response.status)
          return response.text()
        })
        .then(function (html) {
          contentEl.innerHTML = html
        })
        .catch(function () {
          var body = document.createElement('div')
          body.className = 'modal-body'
          var alert = document.createElement('div')
          alert.className = 'alert alert-danger mb-0'
          alert.setAttribute('role', 'alert')
          alert.textContent = modalEl.dataset.errorMessage || 'Error'
          body.appendChild(alert)
          contentEl.replaceChildren(body)
        })
    })
  }

  function toggleDescription(button) {
    var shortEl = button.querySelector('.operation-description-short')
    var fullEl = button.querySelector('.operation-description-full')
    if (!shortEl || !fullEl) return
    var expanding = button.getAttribute('aria-expanded') !== 'true'
    button.setAttribute('aria-expanded', expanding ? 'true' : 'false')
    shortEl.classList.toggle('d-none', expanding)
    fullEl.classList.toggle('d-none', !expanding)
    var label = expanding
      ? button.dataset.hideLabel
      : button.dataset.showLabel
    if (label) button.title = label
  }

  document.addEventListener('click', function (event) {
    var button = event.target.closest('.operation-description-toggle')
    if (button) toggleDescription(button)
  })

  document.addEventListener('DOMContentLoaded', function () {
    initItemsModal()
  })
})()
