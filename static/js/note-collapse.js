/* Toggle the "Show more" / "Show less" label on truncated note bodies.
 *
 * The note include renders a Bootstrap collapse target plus a toggle link that
 * carries its two translated labels in data attributes, so the same script
 * works in every locale (including RTL) without hard-coded strings.
 */
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('.note-toggle').forEach(function (toggle) {
    var target = document.querySelector(toggle.getAttribute('href'))
    if (!target) return
    var labelMore = toggle.dataset.labelMore || 'Show more'
    var labelLess = toggle.dataset.labelLess || 'Show less'
    var ellipsis = toggle.parentElement.querySelector('.note-ellipsis')

    target.addEventListener('show.bs.collapse', function () {
      toggle.textContent = labelLess
      if (ellipsis) ellipsis.classList.add('d-none')
    })
    target.addEventListener('hide.bs.collapse', function () {
      toggle.textContent = labelMore
      if (ellipsis) ellipsis.classList.remove('d-none')
    })
  })
})
