// Usage dashboard: chart, date range picker and the sidebar toggle.
(function () {
  const sidebar = document.querySelector('.sidebar');
  const toggle = document.querySelector('[data-toggle-sidebar]');
  if (toggle && sidebar) {
    toggle.addEventListener('click', () => {
      sidebar.classList.toggle('collapsed');
      localStorage.setItem('sidebarCollapsed', sidebar.classList.contains('collapsed'));
    });
    if (localStorage.getItem('sidebarCollapsed') === 'true') sidebar.classList.add('collapsed');
  }

  function formatTimestamp(ts) {
    return new Date(ts).toLocaleString();
  }

  window.acmeDashboard = { formatTimestamp };
})();
