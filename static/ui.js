// All forms and navigation remain usable without JavaScript.
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') document.querySelectorAll('.compact-menu[open]').forEach(m => m.open=false);
});
document.addEventListener('click', event => {
  document.querySelectorAll('.compact-menu[open]').forEach(m => { if (!m.contains(event.target)) m.open=false; });
});
