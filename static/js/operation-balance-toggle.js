/* Gear-menu extra toggles for the entity operation list.
 *
 * The gear dropdown's switches unhide/show the matching extra blocks on the
 * current page only. The choice is deliberately NOT stored (no localStorage,
 * no query parameter): reloading the page resets every extra to hidden.
 */
(function () {
  "use strict";

  document.querySelectorAll("[data-balance-target]").forEach(function (toggle) {
    var selector = toggle.getAttribute("data-balance-target");
    toggle.addEventListener("change", function () {
      document.querySelectorAll(selector).forEach(function (element) {
        element.classList.toggle("d-none", !toggle.checked);
      });
    });
  });
})();
