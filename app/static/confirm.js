// Generic "are you sure" guard for any <form data-confirm="..."> element.
// A separate file, not an inline onsubmit=, because this app's CSP sets
// script-src 'self' with no 'unsafe-inline' -- an inline handler would be
// silently dropped by the browser.
document.addEventListener("submit", function (event) {
  var form = event.target.closest("[data-confirm]");
  if (form && !window.confirm(form.getAttribute("data-confirm"))) {
    event.preventDefault();
  }
}, true);
