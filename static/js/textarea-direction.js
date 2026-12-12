/* Direction-aware textareas.
 *
 * A textarea follows the first letter typed into it: Arabic text reads
 * right-to-left, Latin text left-to-right. This keeps mixed-language data
 * readable without pinning the whole page direction: on an Arabic page an
 * English note still renders LTR, and on an English page an Arabic note
 * renders RTL.
 *
 * Only the first *letter* decides; leading spaces, digits and punctuation are
 * skipped (e.g. "123 مرحبا" is RTL). An empty box (or one with only digits)
 * drops the dir attribute so the placeholder follows the page direction.
 *
 * Delegated on `document`, so textareas cloned by the formset scripts are
 * covered without re-initialisation.
 */
(function () {
  'use strict'

  /* Arabic script blocks: Arabic, Supplement, Extended-A/B, Presentation
     Forms A/B, and the Mathematical Alphabetic Symbols block. */
  var ARABIC = (function () {
    try {
      return new RegExp(
        '[\u0600-\u06FF\u0750-\u077F\u0870-\u089F\u08A0-\u08FF' +
          '\uFB50-\uFDFF\uFE70-\uFEFF\u{1EE00}-\u{1EEFF}]',
        'u'
      )
    } catch (e) {
      /* Engines without the u flag: the BMP blocks cover all UI text. */
      return new RegExp(
        '[\u0600-\u06FF\u0750-\u077F\u0870-\u089F\u08A0-\u08FF' +
          '\uFB50-\uFDFF\uFE70-\uFEFF]'
      )
    }
  })()
  var LETTER

  try {
    LETTER = new RegExp('\\p{L}', 'u')
  } catch (e) {
    LETTER = null
  }

  /** True for a character that is a letter in any script. */
  function isLetter(ch) {
    if (LETTER) return LETTER.test(ch)
    /* Fallback: cased scripts plus Arabic (which has no case). */
    return ARABIC.test(ch) || ch.toLowerCase() !== ch.toUpperCase()
  }

  /** First letter in `text`, skipping whitespace, digits and punctuation. */
  function firstLetter(text) {
    var chars = Array.from(text)
    for (var i = 0; i < chars.length; i++) {
      if (isLetter(chars[i])) return chars[i]
    }
    return ''
  }

  function applyDirection(el) {
    var first = firstLetter(el.value || '')
    if (!first) {
      el.removeAttribute('dir')
    } else {
      el.setAttribute('dir', ARABIC.test(first) ? 'rtl' : 'ltr')
    }
  }

  document.addEventListener('input', function (event) {
    var el = event.target
    if (el && el.tagName === 'TEXTAREA') applyDirection(el)
  })

  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('textarea').forEach(applyDirection)
  })
})()
