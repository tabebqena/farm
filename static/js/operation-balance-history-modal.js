/* Entity operation list: lazy "Balance history" modal.
 *
 * The chart is fetched from the server only when the balance-history button
 * is clicked (GET the entity_balance_history_fragment endpoint, which returns
 * a modal-content fragment). Opening the list page costs no history query.
 */
(function () {
  'use strict'

  function initBalanceHistoryModal() {
    var modalEl = document.getElementById('entityBalanceHistoryModal')
    if (!modalEl) return
    var contentEl = modalEl.querySelector('.modal-content')
    var spinnerHtml = contentEl.innerHTML
    var modal = window.bootstrap.Modal.getOrCreateInstance(modalEl)

    modalEl.addEventListener('hidden.bs.modal', function () {
      contentEl.innerHTML = spinnerHtml
    })

    document.addEventListener('click', function (event) {
      var button = event.target.closest('[data-balance-history-url]')
      if (!button) return
      event.preventDefault()

      contentEl.innerHTML = spinnerHtml
      modal.show()

      fetch(button.dataset.balanceHistoryUrl, {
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

  document.addEventListener('DOMContentLoaded', function () {
    initBalanceHistoryModal()
  })
})()
